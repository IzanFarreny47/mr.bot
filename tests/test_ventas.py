import json
import random
from copy import deepcopy
from dataclasses import replace
from itertools import combinations

import pytest

from logic.features import PartidoFuturo, Situacion
from logic.optimizer import mejores_onces
from logic.rules import problemas_plantilla, validar_ventas
from logic.valuation import candidatos_jornada, precio_punto
from logic.ventas import (
    ANTES_ACTUALIZACION,
    EN_MERCADO,
    MANTENER,
    PUEDES_ESPERAR,
    VENDER,
    Senales,
    evaluar_ventas,
    precio_venta_esperado,
    vender_para,
)
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import CORTE, contexto, features_jugador
from tests.test_valuation import mi_plantilla, perfil

PRECIO = precio_punto(CONFIG, 5, None)  # 250.000 € por punto, el dinero vale 1
MIS = mi_plantilla((8.0, 6.0, 5.0, 1.0))  # 1-2 POR, 3-8 DEF, 9-14 MED, 15-18 DEL
NEUTRAL = Senales(1.0, 0.9, 0.0, 0.0, False)


def con(mis, jid, **cambios):
    return [replace(p, **cambios) if p.jugador_id == jid else p for p in mis]


def situacion(mis, *, saldo=1_000_000, mercado=()):
    return Situacion(
        CORTE,
        mi_id=99,
        mis_jugadores=tuple(p.jugador_id for p in mis),
        saldo=saldo,
        saldo_futuro=saldo,
        mercado=tuple(mercado),
    )


def correr(
    mis=MIS,
    *,
    sen=None,
    proximos=None,
    fuerza=None,
    mercado=(),
    config=CONFIG,
    precio=PRECIO,
):
    sen = {p.jugador_id: NEUTRAL for p in mis} | (sen or {})
    jugadores = [
        features_jugador(
            jugador_id=p.jugador_id,
            nombre=f"J{p.jugador_id}",
            posicion=p.posicion,
            proximos=(proximos or {}).get(p.jugador_id, ()),
        )
        for p in mis
    ]
    feats = contexto(jugadores, fuerza_rival=fuerza or {})
    return evaluar_ventas(
        situacion(mis, mercado=mercado),
        {p.jugador_id: p for p in mis},
        sen,
        feats,
        precio,
        config,
    )


def por_id(resultado):
    return {v.jugador_id: v for v in resultado.ventas}


def textos(venta):
    return [f.descripcion for f in venta.factores]


def en_el_mercado(jid, vendedor=99):
    return {"jugador_id": jid, "vendedor_id": vendedor, "precio_salida": 1, "valor": 1}


def partidos(rival, n=4):
    return tuple(PartidoFuturo(108 + k, 8 + k, rival, True, None) for k in range(n))


# --- Señales y clasificación -------------------------------------------------------


def test_bajada_esperada_con_ganancia_se_recomienda_vender_con_su_factor():
    mis = con(MIS, 18, delta_7d=-500_000)
    r = correr(mis, sen={18: Senales(1.0, 0.9, -0.01, -0.08, False)})
    v = por_id(r)[18]
    assert v.clasificacion == VENDER
    assert v.precio_venta_esperado == 6_000_000
    assert v.valor_justo == 5_500_000
    assert v.ganancia == 500_000
    assert "Se espera que baje un 8,0 % esta semana" in textos(v)
    assert "bajada" in v.senales
    (rec,) = [x for x in r.recomendaciones if x.accion == "vender"]
    assert (rec.tipo, rec.jugador_id, rec.importe, rec.score) == (
        "venta",
        18,
        6_000_000,
        500_000,
    )


def test_techo_probable_es_una_senal():
    mis = con(MIS, 18, delta_7d=-400_000)
    r = correr(mis, sen={18: Senales(1.0, 0.9, 0.0, -0.01, True)})
    v = por_id(r)[18]
    assert v.clasificacion == VENDER
    assert "Está en su techo de valor: es probable que deje de subir" in textos(v)


