import random
from collections import defaultdict
from copy import deepcopy
from itertools import combinations

import pytest

from logic.market_trend import PrediccionValor
from logic.optimizer import (
    CandidatoOnce,
    _construir,
    _necesarios,
    _orden,
    cambia_multiplicador,
    mejores_onces,
    multiplicador_capitan,
    valor_inicio_estimado,
)
from tests.builders import CONFIG_MODELOS as CONFIG

FORMACIONES = {
    "4-4-2": (4, 4, 2),
    "4-5-1": (4, 5, 1),
    "4-3-3": (4, 3, 3),
    "3-4-3": (3, 4, 3),
    "3-5-2": (3, 5, 2),
    "5-4-1": (5, 4, 1),
    "5-3-2": (5, 3, 2),
}


def c(jid, posicion, ep, p=1.0, valor=6_000_000, p20=None):
    return CandidatoOnce(jid, posicion, ep, p, ep - 2 if p20 is None else p20, valor)


def plantilla(cambios=None):
    """2 POR, 6 DEF, 6 MED y 4 DEL, todos con EP 4 y 6M (x2); `cambios` sustituye
    jugadores por id (1-2 POR, 3-8 DEF, 9-14 MED, 15-18 DEL)."""
    posiciones = ["POR"] * 2 + ["DEF"] * 6 + ["MED"] * 6 + ["DEL"] * 4
    jugadores = {i + 1: c(i + 1, pos, 4.0) for i, pos in enumerate(posiciones)}
    jugadores.update(cambios or {})
    return list(jugadores.values())


def pred(pct_1d, valor=0, pct_7d=0.0):
    return PrediccionValor(
        1, valor, pct_1d, pct_7d, 0, 0, "estancado", False, False, 1, ()
    )


def mejor(candidatos, config=CONFIG):
    return mejores_onces(candidatos, config, n=1)[0]


# --- Multiplicador ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        (0, 3.0),
        (4_999_999, 3.0),
        (5_000_000, 2.0),
        (9_999_999, 2.0),
        (10_000_000, 1.5),
        (80_000_000, 1.5),
    ],
)
def test_multiplicador_capitan_por_tramos(valor, esperado):
    assert multiplicador_capitan(valor, CONFIG) == esperado


def test_valor_inicio_estimado_con_la_prediccion_de_esos_dias():
    # 3 días: entre el 2 % de 1 día y el 8 % de 7, en línea recta: 2 % + 6 % × 2/6
    estimado = valor_inicio_estimado(1_000_000, pred(0.02, pct_7d=0.08), 3, CONFIG)
    assert estimado == 1_040_000
    assert valor_inicio_estimado(1_000_000, pred(0.02), 0, CONFIG) == 1_000_000


def test_cuatro_nueve_que_sube_pierde_el_x3():
    estimado = valor_inicio_estimado(4_900_000, pred(0.03), 1, CONFIG)
    assert estimado == 5_047_000
    assert cambia_multiplicador(4_900_000, estimado, CONFIG)
    assert multiplicador_capitan(estimado, CONFIG) == 2.0


def test_cinco_uno_que_baja_gana_el_x3():
    estimado = valor_inicio_estimado(5_100_000, pred(-0.03), 1, CONFIG)
    assert estimado == 4_947_000
    assert cambia_multiplicador(5_100_000, estimado, CONFIG)
    assert multiplicador_capitan(estimado, CONFIG) == 3.0


def test_sin_cruzar_umbral_no_cambia():
    assert not cambia_multiplicador(6_000_000, 6_500_000, CONFIG)


def test_el_capitan_cambia_si_el_barato_va_a_cruzar_los_5m():
    # A: 4,9M con EP 5 (x3 → +10) contra B: 8M con EP 7 (x2 → +7).
    quedaria = valor_inicio_estimado(4_900_000, pred(0.03), 1, CONFIG)
    hoy = plantilla()
    sin_subida = [
        *hoy,
        c(30, "DEL", 5.0, valor=4_900_000),
        c(31, "DEL", 7.0, valor=8_000_000),
    ]
    con_subida = [
        *hoy,
        c(30, "DEL", 5.0, valor=quedaria),
        c(31, "DEL", 7.0, valor=8_000_000),
    ]
    assert mejor(sin_subida).capitan_id == 30
    assert mejor(con_subida).capitan_id == 31


# --- Capitán barato y regular contra estrella -------------------------------------


