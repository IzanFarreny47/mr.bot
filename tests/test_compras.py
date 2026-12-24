import json
import random
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from itertools import combinations

import pytest

from logic import competencia
from logic.compras import (
    Compra,
    clasificar,
    elegir_combinacion,
    evaluar_oferta,
    mejor_puja,
    recomendar_compras,
    rejilla_pujas,
)
from logic.features import PartidoFuturo
from logic.plan import plan_inicial
from logic.risk import PrediccionRiesgo
from logic.valuation import PerfilJugador
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import (
    CORTE,
    PRECIO,
    contexto,
    correr_compras,
    delantero,
    features_jugador,
    mi_plantilla,
    oferta_mercado,
    perfil,
    situacion,
)

MIS = mi_plantilla()  # 18 jugadores, ids 1-18


def compra(jid, puja, beneficio):
    return Compra(
        jid, f"J{jid}", "DEL", None, puja, 5_000_000, puja, puja, 0.5, beneficio,
        "clara", ("puntuar",), 1.0, (),
    )  # fmt: skip


# --- Escenarios de la skill ------------------------------------------------------


def test_nunca_deja_el_saldo_proyectado_en_negativo_aunque_haya_varias_buenas():
    perfiles = {j: delantero(j) for j in (20, 21, 22, 23)}
    ofertas = [oferta_mercado(j) for j in perfiles]
    for saldo in (3_000_000, 6_500_000, 8_000_000, 11_000_000, 14_000_000):
        r = correr_compras(ofertas, perfiles, saldo=saldo)
        total = sum(p.importe for p in r.pujas)
        assert saldo - total >= 0
        assert total <= saldo - CONFIG["mercado"]["reserva_minima"]


def test_puja_sugerida_no_supera_la_maxima_ni_el_saldo_menos_la_reserva():
    perfiles = {20: delantero(20, valor=3_000_000)}
    r = correr_compras([oferta_mercado(20)], perfiles, saldo=5_000_000)
    (p,) = r.pujas
    disponible = 5_000_000 - CONFIG["mercado"]["reserva_minima"]
    assert p.detalle["precio_salida"] <= p.importe <= p.detalle["puja_maxima"]
    assert p.detalle["puja_maxima"] <= disponible


def test_usa_el_saldo_futuro_si_lo_hay():
    perfiles = {20: delantero(20)}
    r = correr_compras(
        [oferta_mercado(20)], perfiles, saldo=40_000_000, saldo_futuro=1_500_000
    )
    assert r.pujas == ()
    assert r.recomendaciones[0].detalle["motivo"].startswith("Sin saldo disponible")


def test_limite_de_exposicion_por_jugador():
    perfiles = {20: delantero(20, valor=3_000_000)}
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["max_exposicion_jugador"] = 0.03
    patrimonio = 40_000_000 + sum(p.valor for p in MIS)
    r = correr_compras([oferta_mercado(20)], perfiles, config=cfg)
    (p,) = r.pujas
    assert p.detalle["puja_maxima"] == int(0.03 * patrimonio)
    assert p.importe <= p.detalle["puja_maxima"]


def test_sin_plazas_libres_no_puja_y_dice_por_que():
    perfiles = {20: delantero(20)}
    llena = [*MIS, *[perfil(100 + i, "DEF", 4.0) for i in range(25 - len(MIS))]]
    r = correr_compras([oferta_mercado(20)], perfiles, mis=llena)
    (rec,) = r.recomendaciones
    assert (rec.tipo, rec.accion) == ("mercado", "no_pujar")
    assert "plazas" in rec.detalle["motivo"]
    assert rec.factores[0].descripcion == rec.detalle["motivo"]


def test_mercado_sin_nada_util_no_puja_y_dice_por_que():
    # Un portero más no mejora el once ni sube: el precio de salida no compensa.
    perfiles = {20: perfil(20, "POR", 0.0, 3_000_000, p=0.0)}
    r = correr_compras([oferta_mercado(20, salida=3_000_000)], perfiles)
    (rec,) = r.recomendaciones
    assert rec.accion == "no_pujar"
    assert "Nada mejora tu once" in rec.detalle["motivo"]
    assert r.inputs["contexto"][0]["jugador_id"] == 20
    assert "motivo" in r.inputs["contexto"][0]