def test_techo_y_bajada_juntas_se_explican_en_una_frase():
    mis = con(MIS, 18, delta_7d=-400_000)
    r = correr(mis, sen={18: Senales(1.0, 0.9, 0.0, -0.05, True)})
    assert (
        "Está en su techo de valor y se espera que baje un 5,0 % esta semana"
        in textos(por_id(r)[18])
    )


def test_lesionado_o_sancionado_es_senal_de_venta():
    mis = con(MIS, 18, delta_7d=-400_000, p_juega=0.0)
    r = correr(mis, sen={18: Senales(0.0, 0.0, 0.0, 0.0, False)})
    v = por_id(r)[18]
    assert v.clasificacion == VENDER
    assert "No puede jugar (lesión o sanción)" in textos(v)


def test_perdida_de_titularidad_es_senal_aunque_no_llegue_a_vender():
    r = correr(sen={15: Senales(1.0, 0.2, 0.0, 0.0, False)})
    v = por_id(r)[15]
    assert "perdida_rol" in v.senales
    assert "Pierde la titularidad: solo un 20 % de ser titular" in textos(v)
    # Aporta puntos a mi once: vale más para mí que lo que cobraría.
    assert v.clasificacion == MANTENER
    assert v.ganancia < 0
    assert "vale" in v.motivo
    assert v not in [x for x in r.recomendaciones]


def test_umbral_de_titularidad_sale_de_config():
    sen = {15: Senales(1.0, 0.5, 0.0, 0.0, False)}
    assert "perdida_rol" not in por_id(correr(sen=sen))[15].senales
    cfg = deepcopy(CONFIG)
    cfg["venta"]["umbral_titularidad"] = 0.6
    assert "perdida_rol" in por_id(correr(sen=sen, config=cfg))[15].senales


def test_prescindible_dinero_parado_es_senal():
    v = por_id(correr())[18]
    assert "prescindible" in v.senales
    assert any("No entra en tu once" in t and "dinero parado" in t for t in textos(v))
    assert "prescindible" not in por_id(correr())[15].senales


def test_calendario_malo_es_senal_y_calendario_facil_no():
    proximos = {18: partidos(77)}
    malo = correr(proximos=proximos, fuerza={(77, "DEL"): 0.8})
    assert any(
        "Calendario difícil: sus próximos 4 rivales conceden un 20 % menos" in t
        for t in textos(por_id(malo)[18])
    )
    facil = correr(proximos=proximos, fuerza={(77, "DEL"): 1.2})
    assert "calendario" not in por_id(facil)[18].senales
    sin_dato = correr(proximos=proximos, fuerza={})
    assert "calendario" not in por_id(sin_dato)[18].senales


def test_margen_de_calendario_sale_de_config():
    proximos = {18: partidos(77)}
    fuerza = {(77, "DEL"): 0.93}
    por_defecto = correr(proximos=proximos, fuerza=fuerza)
    assert "calendario" in por_id(por_defecto)[18].senales
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["margen_calendario"] = 0.10
    estricto = correr(proximos=proximos, fuerza=fuerza, config=cfg)
    assert "calendario" not in por_id(estricto)[18].senales


def test_senal_sin_ganancia_suficiente_no_es_vender():
    mis = con(MIS, 18, delta_7d=-100_000)  # ganancia 100k < 300k
    r = correr(mis, sen={18: Senales(1.0, 0.9, 0.0, -0.05, False)})
    v = por_id(r)[18]
    assert v.ganancia == 100_000
    assert v.clasificacion == EN_MERCADO  # prescindible
    assert 18 in {x.jugador_id for x in r.recomendaciones}
    assert {x.accion for x in r.recomendaciones} == {"poner_en_mercado"}


def test_ganancia_sin_senal_no_es_vender():
    # El delantero de 6 pts: vender no compensa lo que puntúa.
    v = por_id(correr())[15]
    assert v.clasificacion == MANTENER
    assert "Sin señales de venta" in v.motivo