def test_barato_regular_de_capitan_gana_a_la_estrella():
    # Estrella 15M con EP 9 (x1,5 → +4,5) contra barato 4M con EP 6 (x3 → +12).
    estrella = c(30, "DEL", 9.0, valor=15_000_000)
    barato = c(31, "DEL", 6.0, valor=4_000_000)
    once = mejor([*plantilla(), estrella, barato])
    assert once.capitan_id == 31
    assert once.multiplicador == 3.0
    assert once.ep_total == pytest.approx(once.ep_sin_capitan + 12)


def test_la_estrella_gana_si_el_barato_no_rinde():
    # Barato con EP 2 (x3 → +4) contra la estrella (+4,5).
    estrella = c(30, "DEL", 9.0, valor=15_000_000)
    barato = c(31, "DEL", 2.0, valor=4_000_000)
    once = mejor([*plantilla(), estrella, barato])
    assert once.capitan_id == 30
    assert once.multiplicador == 1.5


def test_mete_en_el_once_a_un_barato_solo_para_que_sea_capitan():
    # El barato (EP 4,6) no está entre los mejores DEL (3 de EP 5), pero como
    # capitán x3 (+9,2 contra +5 del x2) compensa dejar fuera a uno de EP 5.
    delanteros = {i: c(i, "DEL", 5.0) for i in (15, 16, 17)}
    barato = c(30, "DEL", 4.6, valor=4_000_000)
    base = plantilla(delanteros)
    once = mejor([*base, barato])
    assert once.capitan_id == 30
    assert 30 in once.titulares


# --- Validez del once ------------------------------------------------------------


def test_el_once_es_una_formacion_valida_con_un_portero():
    once = mejor(plantilla())
    assert len(once.titulares) == 11
    assert once.formacion in FORMACIONES
    defensas, medios, delanteros = FORMACIONES[once.formacion]
    assert once.posiciones.count("POR") == 1
    assert once.posiciones.count("DEF") == defensas
    assert once.posiciones.count("MED") == medios
    assert once.posiciones.count("DEL") == delanteros
    assert once.capitan_id in once.titulares


def test_nunca_alinea_a_lesionados_ni_sancionados():
    bajas = {
        1: c(1, "POR", 30.0, p=0.0),
        3: c(3, "DEF", 30.0, p=0.0),
        15: c(15, "DEL", 30.0, p=0.0),
        9: c(9, "MED", 30.0, p=0.0),
    }
    for once in mejores_onces(plantilla(bajas), CONFIG, n=50):
        assert not set(once.titulares) & set(bajas)
        assert once.capitan_id not in bajas


def test_con_plantilla_corta_solo_cabe_una_formacion_y_hay_menos_opciones():
    # 1 POR, 4 DEF, 4 MED, 2 DEL: solo 4-4-2.
    corta = [c(1, "POR", 4.0)]
    corta += [c(10 + i, "DEF", 4.0) for i in range(4)]
    corta += [c(20 + i, "MED", 4.0) for i in range(4)]
    corta += [c(30 + i, "DEL", 4.0) for i in range(2)]
    onces = mejores_onces(corta, CONFIG, n=100)
    assert {o.formacion for o in onces} == {"4-4-2"}
    assert all(o.completo for o in onces)


def test_sin_jugadores_suficientes_no_hay_once():
    assert mejores_onces(plantilla()[:10], CONFIG, n=3) == []


def test_completa_con_no_elegibles_y_marca_incompleto():
    # Solo hay 2 DEL y uno de ellos con P(jugar) 0,4 (< 0,6): 4-4-2 se completa con él.
    corta = [c(1, "POR", 4.0)]
    corta += [c(10 + i, "DEF", 4.0) for i in range(4)]
    corta += [c(20 + i, "MED", 4.0) for i in range(4)]
    corta += [c(30, "DEL", 4.0), c(31, "DEL", 4.0, p=0.4)]
    once = mejor(corta)
    assert 31 in once.titulares
    assert once.completo is False


def test_un_no_elegible_no_entra_si_hay_suplente_elegible():
    dudoso = c(30, "DEL", 9.0, p=0.4)
    once = mejor([*plantilla(), dudoso])
    assert 30 not in once.titulares
    assert once.completo


def test_nunca_alinea_con_p_juega_cero_aunque_falten_jugadores():
    corta = [c(1, "POR", 4.0)]
    corta += [c(10 + i, "DEF", 4.0) for i in range(4)]
    corta += [c(20 + i, "MED", 4.0) for i in range(4)]
    corta += [c(30, "DEL", 4.0), c(31, "DEL", 4.0, p=0.0)]
    assert mejores_onces(corta, CONFIG, n=5) == []


# --- Capitán con P(jugar) baja ---------------------------------------------------