def test_mercado_vacio_o_sin_saldo_conocido_tiene_su_motivo():
    vacio = correr_compras([], {})
    assert "No hay nadie" in vacio.recomendaciones[0].detalle["motivo"]
    sin_saldo = correr_compras([oferta_mercado(20)], {20: delantero(20)}, saldo=None)
    assert sin_saldo.recomendaciones[0].detalle["motivo"] == "No se conoce tu saldo"


def test_confianza_baja_recorta_la_puja_maxima_un_20_por_ciento():
    j, p = features_jugador(jugador_id=20, nombre="X"), delantero(20)
    f = contexto([j])
    alta = evaluar_oferta(
        oferta_mercado(20), replace(p, confianza=0.9), j, f, MIS, PRECIO, 10**9, CONFIG
    )
    baja = evaluar_oferta(
        oferta_mercado(20), replace(p, confianza=0.3), j, f, MIS, PRECIO, 10**9, CONFIG
    )
    assert baja.puja_maxima == pytest.approx(alta.puja_maxima * 0.8, abs=1)
    textos = [f.descripcion for f in baja.factores]
    assert any("Pocos datos: puja máxima recortada un 20 %" in t for t in textos)
    assert not any(f.descripcion.startswith("Pocos") for f in alta.factores)


def test_no_propone_un_jugador_que_vendo_yo_ni_uno_que_ya_tengo():
    perfiles = {20: delantero(20), 21: delantero(21), 1: delantero(1)}
    ofertas = [oferta_mercado(20, vendedor=99), oferta_mercado(21), oferta_mercado(1)]
    r = correr_compras(ofertas, perfiles)
    assert [p.jugador_id for p in r.pujas] == [21]


def test_jugador_sin_features_se_ignora():
    perfiles = {20: delantero(20), 77: delantero(77)}
    sit = situacion(
        MIS, saldo=40_000_000, mercado=(oferta_mercado(20), oferta_mercado(77))
    )
    feats = contexto([features_jugador(jugador_id=20, nombre="X")])
    r = recomendar_compras(
        sit, perfiles, list(MIS), feats, PRECIO, CONFIG, plan_inicial(sit, CONFIG)
    )
    assert [p.jugador_id for p in r.pujas] == [20]


# --- Puja sugerida, clasificación -----------------------------------------------------


def test_la_puja_sugerida_maximiza_el_beneficio_en_la_rejilla():
    o = oferta_mercado(20, salida=3_005_000)
    valor_justo, maxima = 6_000_000, 5_000_000
    x, p, beneficio = mejor_puja(o, valor_justo, maxima, CONFIG)
    rejilla = rejilla_pujas(3_005_000, maxima, 10_000)
    assert rejilla[0] == 3_005_000
    assert all(v % 10_000 == 0 for v in rejilla[1:])
    assert max(rejilla) <= maxima
    mejores = [competencia.p_ganar(o, y, CONFIG) * (valor_justo - y) for y in rejilla]
    assert beneficio == pytest.approx(max(mejores))
    assert x in rejilla
    assert p == pytest.approx(competencia.p_ganar(o, x, CONFIG))


def test_sin_rejilla_si_la_maxima_no_llega_al_precio_de_salida():
    assert rejilla_pujas(3_000_000, 2_999_999, 10_000) == []
    assert mejor_puja(oferta_mercado(20), 6_000_000, 2_000_000, CONFIG) is None


def test_la_compra_evaluada_cumple_los_invariantes():
    perfiles = {20: delantero(20)}
    (p,) = correr_compras([oferta_mercado(20)], perfiles).pujas
    d = p.detalle
    assert p.accion == "pujar"
    assert p.score == pytest.approx(d["p_ganar"] * (d["valor_justo"] - p.importe))
    assert d["clasificacion"] == "clara"
    assert d["vendedor"] is None
    assert 1 <= len(p.factores) <= 4