def test_prescindible_estable_va_al_mercado_con_liquidez_permanente():
    v = por_id(correr())[18]
    assert (v.clasificacion, v.ganancia) == (EN_MERCADO, 0)


def test_sin_liquidez_permanente_no_se_ponen_prescindibles_en_el_mercado():
    cfg = deepcopy(CONFIG)
    cfg["venta"]["liquidez_permanente"] = False
    r = correr(config=cfg)
    assert por_id(r)[18].clasificacion == MANTENER
    assert r.recomendaciones == ()
    # Los mantener quedan registrados con su porqué.
    registro = {j["jugador_id"]: j for j in r.inputs["jugadores"]}
    assert registro[18]["clasificacion"] == "mantener"
    assert registro[18]["motivo"]


def test_las_mantener_no_se_emiten_pero_se_guardan_en_inputs():
    r = correr()
    emitidos = {x.jugador_id for x in r.recomendaciones}
    assert 15 not in emitidos
    assert {j["jugador_id"] for j in r.inputs["jugadores"]} == {
        p.jugador_id for p in MIS
    }
    json.dumps(r.inputs)


def test_ya_en_el_mercado_se_indica():
    r = correr(mercado=[en_el_mercado(18)])
    v = por_id(r)[18]
    assert v.ya_en_mercado
    assert "ya en el mercado" in v.motivo
    (rec,) = [x for x in r.recomendaciones if x.jugador_id == 18]
    assert rec.detalle["ya_en_mercado"] is True
    # Lo que vende otro manager no cuenta.
    otro = correr(mercado=[en_el_mercado(18, vendedor=7)])
    assert not por_id(otro)[18].ya_en_mercado


def test_cuando_vender_depende_de_si_va_a_bajar_mañana():
    mis = con(MIS, 18, delta_7d=-500_000)
    baja = correr(mis, sen={18: Senales(1.0, 0.9, -0.01, -0.08, False)})
    sube = correr(mis, sen={18: Senales(1.0, 0.9, 0.01, -0.08, False)})
    assert por_id(baja)[18].cuando == ANTES_ACTUALIZACION
    assert por_id(sube)[18].cuando == PUEDES_ESPERAR
    assert (
        por_id(baja)[18].cuando
        == "Véndelo antes de la próxima actualización de valores"
    )
    assert por_id(sube)[18].cuando == "Puedes esperar a mañana"


def test_umbral_de_venta_y_factor_de_precio_salen_de_config():
    mis = con(MIS, 18, delta_7d=-500_000)
    sen = {18: Senales(1.0, 0.9, 0.0, -0.08, False)}
    cfg = deepcopy(CONFIG)
    cfg["venta"]["umbral_venta"] = 600_000
    assert por_id(correr(mis, sen=sen, config=cfg))[18].clasificacion == EN_MERCADO
    cfg = deepcopy(CONFIG)
    cfg["venta"]["factor_precio_juego"] = 1.2
    v = por_id(correr(mis, sen=sen, config=cfg))[18]
    assert v.precio_venta_esperado == 7_200_000
    cfg["venta"]["umbral_bajada"] = 0.10
    assert "bajada" not in por_id(correr(mis, sen=sen, config=cfg))[18].senales


def test_el_precio_de_venta_pierde_valor_cuando_el_dinero_vale_menos():
    cerca_del_reinicio = precio_punto(CONFIG, 15, None)  # valor_dinero 0,1
    assert precio_venta_esperado(MIS[0], cerca_del_reinicio, CONFIG) == 600_000
    assert precio_venta_esperado(MIS[0], PRECIO, CONFIG) == 6_000_000


def test_umbral_de_ep_prescindible_sale_de_config():
    cfg = deepcopy(CONFIG)
    cfg["venta"]["umbral_ep_prescindible"] = -1.0
    assert "prescindible" not in por_id(correr(config=cfg))[18].senales


# --- Restricciones duras -----------------------------------------------------------