def test_evita_de_capitan_a_quien_juega_poco_si_hay_otro_elegible():
    # P(jugar) 0,65: lo bastante para alinearlo (≥ 0,6) pero no para capitán (< 0,7).
    estrella = c(30, "DEL", 12.0, p=0.65, valor=4_000_000)
    once = mejor([*plantilla(), estrella])
    assert 30 in once.titulares
    assert once.capitan_id != 30


def test_si_nadie_llega_al_minimo_de_capitan_elige_entre_los_alineados():
    todos = [c(j.jugador_id, j.posicion, j.ep, p=0.65) for j in plantilla()]
    otros = mejores_onces(todos, CONFIG, n=3)
    assert otros
    assert all(o.capitan_id in o.titulares for o in otros)
    assert all(o.completo for o in otros)  # 0,65 ≥ 0,6: todos son alineables


# --- Alternativas, desempates y exactitud -----------------------------------------


def test_devuelve_mejor_y_alternativas_distintas_ordenadas():
    onces = mejores_onces(plantilla({15: c(15, "DEL", 7.0)}), CONFIG)
    assert len(onces) == 3
    assert [o.ep_total for o in onces] == sorted(
        (o.ep_total for o in onces), reverse=True
    )
    assert len({(o.formacion, o.capitan_id) for o in onces}) == 3


def test_empate_de_ep_se_rompe_por_el_p20_mas_alto():
    # Dos DEL con la misma EP; el de P20 mayor es el titular.
    seguro = c(15, "DEL", 6.0, p20=3.0)
    arriesgado = c(16, "DEL", 6.0, p20=-2.0)
    base = [x for x in plantilla() if x.jugador_id not in (15, 16)]
    solo_un_delantero = deepcopy(CONFIG)
    solo_un_delantero["liga"]["formaciones"] = ["4-5-1"]
    once = mejor([*base, seguro, arriesgado], solo_un_delantero)
    assert 15 in once.titulares
    assert 16 not in once.titulares
    assert once.capitan_id == 15


def _fuerza_bruta(candidatos, config):
    mejor_valor = None
    por_pos = {
        p: [x for x in candidatos if x.posicion == p]
        for p in ("POR", "DEF", "MED", "DEL")
    }
    for d, m, f in FORMACIONES.values():
        for por in combinations(por_pos["POR"], 1):
            for de in combinations(por_pos["DEF"], d):
                for me in combinations(por_pos["MED"], m):
                    for de_l in combinations(por_pos["DEL"], f):
                        once = [*por, *de, *me, *de_l]
                        total = sum(x.ep for x in once)
                        for cap in once:
                            mult = multiplicador_capitan(cap.valor_inicio, config)
                            valor = total + (mult - 1) * cap.ep
                            if mejor_valor is None or valor > mejor_valor:
                                mejor_valor = valor
    return mejor_valor


@pytest.mark.parametrize("semilla", range(8))
def test_es_exacto_contra_la_busqueda_por_fuerza_bruta(semilla):
    azar = random.Random(semilla)
    posiciones = ["POR"] * 2 + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 4
    candidatos = [
        c(
            i + 1,
            pos,
            round(azar.uniform(-1, 10), 1),
            valor=azar.choice([3_000_000, 4_900_000, 5_000_000, 8_000_000, 12_000_000]),
        )
        for i, pos in enumerate(posiciones)
    ]
    esperado = _fuerza_bruta(candidatos, CONFIG)
    assert mejor(candidatos).ep_total == pytest.approx(esperado)


def test_los_parametros_salen_de_config():
    estrella = c(30, "DEL", 9.0, p=0.65, valor=15_000_000)
    base = [*plantilla(), estrella]
    referencia = mejores_onces(base, CONFIG)

    otra = deepcopy(CONFIG)
    otra["alineacion"]["capitan_min_p_juega"] = 0.5
    # Con P(jugar) 0,65 la estrella (+4,5) ya puede ser capitán y gana al EP 4 (+4).
    assert mejor(base).capitan_id != 30
    assert mejor(base, otra).capitan_id == 30
    assert mejores_onces(base, otra) != referencia

    otra = deepcopy(CONFIG)
    otra["disponibilidad"]["umbral_alinear"] = 0.7
    assert 30 not in mejor(base, otra).titulares

    otra = deepcopy(CONFIG)
    otra["liga"]["formaciones"] = ["4-4-2"]
    assert {o.formacion for o in mejores_onces(base, otra, n=100)} == {"4-4-2"}

    otra = deepcopy(CONFIG)
    otra["liga"]["capitan"] = [{"valor_max": None, "mult": 5.0}]
    assert mejor(base, otra).multiplicador == 5.0

    otra = deepcopy(CONFIG)
    otra["alineacion"]["alternativas"] = 0
    assert len(mejores_onces(base, otra)) == 1