@pytest.mark.parametrize(
    ("beneficio", "esperado"),
    [
        (400_000, "clara"),
        (300_000, "clara"),
        (299_999, "interesante"),
        (50_000, "interesante"),
        (49_999, "no"),
        (-5, "no"),
    ],
)
def test_clasificacion_por_umbrales(beneficio, esperado):
    assert clasificar(beneficio, CONFIG) == esperado


def test_los_umbrales_de_clasificacion_salen_de_config():
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["umbral_compra_clara"] = 10**12
    cfg["mercado"]["umbral_interesante"] = 1
    (p,) = correr_compras([oferta_mercado(20)], {20: delantero(20)}, config=cfg).pujas
    assert p.detalle["clasificacion"] == "interesante"
    cfg["mercado"]["umbral_interesante"] = 10**12
    assert (
        correr_compras([oferta_mercado(20)], {20: delantero(20)}, config=cfg).pujas
        == ()
    )


def test_las_pujas_salen_ordenadas_por_beneficio():
    perfiles = {20: delantero(20, ep=6.0), 21: delantero(21, ep=8.0)}
    r = correr_compras([oferta_mercado(20), oferta_mercado(21)], perfiles)
    scores = [p.score for p in r.pujas]
    assert len(scores) == 2
    assert scores == sorted(scores, reverse=True)


# --- Tipos ---------------------------------------------------------------------------


def _evaluar(p, j, feats=None):
    f = feats or contexto([j])
    o = oferta_mercado(p.jugador_id, salida=2_000_000)
    return evaluar_oferta(o, p, j, f, MIS, PRECIO, 10**9, CONFIG)


def _sin_aporte(jid, delta_7d=0, valor=3_000_000):
    """No entra en mi once (EP 0): solo cuenta su valor."""
    return PerfilJugador(jid, "DEL", valor, delta_7d, 1.0, 0.0, (0.0,) * 4, valor)


def test_tipo_puntuar_con_su_factor_de_puntos_y_de_capitan():
    p = delantero(20)
    c = _evaluar(p, features_jugador(jugador_id=20, nombre="X"))
    assert c.tipos[0] == "puntuar"
    textos = [f.descripcion for f in c.factores]
    assert any(
        "pts esperados en tu once en las próximas 4 jornadas" in t for t in textos
    )
    assert any(t.startswith("Podría ser tu capitán x3") for t in textos)
    assert any("Precio de salida" in t and "por debajo" in t for t in textos)


def test_tipo_especulativa_si_sube_y_no_aporta_puntos():
    p = _sin_aporte(20, delta_7d=300_000)  # +10 %
    c = _evaluar(p, features_jugador(jugador_id=20, nombre="X"))
    assert c.tipos == ("especulativa",)
    assert any("suba un 10 % esta semana" in f.descripcion for f in c.factores)


def test_no_es_especulativa_si_puntua():
    p = delantero(20, delta_7d=300_000)
    c = _evaluar(p, features_jugador(jugador_id=20, nombre="X"))
    assert "especulativa" not in c.tipos


def test_tipo_vuelta_de_lesion():
    p = _sin_aporte(20)
    base = {
        "jugador_id": 20,
        "nombre": "X",
        "estado_externo": "lesion",
        "pct_titular_ult": 0.9,
        "dist_max": 0.2,
    }
    assert "vuelta_lesion" in _evaluar(p, features_jugador(**base)).tipos
    for cambios in (
        {"estado_externo": "disponible"},
        {"pct_titular_ult": 0.3},
        {"dist_max": 0.01},
    ):
        j = features_jugador(**{**base, **cambios})
        assert "vuelta_lesion" not in _evaluar(p, j).tipos