def plantilla_con_dos_reservas_de_delantero():
    """Solo hay 4 delanteros: 15 y 16 titulares y 17 y 18 se disputan la tercera plaza,
    con el mismo EP. Vender a los dos dejaría 2 delanteros (mínimo 3)."""
    mis = [p for p in MIS if p.jugador_id not in (17, 18)]
    mis.append(perfil(17, "DEL", 1.0, delta_7d=-500_000))
    mis.append(perfil(18, "DEL", 1.0, delta_7d=-400_000))
    return mis


def test_no_recomienda_vender_a_los_dos_si_dejan_menos_de_tres_delanteros():
    mis = plantilla_con_dos_reservas_de_delantero()
    sen = {
        17: Senales(1.0, 0.9, 0.0, -0.08, False),
        18: Senales(1.0, 0.9, 0.0, -0.08, False),
    }
    r = correr(mis, sen=sen)
    ventas = por_id(r)
    assert ventas[17].clasificacion == VENDER
    # La de menor ganancia se queda, con su porqué.
    assert ventas[18].clasificacion == MANTENER
    assert "mínimos por posición" in ventas[18].motivo
    vendidos = [v.jugador_id for v in r.ventas if v.clasificacion == VENDER]
    assert validar_ventas(vendidos, mis, CONFIG) == []


def test_un_delantero_imprescindible_no_se_vende_aunque_sea_buen_negocio():
    # 3 delanteros exactos: vender a cualquiera deja la plantilla sin once.
    mis = [p for p in MIS if p.jugador_id != 18]
    mis = con(mis, 17, delta_7d=-3_000_000)
    r = correr(mis, sen={17: Senales(1.0, 0.9, 0.0, -0.4, False)})
    assert por_id(r)[17].clasificacion == MANTENER
    assert not [x for x in r.recomendaciones if x.accion == "vender"]


def test_sin_once_valido_tras_vender_se_rebaja_a_mantener():
    # 2 porteros con el mismo EP: uno sobra, el otro no se puede vender.
    sen = {
        1: Senales(1.0, 0.9, 0.0, -0.08, False),
        2: Senales(1.0, 0.9, 0.0, -0.08, False),
    }
    mis = con(con(MIS, 1, delta_7d=-600_000), 2, delta_7d=-500_000)
    r = correr(mis, sen=sen)
    vendidos = [v.jugador_id for v in r.ventas if v.clasificacion == VENDER]
    assert vendidos == [1]
    assert validar_ventas(vendidos, mis, CONFIG) == []


def test_los_prescindibles_en_mercado_tampoco_rompen_los_minimos():
    # 15 jugadores justos de mínimos (2 POR, 5 DEF, 5 MED, 3 DEL): solo el 2.º portero
    # puede ir al mercado.
    mis = [p for p in MIS if p.jugador_id not in (8, 14, 18)]
    r = correr(mis)
    mercado = [v.jugador_id for v in r.ventas if v.clasificacion == EN_MERCADO]
    assert len(mercado) <= 1
    assert all(p.posicion == "POR" for p in mis if p.jugador_id in mercado)
    assert validar_ventas(mercado, mis, CONFIG) == []


def test_avisa_si_la_venta_rompe_un_minimo_recomendado():
    mis = con(MIS, 18, delta_7d=-500_000)
    r = correr(mis, sen={18: Senales(1.0, 0.9, 0.0, -0.08, False)})
    # 4 DEL → 3 (recomendado 4): permitido pero se avisa.
    assert any("te quedarían 3 DEL (recomendado 4)" in a for a in r.alertas)
    sin_venta = correr()
    assert not any("te quedarían" in a for a in sin_venta.alertas)


@pytest.mark.parametrize("semilla", range(4))
def test_nunca_recomienda_una_venta_que_deje_la_plantilla_invalida(semilla):
    azar = random.Random(semilla)
    mis = list(MIS)
    for p in MIS:
        mis = con(mis, p.jugador_id, delta_7d=-azar.choice([0, 200_000, 800_000]))
    mis = con(mis, 18, p_juega=azar.choice([0.0, 1.0]))
    sen = {
        p.jugador_id: Senales(1.0, azar.random(), 0.0, -azar.choice([0.0, 0.1]), False)
        for p in mis
    }
    r = correr(mis, sen=sen)
    elegidos = [v.jugador_id for v in r.ventas if v.clasificacion != MANTENER]
    assert validar_ventas(elegidos, mis, CONFIG) == []