def test_jugador_sin_valor_conocido_no_es_capitan():
    # Con valor 0 saldría x3: aunque sea el que más puntos espera, no se arriesga.
    cambios = {1: c(1, "DEL", 9.0, valor=0)}
    once = mejores_onces(plantilla(cambios), CONFIG, n=1)[0]
    assert 1 in once.titulares
    assert once.capitan_id != 1


# --- Misma salida que la implementación anterior ----------------------------------


def _formar_referencia(candidatos, necesarios, umbral, forzado):
    por_posicion = defaultdict(list)
    for x in candidatos:
        if x is not forzado and x.p_juega > 0:
            por_posicion[x.posicion].append(x)
    titulares = []
    completo = True
    for posicion in ("POR", "DEF", "MED", "DEL"):
        dentro = [forzado] if forzado and forzado.posicion == posicion else []
        pool = sorted(por_posicion[posicion], key=_orden)
        elegibles = [x for x in pool if x.p_juega >= umbral]
        resto = [x for x in pool if x.p_juega < umbral]
        faltan = necesarios[posicion] - len(dentro)
        if faltan < 0:
            return None
        elegidos = (elegibles + resto)[:faltan]
        if len(elegidos) < faltan:
            return None
        dentro += elegidos
        completo = completo and all(x.p_juega >= umbral for x in dentro)
        titulares += sorted(dentro, key=_orden)
    return titulares, completo


def _mejores_onces_referencia(candidatos, config, n=None):
    """Copia de la implementación anterior (un once por formación y capitán, todos
    construidos y ordenados): referencia de que la rápida da exactamente lo mismo."""
    if n is None:
        n = 1 + config["alineacion"]["alternativas"]
    umbral = config["disponibilidad"]["umbral_alinear"]
    minimo_capitan = config["alineacion"]["capitan_min_p_juega"]
    puntos_p20 = {x.jugador_id: x.p20 for x in candidatos}
    opciones = []
    for formacion in config["liga"]["formaciones"]:
        necesarios = _necesarios(formacion)
        fiables = [
            x
            for x in candidatos
            if x.p_juega > 0 and x.p_juega >= minimo_capitan and x.valor_inicio > 0
        ]
        if fiables:
            for capitan in fiables:
                base = _formar_referencia(candidatos, necesarios, umbral, capitan)
                if base is not None:
                    opciones.append(_construir(formacion, *base, capitan, config))
        else:
            base = _formar_referencia(candidatos, necesarios, umbral, None)
            if base is not None:
                titulares, completo = base
                opciones += [
                    _construir(formacion, titulares, completo, x, config)
                    for x in titulares
                ]

    def clave(o):
        riesgo = sum(puntos_p20[j] for j in o.titulares)
        return (-round(o.ep_total, 9), -round(riesgo, 9), o.formacion, o.capitan_id)

    return sorted(opciones, key=clave)[:n]


def _plantilla_al_azar(azar):
    """Plantillas de 0 a 25 jugadores con muchos empates (pocos valores posibles),
    jugadores bajo el umbral de alinear y bajo el de capitán, sin valor y lesionados."""
    cuantos = azar.choice([0, 5, 11, 14, 16, 18, 20, 25, 25, 25])
    posiciones = azar.choices(["POR", "DEF", "MED", "DEL"], [1, 3, 3, 2], k=cuantos)
    return [
        CandidatoOnce(
            i + 1,
            pos,
            azar.choice([0.0, 2.0, 3.5, 4.0, 4.0, 6.25, 8.1, -1.0]),
            azar.choice([0.0, 0.2, 0.55, 0.65, 0.9, 1.0, 1.0, 1.0]),
            azar.choice([1.0, 2.0, 2.0, 3.0]),
            azar.choice([0, 3_000_000, 4_900_000, 5_000_000, 8_000_000, 12_000_000]),
        )
        for i, pos in enumerate(posiciones)
    ]


@pytest.mark.parametrize("semilla", range(300))
def test_misma_salida_que_la_implementacion_anterior(semilla):
    azar = random.Random(semilla)
    candidatos = _plantilla_al_azar(azar)
    config = deepcopy(CONFIG)
    config["disponibilidad"]["umbral_alinear"] = azar.choice([0.5, 0.7, 0.95])
    config["alineacion"]["capitan_min_p_juega"] = azar.choice([0.3, 0.6, 0.95, 1.5])
    for n in (None, 1, 3, 1000):
        assert mejores_onces(candidatos, config, n) == _mejores_onces_referencia(
            candidatos, config, n
        )