def test_tipo_calendario_con_rivales_faciles():
    p = _sin_aporte(20)
    proximos = tuple(
        PartidoFuturo(108 + k, 8 + k, 50 + k, True, None) for k in range(4)
    )
    j = features_jugador(jugador_id=20, nombre="X", proximos=proximos)
    facil = contexto([j], fuerza_rival={(50 + k, "DEL"): 1.2 for k in range(4)})
    dificil = contexto([j], fuerza_rival={(50 + k, "DEL"): 0.8 for k in range(4)})
    assert "calendario" in _evaluar(p, j, facil).tipos
    assert "calendario" not in _evaluar(p, j, dificil).tipos


def test_sin_tipo_concreto_es_una_oportunidad():
    p = _sin_aporte(20)
    o = oferta_mercado(
        20, salida=1_000_000
    )  # muy barato: merece la pena aunque no puntúe
    j = features_jugador(jugador_id=20, nombre="X")
    c = evaluar_oferta(o, p, j, contexto([j]), MIS, PRECIO, 10**9, CONFIG)
    assert c.tipos == ("oportunidad",)


def test_el_tipo_principal_es_el_de_mayor_aporte():
    p = delantero(20, delta_7d=0)
    j = features_jugador(
        jugador_id=20,
        nombre="X",
        estado_externo="duda",
        pct_titular_ult=0.9,
        dist_max=0.3,
    )
    c = _evaluar(p, j)
    assert c.tipos[0] == "puntuar"
    assert "vuelta_lesion" in c.tipos


# --- Parámetros de config ----------------------------------------------------------


def test_el_paso_de_puja_sale_de_config():
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["paso_puja"] = 250_000
    perfiles = {20: delantero(20)}
    (p,) = correr_compras(
        [oferta_mercado(20, salida=3_100_000)], perfiles, config=cfg
    ).pujas
    assert p.importe == 3_100_000 or p.importe % 250_000 == 0


def test_la_competencia_sale_de_config():
    perfiles = {20: delantero(20)}
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["p_sin_pujas"] = 1.0  # nadie más puja: con la salida basta
    (p,) = correr_compras([oferta_mercado(20)], perfiles, config=cfg).pujas
    assert p.importe == 3_000_000
    assert p.detalle["p_ganar"] == pytest.approx(1.0)


def test_el_margen_y_la_reserva_salen_de_config():
    perfiles = {20: delantero(20)}
    (base,) = correr_compras([oferta_mercado(20)], perfiles).pujas
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["margen_seguridad"] = 0.5
    (menos,) = correr_compras([oferta_mercado(20)], perfiles, config=cfg).pujas
    assert menos.detalle["puja_maxima"] < base.detalle["puja_maxima"]
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["reserva_minima"] = 39_000_000
    assert correr_compras([oferta_mercado(20)], perfiles, config=cfg).pujas == ()


def test_top_n_informe_limita_el_contexto():
    perfiles = {j: perfil(j, "POR", 0.0, 3_000_000, p=0.0) for j in range(20, 30)}
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["top_n_informe"] = 3
    r = correr_compras([oferta_mercado(j) for j in perfiles], perfiles, config=cfg)
    assert len(r.inputs["contexto"]) == 3


def test_el_inputs_se_puede_guardar_como_json():
    r = correr_compras([oferta_mercado(20)], {20: delantero(20)})
    guardado = json.loads(json.dumps(r.inputs))
    assert guardado["pujas"][0]["jugador_id"] == 20
    assert guardado["plazas_libres"] == 7


# --- Mochila -------------------------------------------------------------------------


def _fuerza_bruta(compras, disponible, plazas):
    mejor = 0.0
    for n in range(1, min(plazas, len(compras)) + 1):
        for combo in combinations(compras, n):
            if sum(c.puja_sugerida for c in combo) <= disponible:
                mejor = max(mejor, sum(c.beneficio for c in combo))
    return mejor


@pytest.mark.parametrize("semilla", range(60))
def test_la_mochila_es_exacta_frente_a_fuerza_bruta(semilla):
    azar = random.Random(semilla)
    paso = 10_000
    compras = [
        compra(i, paso * azar.randint(1, 12), azar.uniform(10_000, 500_000))
        for i in range(azar.randint(0, 8))
    ]
    disponible = paso * azar.randint(0, 40)
    plazas = azar.randint(0, 5)
    elegidas = elegir_combinacion(compras, disponible, plazas, paso)
    assert sum(c.puja_sugerida for c in elegidas) <= disponible
    assert len(elegidas) <= plazas
    assert len({c.jugador_id for c in elegidas}) == len(elegidas)
    assert sum(c.beneficio for c in elegidas) == pytest.approx(
        _fuerza_bruta(compras, disponible, plazas)
    )