# --- Vender para conseguir X ---------------------------------------------------------


def plantilla_chica():
    """16 jugadores: 2 POR, 5 DEF, 5 MED, 4 DEL, con EP y valores distintos."""
    return [
        perfil(1, "POR", 5.0, 4_000_000),
        perfil(2, "POR", 2.0, 3_000_000, delta_7d=-300_000),
        *[perfil(3 + i, "DEF", ep, 5_000_000) for i, ep in enumerate((4, 4, 4, 3, 3))],
        *[perfil(8 + i, "MED", ep, 5_000_000) for i, ep in enumerate((5, 4, 4, 3, 3))],
        perfil(13, "DEL", 7.0, 8_000_000),
        perfil(14, "DEL", 5.0, 6_000_000),
        perfil(15, "DEL", 3.0, 4_000_000, delta_7d=-100_000),
        perfil(16, "DEL", 1.0, 2_000_000),
    ]


def plan_para(mis, objetivo, *, saldo=1_000_000, mercado=(), config=CONFIG, excluir=()):
    feats = contexto(
        [
            features_jugador(
                jugador_id=p.jugador_id, nombre=f"J{p.jugador_id}", posicion=p.posicion
            )
            for p in mis
        ]
    )
    return vender_para(
        objetivo,
        situacion(mis, saldo=saldo, mercado=mercado),
        {p.jugador_id: p for p in mis},
        feats,
        PRECIO,
        config,
        excluir,
    )


def test_vender_para_no_propone_a_quien_ya_sale():
    mis = plantilla_chica()
    mejor = plan_para(mis, 3_000_000)[0].jugadores
    assert mejor
    otros = plan_para(mis, 3_000_000, excluir=set(mejor))
    for plan in otros:
        assert plan.suficiente
        assert not set(mejor) & set(plan.jugadores)
        # Los que ya salen no cuentan como plantilla: se sigue dejando un once válido.
        restantes = [p for p in mis if p.jugador_id not in {*plan.jugadores, *mejor}]
        assert problemas_plantilla(restantes, CONFIG) == []


def test_vender_para_alcanza_el_objetivo_deja_once_valido_y_minimos():
    mis = plantilla_chica()
    objetivo = 8_000_000  # faltan 7M
    planes = plan_para(mis, objetivo)
    assert planes
    for plan in planes:
        assert plan.suficiente
        assert 1_000_000 + plan.ingreso >= objetivo
        restantes = [p for p in mis if p.jugador_id not in plan.jugadores]
        assert problemas_plantilla(restantes, CONFIG) == []
        assert plan.ingreso == sum(
            p.valor for p in mis if p.jugador_id in plan.jugadores
        )
        assert len(plan.jugadores) <= CONFIG["venta"]["max_ventas_plan"]


def test_el_plan_elegido_es_el_de_menor_perdida_comparado_con_fuerza_bruta():
    mis = plantilla_chica()
    falta = 9_000_000
    planes = plan_para(mis, 1_000_000 + falta)

    def ep(plantilla, k):
        onces = mejores_onces(candidatos_jornada(plantilla, k), CONFIG, n=1)
        return onces[0].ep_total if onces else 0.0

    def perdida(vendidos):
        resto = [p for p in mis if p.jugador_id not in vendidos]
        return sum(0.85**k * (ep(mis, k) - ep(resto, k)) for k in range(4))

    validos = []
    for n in range(1, CONFIG["venta"]["max_ventas_plan"] + 1):
        for combo in combinations(mis, n):
            ids = {p.jugador_id for p in combo}
            if sum(p.valor for p in combo) < falta:
                continue
            if problemas_plantilla([p for p in mis if p.jugador_id not in ids], CONFIG):
                continue
            validos.append(perdida(ids))
    assert validos
    assert planes[0].perdida_ep_h == pytest.approx(min(validos))
    # Las alternativas no son mejores que el plan elegido y van de mejor a peor.
    perdidas = [p.perdida_ep_h for p in planes]
    assert perdidas == sorted(perdidas)
    assert len({p.jugadores for p in planes}) == len(planes)
    assert len(planes) <= 1 + CONFIG["alineacion"]["alternativas"]