def test_la_mochila_prefiere_dos_medianas_a_una_grande_si_suman_mas():
    compras = [
        compra(1, 60_000, 100.0),
        compra(2, 30_000, 70.0),
        compra(3, 30_000, 70.0),
    ]
    elegidas = elegir_combinacion(compras, 60_000, 3, 10_000)
    assert {c.jugador_id for c in elegidas} == {2, 3}


def test_la_mochila_nunca_se_pasa_con_pujas_que_no_son_multiplo_del_paso():
    compras = [compra(i, 3_005_000 + i * 1_234, 100.0 + i) for i in range(5)]
    disponible = 9_020_000
    elegidas = elegir_combinacion(compras, disponible, 5, 10_000)
    assert sum(c.puja_sugerida for c in elegidas) <= disponible


def test_la_mochila_sin_hueco_o_sin_saldo_no_elige_nada():
    compras = [compra(1, 30_000, 100.0)]
    assert elegir_combinacion(compras, 100_000, 0, 10_000) == []
    assert elegir_combinacion(compras, 0, 3, 10_000) == []
    assert elegir_combinacion([], 100_000, 3, 10_000) == []
    assert elegir_combinacion(compras, 20_000, 3, 10_000) == []


def test_con_varias_buenas_se_respetan_las_plazas_libres():
    perfiles = {j: delantero(j) for j in (20, 21, 22, 23)}
    mis = [*MIS, *[perfil(100 + i, "DEF", 4.0) for i in range(5)]]  # 23: 2 plazas
    r = correr_compras([oferta_mercado(j) for j in perfiles], perfiles, mis=mis)
    assert len(r.pujas) == 2


def test_las_pujas_combinadas_se_valoran_en_conjunto():
    # Dos delanteros baratos y buenos: por separado los dos serían mi capitán x3,
    # pero juntos solo uno puede serlo, así que el segundo vale menos.
    sola = correr_compras([oferta_mercado(20)], {20: delantero(20)}).pujas
    perfiles = {20: delantero(20), 21: delantero(21)}
    juntas = correr_compras([oferta_mercado(20), oferta_mercado(21)], perfiles).pujas
    assert len(sola) == 1 and len(juntas) == 2
    primera, segunda = sorted(juntas, key=lambda r: -r.score)
    assert primera.score == pytest.approx(sola[0].score)
    assert segunda.score < primera.score
    assert sum(r.score for r in juntas) < 2 * sola[0].score


# --- Riesgo (M4) -------------------------------------------------------------------


def riesgo(jid, total, **componentes):
    base = {"lesion": 0.0, "rol": 0.0, "valor": 0.0, "clausula": 0.0, "salida": 0.0}
    return PrediccionRiesgo(jid, total, base | componentes, ())


def test_el_riesgo_recorta_la_puja_maxima_con_lambda():
    perfiles = {20: delantero(20, valor=3_000_000)}
    (normal,) = correr_compras([oferta_mercado(20)], perfiles).pujas
    r = correr_compras(
        [oferta_mercado(20)],
        perfiles,
        riesgos={20: riesgo(20, 0.5, lesion=1.0, rol=0.8)},
    )
    (arriesgada,) = r.pujas
    # lambda 0,3 × riesgo 0,5 = 15 % menos
    assert arriesgada.detalle["puja_maxima"] == int(
        normal.detalle["puja_maxima"] * 0.85
    )
    assert arriesgada.detalle["riesgo"] == 0.5
    assert arriesgada.detalle["recorte_riesgo"] == pytest.approx(0.15)
    assert arriesgada.importe <= arriesgada.detalle["puja_maxima"]


def test_explica_el_recorte_por_riesgo():
    perfiles = {20: delantero(20, valor=3_000_000)}
    r = correr_compras(
        [oferta_mercado(20)],
        perfiles,
        riesgos={20: riesgo(20, 0.5, lesion=1.0, rol=0.8)},
    )
    (p,) = r.pujas
    texto = "Riesgo alto (lesión, rol): puja máxima −15 %"
    assert p.detalle["texto_riesgo"] == texto
    assert texto in [f.descripcion for f in p.factores]
    assert [f for f in p.factores if f.descripcion == texto][0].aporte < 0


def test_un_riesgo_despreciable_no_recorta_nada_apreciable_ni_se_menciona():
    perfiles = {20: delantero(20, valor=3_000_000)}
    r = correr_compras(
        [oferta_mercado(20)], perfiles, riesgos={20: riesgo(20, 0.01, rol=0.1)}
    )
    (p,) = r.pujas
    assert p.detalle["texto_riesgo"] is None
    assert not any("Riesgo" in f.descripcion for f in p.factores)


def test_sin_riesgo_la_puja_no_cambia():
    perfiles = {20: delantero(20, valor=3_000_000)}
    (a,) = correr_compras([oferta_mercado(20)], perfiles).pujas
    (b,) = correr_compras([oferta_mercado(20)], perfiles, riesgos={}).pujas
    assert a.detalle == b.detalle
    assert a.detalle["riesgo"] == 0.0


def test_lambda_sale_de_config():
    perfiles = {20: delantero(20, valor=3_000_000)}
    otra = deepcopy(CONFIG)
    otra["riesgo"]["lambda"] = 0.6
    r = correr_compras(
        [oferta_mercado(20)], perfiles, config=otra, riesgos={20: riesgo(20, 0.5)}
    )
    (p,) = r.pujas
    assert p.detalle["recorte_riesgo"] == pytest.approx(0.3)


def test_si_va_a_la_baja_se_dice_siempre_aunque_pese_poco():
    # Delantero muy bueno (entra en el once) que baja un 10 %: no es de los motivos
    # principales, pero tiene que verse.
    p = delantero(20, ep=9.0, valor=3_000_000, delta_7d=-300_000)
    c = _evaluar(p, features_jugador(jugador_id=20, posicion="DEL"))
    assert c.cambio_7d == pytest.approx(-0.1)
    assert c.factores[-1].descripcion == "Ojo: se espera que baje un 10 % esta semana"
    sube = _evaluar(
        replace(p, delta_7d=300_000), features_jugador(jugador_id=20, posicion="DEL")
    )
    assert not any("Ojo" in f.descripcion for f in sube.factores)


@pytest.mark.parametrize(
    ("salida", "motivo"),
    [
        (3_100_000, "El precio de salida supera lo que vale para ti"),
        (2_990_000, "Vale poco más que la salida"),  # con el margen, no llega
    ],
)
def test_el_motivo_no_dice_que_vale_menos_si_vale_mas_que_la_salida(salida, motivo):
    p = _sin_aporte(50, valor=3_000_000)
    j = features_jugador(jugador_id=50)
    o = oferta_mercado(50, salida=salida)
    r = evaluar_oferta(o, p, j, contexto([j]), MIS, PRECIO, 10**9, CONFIG)
    assert r["motivo"].startswith(motivo)


def test_una_oferta_que_se_resuelve_con_la_jornada_empezada_no_llega_a_ella():
    j, p = features_jugador(jugador_id=20, nombre="X"), delantero(20)
    inicio = CORTE + timedelta(hours=3)
    f = contexto([j], siguiente_inicio=inicio)

    def valor(horas):
        o = {**oferta_mercado(20), "fecha_cierre": CORTE + timedelta(hours=horas)}
        return evaluar_oferta(o, p, j, f, MIS, PRECIO, 10**9, CONFIG)

    a_tiempo, tarde = valor(1), valor(12)
    assert not a_tiempo.no_llega and tarde.no_llega
    assert tarde.valor_justo < a_tiempo.valor_justo