def test_a_igual_perdida_se_prefiere_vender_al_que_va_a_bajar():
    # El 2.º portero (-300k a 7 días) y el 4.º delantero valen distinto, pero ninguno
    # entra en el once: misma pérdida (0). Para 2M, vale cualquiera; gana el que baja.
    mis = plantilla_chica()
    (mejor, *_) = plan_para(mis, 1_000_000 + 2_000_000)
    assert mejor.perdida_ep_h == pytest.approx(0.0)
    assert mejor.valor_futuro_perdido <= 0
    assert mejor.jugadores in {(2,), (16,)}
    assert mejor.jugadores == (2,)  # delta_7d -300.000 frente a 0


def test_si_el_saldo_ya_llega_el_plan_esta_vacio_con_mensaje():
    (plan,) = plan_para(plantilla_chica(), 10_000_000, saldo=50_000_000)
    assert plan.jugadores == ()
    assert plan.suficiente
    assert "ya llega" in plan.factores[0].descripcion


def test_si_es_imposible_lo_dice():
    # 15 jugadores justos de mínimos y 2 porteros: no hay con qué conseguir 90M.
    mis = [p for p in plantilla_chica() if p.jugador_id not in (16,)]
    (plan,) = plan_para(mis, 90_000_000)
    assert plan.jugadores == ()
    assert not plan.suficiente
    assert "No se llega a 90,0M" in plan.factores[0].descripcion


def test_nunca_propone_vender_lo_que_rompe_los_minimos_aunque_haga_falta():
    mis = [p for p in plantilla_chica() if p.jugador_id != 16]  # 3 DEL justos
    planes = plan_para(mis, 20_000_000)
    for plan in planes:
        restantes = [p for p in mis if p.jugador_id not in plan.jugadores]
        assert problemas_plantilla(restantes, CONFIG) == []


def test_el_plan_usa_los_limites_de_config():
    mis = plantilla_chica()
    cfg = deepcopy(CONFIG)
    cfg["venta"]["max_ventas_plan"] = 1
    planes = plan_para(mis, 1_000_000 + 7_000_000, config=cfg)
    assert all(len(p.jugadores) <= 1 for p in planes)
    # Con un solo jugador, 7M solo se alcanzan vendiendo al delantero de 8M.
    assert [p.jugadores for p in planes] == [(13,)]
    cfg = deepcopy(CONFIG)
    cfg["alineacion"]["alternativas"] = 0
    assert len(plan_para(mis, 3_000_000, config=cfg)) == 1


def test_candidatos_plan_limita_la_busqueda_a_los_de_menor_aporte():
    mis = plantilla_chica()
    cfg = deepcopy(CONFIG)
    cfg["venta"]["candidatos_plan"] = 2
    planes = plan_para(mis, 1_000_000 + 2_000_000, config=cfg)
    assert {j for p in planes for j in p.jugadores} <= {
        2,
        15,
    }  # los dos de menor aporte (empate por id)


def test_explica_el_plan_y_si_ya_esta_en_el_mercado():
    mis = plantilla_chica()
    (mejor, *_) = plan_para(mis, 3_000_000, mercado=[en_el_mercado(2)])
    descripciones = [f.descripcion for f in mejor.factores]
    assert any(d.startswith("Ingresas ") for d in descripciones)
    assert any(d.startswith("Pierdes ") and "pts esperados" in d for d in descripciones)
    assert "Ya en el mercado: J2" in descripciones
