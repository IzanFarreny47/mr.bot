import dataclasses
import json
import math
import sqlite3
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from statistics import NormalDist

import pytest

import main
from logic import competencia, rivals
from logic.compras import _factores_rivales, evaluar_oferta
from logic.features import DatosLiga, DatosMotor, Situacion
from logic.recommender import ejecutar_motor
from logic.rivals import (
    ModeloRivales,
    PerfilRival,
    construir_modelo,
    probabilidad_puja,
    pujas_rivales_esperadas,
    subastas_observadas,
    valor_defensivo,
)
from logic.valuation import PerfilJugador
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import (
    CONFIG_MOTOR,
    CORTE,
    PRECIO,
    con_mercado,
    contexto,
    correr_compras,
    delantero,
    features_jugador,
    liga_con_fichable,
    mi_plantilla,
    mini_liga,
    oferta_fichable,
    oferta_mercado,
    situacion_motor,
)

YO = 99
MIS = mi_plantilla()
DEL = {"POR": 0.2, "DEF": 0.2, "MED": 0.2, "DEL": 1.0}
BASE = {"POR": 0.2, "DEF": 0.2, "MED": 0.2, "DEL": 0.2}  # necesidad_base en todas


def hace(dias, horas=0):
    return CORTE - timedelta(days=dias) + timedelta(hours=horas)


def evento(
    jid=1, fecha=None, tipo="compra", comprador=1, vendedor=None, precio=1_100_000
):
    return {
        "evento_id": 1,
        "jugador_id": jid,
        "fecha": fecha or hace(2),
        "tipo": tipo,
        "comprador_id": comprador,
        "vendedor_id": vendedor,
        "precio": precio,
    }


def valores(jid=1, serie=None):
    serie = serie or {date(2026, 1, 1): 1_000_000}
    return [{"jugador_id": jid, "fecha": f, "valor": v} for f, v in serie.items()]


def datos_motor(*series):
    return DatosMotor(valores=[v for s in series for v in s])


def liga(eventos=(), resultados=(), plantillas=None, puntos=None, rivales=(1, 2, 3)):
    managers = [{"id": YO, "nombre": "Yo", "es_yo": True}]
    managers += [{"id": i, "nombre": f"Rival {i}", "es_yo": False} for i in rivales]
    return DatosLiga(
        managers=tuple(managers),
        eventos=tuple(eventos),
        resultados=tuple(resultados),
        plantillas_rivales=plantillas or {},
        puntos=puntos or {},
    )


def sit(**kw):
    return Situacion(CORTE, mi_id=YO, liga=liga(**kw))


def modelo_de(eventos=(), valores_=None, config=CONFIG, **kw):
    datos = datos_motor(valores_ if valores_ is not None else valores())
    return construir_modelo(datos, sit(eventos=eventos, **kw), config, CORTE)


def perfil(rid, *, mediana=1.1, sigma=0.1, cpw=1.0, necesidades=None, distancia=None):
    return PerfilRival(
        rid, 10, mediana, sigma, cpw, dict(necesidades or BASE), None, distancia, 1.0
    )


def modelo(*perfiles, actividad_media=1.0):
    return ModeloRivales(
        {p.manager_id: p for p in perfiles},
        1.08,
        0.1,
        20,
        1.0,
        nombres={p.manager_id: f"Rival {p.manager_id}" for p in perfiles},
        actividad_media=actividad_media,
    )


OFERTA = {"jugador_id": 5, "precio_salida": 900_000, "valor": 1_000_000}


# --- Subastas observadas -----------------------------------------------------------


def test_el_ratio_usa_el_valor_del_dia_anterior():
    fecha = datetime(2026, 10, 17, 3, tzinfo=UTC)  # 05:00 en Madrid
    serie = {date(2026, 10, 16): 1_000_000, date(2026, 10, 17): 2_000_000}
    (s,) = subastas_observadas(
        liga(eventos=[evento(fecha=fecha, precio=1_100_000)]),
        valores(serie=serie),
        YO,
        CORTE,
    )
    assert s.valor == 1_000_000
    assert s.log_ratio == pytest.approx(math.log(1.1))


def test_el_dia_anterior_es_el_de_madrid_no_el_de_utc():
    # 23:30 UTC del 16 ya es el 17 en Madrid: el día anterior es el 16.
    fecha = datetime(2026, 10, 16, 23, 30, tzinfo=UTC)
    serie = {date(2026, 10, 15): 800_000, date(2026, 10, 16): 1_000_000}
    (s,) = subastas_observadas(
        liga(eventos=[evento(fecha=fecha)]), valores(serie=serie), YO, CORTE
    )
    assert s.valor == 1_000_000


def test_si_falta_el_dia_anterior_usa_el_mas_reciente_anterior():
    fecha = datetime(2026, 10, 17, 3, tzinfo=UTC)
    serie = {date(2026, 10, 14): 900_000, date(2026, 10, 17): 2_000_000}
    (s,) = subastas_observadas(
        liga(eventos=[evento(fecha=fecha, precio=990_000)]),
        valores(serie=serie),
        YO,
        CORTE,
    )
    assert s.valor == 900_000
    assert s.log_ratio == pytest.approx(math.log(1.1))


def test_sin_valor_anterior_la_compra_se_descarta():
    fecha = datetime(2026, 10, 17, 3, tzinfo=UTC)
    serie = {date(2026, 10, 17): 2_000_000}
    assert not subastas_observadas(
        liga(eventos=[evento(fecha=fecha)]), valores(serie=serie), YO, CORTE
    )
    assert not subastas_observadas(liga(eventos=[evento(jid=7)]), valores(), YO, CORTE)


def test_solo_cuentan_las_compras_al_mercado_de_otros_managers():
    eventos = [
        evento(),
        evento(comprador=YO),
        evento(tipo="traspaso", comprador=1, vendedor=2),
        evento(tipo="clausulazo", comprador=1, vendedor=2),
        evento(tipo="cesion", comprador=1, vendedor=2),
        evento(tipo="vuelta_cesion", comprador=1, vendedor=2),
        evento(tipo="venta", comprador=None, vendedor=1),
        evento(fecha=CORTE + timedelta(hours=1)),
    ]
    subastas = subastas_observadas(liga(eventos=eventos), valores(), YO, CORTE)
    assert [(s.comprador_id, s.precio) for s in subastas] == [(1, 1_100_000)]


# --- Perfil de cada rival ----------------------------------------------------------


def test_sin_compras_el_rival_es_la_media_de_la_liga():
    m = modelo_de(eventos=[evento(comprador=2, precio=1_200_000)] * 2)
    k = CONFIG["rivales"]["prior_compras"]
    mu_liga = (2 * math.log(1.2) + k * math.log(1.08)) / (2 + k)
    sigma_liga = math.sqrt(k * 0.1**2 / (2 + k))
    assert m.liga_mediana == pytest.approx(math.exp(mu_liga))
    assert m.liga_sigma == pytest.approx(sigma_liga)
    sin_compras = m.perfiles[1]
    assert sin_compras.n_compras == 0
    assert sin_compras.mediana_ratio == pytest.approx(m.liga_mediana)
    assert sin_compras.sigma_log == pytest.approx(m.liga_sigma)
    propio = m.perfiles[2]
    assert propio.n_compras == 2
    assert propio.mediana_ratio == pytest.approx(
        math.exp((2 * math.log(1.2) + k * mu_liga) / (2 + k))
    )
    assert propio.mediana_ratio > m.liga_mediana


def test_con_muchas_compras_el_perfil_es_el_suyo():
    eventos = [evento(comprador=2, precio=1_500_000)] * 200
    m = modelo_de(eventos=eventos)
    assert m.perfiles[2].mediana_ratio == pytest.approx(1.5, rel=0.01)
    assert m.perfiles[2].confianza > 0.95
    assert m.confianza > 0.95


def test_sin_eventos_usa_los_valores_de_config_y_la_confianza_es_baja():
    m = modelo_de()
    cfg = CONFIG["mercado"]
    assert m.n_subastas == 0
    assert m.liga_mediana == pytest.approx(1 + cfg["sobrepago_rival_por_defecto"])
    assert m.liga_sigma == pytest.approx(cfg["dispersion_pujas_rivales"])
    assert m.confianza == 0.0
    assert set(m.perfiles) == {1, 2, 3}
    for p in m.perfiles.values():
        assert p.mediana_ratio == pytest.approx(m.liga_mediana)
        assert p.confianza == 0.0
        assert p.saldo_flujo is None
        assert p.compras_por_semana == 0.0
        assert any("Sin compras observadas" in f for f in p.factores)


def test_el_modelo_no_incluye_al_manager_que_soy_yo():
    assert YO not in modelo_de().perfiles


def test_la_actividad_son_las_compras_por_semana_de_la_ventana():
    eventos = [
        evento(fecha=hace(1)),
        evento(fecha=hace(10)),
        evento(fecha=hace(20)),
        evento(fecha=hace(30)),  # fuera de los 21 días
    ]
    m = modelo_de(eventos=eventos)
    assert m.perfiles[1].compras_por_semana == pytest.approx(3 / 3)
    assert m.perfiles[2].compras_por_semana == 0.0
    assert m.actividad_media == pytest.approx(1 / 3)


def test_la_actividad_cuenta_compras_sin_valor_conocido():
    m = modelo_de(eventos=[evento(jid=7)])  # el jugador 7 no tiene valores
    assert m.n_subastas == 0
    assert m.perfiles[1].n_compras == 0
    assert m.perfiles[1].compras_por_semana == pytest.approx(1 / 3)


def test_necesidades_respecto_a_los_minimos_recomendados():
    plantilla = ("POR",) * 2 + ("DEF",) * 3 + ("MED",) * 7  # sin delanteros
    m = modelo_de(plantillas={1: plantilla})
    n = m.perfiles[1].necesidades
    # base + (1 − base) × falta; mínimos 2 POR, 6 DEF, 6 MED, 4 DEL
    assert n["POR"] == pytest.approx(0.2)
    assert n["DEF"] == pytest.approx(0.2 + 0.8 * 3 / 6)
    assert n["MED"] == pytest.approx(0.2)
    assert n["DEL"] == pytest.approx(1.0)
    assert m.perfiles[2].necesidades == BASE
    assert any("Plantilla desconocida" in f for f in m.perfiles[2].factores)
    assert not any("Plantilla desconocida" in f for f in m.perfiles[1].factores)


def test_saldo_por_flujo_suma_ventas_cobros_y_resta_compras():
    primero = hace(10)
    eventos = [
        evento(fecha=primero, comprador=1, precio=3_000_000),
        evento(
            fecha=hace(9), tipo="venta", comprador=None, vendedor=1, precio=1_000_000
        ),
        evento(fecha=hace(8), tipo="traspaso", comprador=2, vendedor=1, precio=500_000),
        evento(
            fecha=hace(7), tipo="clausulazo", comprador=1, vendedor=2, precio=2_000_000
        ),
        evento(fecha=hace(6), tipo="cesion", comprador=1, vendedor=2, precio=9_000_000),
    ]
    resultados = [
        {
            "jornada_id": 1,
            "manager_id": 1,
            "puntos": 50,
            "cobro": 5_000_000,
            "fin": hace(11),
        },
        {
            "jornada_id": 2,
            "manager_id": 1,
            "puntos": 60,
            "cobro": 700_000,
            "fin": hace(5),
        },
        {
            "jornada_id": 3,
            "manager_id": 2,
            "puntos": 40,
            "cobro": 400_000,
            "fin": hace(4),
        },
        {
            "jornada_id": 4,
            "manager_id": 1,
            "puntos": 70,
            "cobro": 800_000,
            "fin": hace(-1),
        },
    ]
    m = modelo_de(eventos=eventos, resultados=resultados)
    # −3M + 1M + 0,5M − 2M + 0,7M (el cobro anterior al primer evento y el posterior
    # al corte no cuentan; la cesión no es dinero de mercado).
    assert m.perfiles[1].saldo_flujo == -2_800_000
    assert m.perfiles[2].saldo_flujo == -500_000 + 2_000_000 + 400_000
    assert m.perfiles[3].saldo_flujo == 0


def test_distancia_en_puntos_con_signo():
    m = modelo_de(puntos={YO: 100, 1: 130, 2: 90})
    assert m.perfiles[1].distancia_puntos == 30
    assert m.perfiles[2].distancia_puntos == -10
    assert m.perfiles[3].distancia_puntos is None


def test_las_franjas_de_valor_desvian_el_sobrepago():
    # Todas por encima de la salida (en la cola): las baratas un +50 %, las caras +5 %.
    eventos = [evento(jid=1, precio=750_000)] * 5 + [
        evento(jid=2, precio=21_000_000)
    ] * 5
    series = valores(1, {date(2026, 1, 1): 500_000}) + valores(
        2, {date(2026, 1, 1): 20_000_000}
    )
    m = modelo_de(eventos=eventos, valores_=series)
    assert len(m.ajustes_franja) == 4
    assert m.ajustes_franja[0] > 0 > m.ajustes_franja[3]
    assert m.ajustes_franja[1] == m.ajustes_franja[2] == 0
    barato = {"jugador_id": 1, "precio_salida": 400_000, "valor": 500_000}
    caro = {"jugador_id": 2, "precio_salida": 19_000_000, "valor": 20_000_000}
    assert rivals.sobrepago_tipico(barato, m, CONFIG) > rivals.sobrepago_tipico(
        caro, m, CONFIG
    )
    sin_franjas = deepcopy(CONFIG)
    sin_franjas["rivales"]["franjas_valor"] = []
    m2 = modelo_de(eventos=eventos, valores_=series, config=sin_franjas)
    assert m2.ajustes_franja == ()
    # La mediana de la mezcla: entre la salida (la masa) y la mediana de la cola.
    assert 0 < rivals.sobrepago_tipico(barato, m2, sin_franjas) < m2.liga_mediana - 1


def test_sobrepago_tipico_es_none_sin_subastas():
    assert rivals.sobrepago_tipico(OFERTA, modelo_de(), CONFIG) is None


# --- Probabilidad de puja ----------------------------------------------------------


def test_q_con_y_sin_necesidad():
    q_base, peso = CONFIG["rivales"]["q_base"], CONFIG["rivales"]["peso_necesidad"]
    m = modelo(perfil(1, necesidades=DEL))
    p = m.perfiles[1]
    assert probabilidad_puja(p, "DEL", m, CONFIG) == pytest.approx(q_base)
    sin_necesidad = q_base * (peso * 0.2 + (1 - peso))
    assert probabilidad_puja(p, "MED", m, CONFIG) == pytest.approx(sin_necesidad)
    assert probabilidad_puja(p, None, m, CONFIG) == pytest.approx(sin_necesidad)


def test_q_escala_con_la_actividad_relativa_y_se_acota():
    m = modelo(perfil(1, cpw=2.0), perfil(2, cpw=0.0), perfil(3, cpw=100.0))
    sin_necesidad = 0.35 * (0.6 * 0.2 + 0.4)
    assert probabilidad_puja(m.perfiles[1], "DEL", m, CONFIG) == pytest.approx(
        2 * sin_necesidad
    )
    assert probabilidad_puja(m.perfiles[2], "DEL", m, CONFIG) == 0.0
    assert (
        probabilidad_puja(m.perfiles[3], "DEL", m, CONFIG) == CONFIG["rivales"]["q_max"]
    )


def test_si_nadie_ha_comprado_la_actividad_relativa_es_1():
    m = modelo(perfil(1, cpw=0.0), actividad_media=0.0)
    assert probabilidad_puja(m.perfiles[1], "DEL", m, CONFIG) == pytest.approx(
        0.35 * (0.6 * 0.2 + 0.4)
    )


def test_los_parametros_de_q_salen_de_config():
    m = modelo(perfil(1, necesidades=DEL))
    base = probabilidad_puja(m.perfiles[1], "MED", m, CONFIG)
    for clave, valor in (("q_base", 0.5), ("peso_necesidad", 0.0), ("q_max", 0.1)):
        otra = deepcopy(CONFIG)
        otra["rivales"][clave] = valor
        assert probabilidad_puja(m.perfiles[1], "MED", m, otra) != base


# --- p_ganar -----------------------------------------------------------------------


def test_p_ganar_crece_y_queda_entre_nadie_puja_y_1():
    m = modelo(perfil(1, mediana=1.1), perfil(2, mediana=1.2, sigma=0.15))
    q = [probabilidad_puja(p, None, m, CONFIG) for p in m.perfiles.values()]
    nadie = (1 - q[0]) * (1 - q[1])
    ps = [rivals.p_ganar(OFERTA, x, m, CONFIG) for x in range(0, 3_000_000, 50_000)]
    assert ps == sorted(ps)
    assert ps[0] == pytest.approx(nadie)
    assert all(nadie - 1e-12 <= p <= 1 for p in ps)
    assert ps[-1] == pytest.approx(1)
    assert rivals.p_ganar(OFERTA, -5, m, CONFIG) == pytest.approx(nadie)


def test_p_ganar_en_la_mediana_de_un_unico_rival():
    m = modelo(perfil(1, mediana=1.1))
    sin_corte = deepcopy(CONFIG)
    sin_corte["rivales"]["umbral_masa"] = -0.99  # la cola casi sin truncar
    q = probabilidad_puja(m.perfiles[1], None, m, sin_corte)
    esperado = 1 - q + q * 0.5
    # Los rivales pujan contra el precio de salida (900.000), no contra el valor.
    assert rivals.p_ganar(OFERTA, 990_000, m, sin_corte) == pytest.approx(esperado)


def test_quien_vende_el_jugador_no_puja_por_el():
    m = modelo(perfil(1), perfil(2))
    q = probabilidad_puja(m.perfiles[1], None, m, CONFIG)
    con_vendedor = {**OFERTA, "vendedor_id": 1}
    assert rivals.p_ganar(con_vendedor, 0, m, CONFIG) == pytest.approx(1 - q)


def test_un_rival_que_sobrepaga_mas_baja_mi_probabilidad():
    barato = modelo(perfil(1, mediana=1.0))
    caro = modelo(perfil(1, mediana=1.4))
    assert rivals.p_ganar(OFERTA, 1_100_000, barato, CONFIG) > rivals.p_ganar(
        OFERTA, 1_100_000, caro, CONFIG
    )


def test_competencia_usa_el_modelo_y_sin_el_es_la_provisional():
    m = modelo(perfil(1))
    x = 1_050_000
    assert competencia.p_ganar(OFERTA, x, CONFIG, m) == rivals.p_ganar(
        OFERTA, x, m, CONFIG
    )
    provisional = competencia.p_ganar(OFERTA, x, CONFIG)
    assert competencia.p_ganar(OFERTA, x, CONFIG, None) == provisional
    # Un modelo sin ningún rival conocido no puede decir "nadie puja".
    vacio = modelo()
    assert competencia.p_ganar(OFERTA, x, CONFIG, vacio) == provisional
    assert provisional != competencia.p_ganar(OFERTA, x, CONFIG, m)


def test_pujas_rivales_p50_y_p80_a_mano():
    cfg = deepcopy(CONFIG)
    cfg["rivales"]["q_base"] = 0.5  # q = 0,5 con necesidad 1 y actividad media
    cfg["rivales"]["umbral_masa"] = -0.99  # la cola casi sin truncar
    m = modelo(perfil(1, mediana=1.0, sigma=0.1, necesidades=DEL))
    oferta = {**OFERTA, "posicion": "DEL"}
    p50, p80 = pujas_rivales_esperadas(oferta, m, cfg)
    # Condicionado a que puje: G(x) = 0,5 + 0,5 F(x); p50 → F = 0,5; p80 → F = 0,8.
    # Sobre el precio de salida (900.000).
    assert p50 == pytest.approx(900_000, rel=1e-6)
    z = NormalDist().inv_cdf(0.8)
    assert p80 == pytest.approx(900_000 * math.exp(0.1 * z), rel=1e-6)
    assert p50 <= p80


def test_p50_no_supera_a_p80_con_varios_rivales_y_sin_rivales_es_cero():
    m = modelo(perfil(1, mediana=1.1), perfil(2, mediana=1.3, sigma=0.2), perfil(3))
    p50, p80 = pujas_rivales_esperadas(OFERTA, m, CONFIG)
    assert 0 < p50 <= p80
    assert pujas_rivales_esperadas(OFERTA, modelo(), CONFIG) == (0, 0)
    inactivos = modelo(perfil(1, cpw=0.0), perfil(2, cpw=0.0))
    assert pujas_rivales_esperadas(OFERTA, inactivos, CONFIG) == (0, 0)


def test_rival_mas_probable_y_rivales_esperados():
    m = modelo(
        perfil(1, necesidades=BASE),
        perfil(2, necesidades=DEL),
        perfil(3, necesidades=BASE),
    )
    oferta = {**OFERTA, "posicion": "DEL"}
    assert rivals.rival_mas_probable(oferta, m, CONFIG) == (2, pytest.approx(0.35))
    esperados = 2 * 0.35 * (0.6 * 0.2 + 0.4) + 0.35
    assert rivals.rivales_esperados(oferta, m, CONFIG) == pytest.approx(esperados)
    assert rivals.rival_mas_probable(oferta, modelo(), CONFIG) is None


# --- Defensiva ---------------------------------------------------------------------


def test_defensiva_solo_con_rival_directo_que_necesita_la_posicion():
    oferta = {**OFERTA, "posicion": "DEL"}
    m = modelo(
        perfil(1, necesidades=DEL, distancia=10),  # directo y necesita: vale
        perfil(2, necesidades=DEL, distancia=200),  # necesita pero no es directo
        perfil(3, necesidades=BASE, distancia=5),  # directo pero no necesita
        perfil(4, necesidades=DEL, distancia=None),  # distancia desconocida
    )
    d = valor_defensivo(oferta, 10.0, 250_000, m, CONFIG)
    assert (d.rival_id, d.distancia_puntos) == (1, 10)
    assert d.q == pytest.approx(0.35)
    assert d.valor == round(0.3 * 0.35 * 10.0 * 250_000)  # 262.500
    assert (
        valor_defensivo({**OFERTA, "posicion": "MED"}, 10.0, 250_000, m, CONFIG) is None
    )
    assert valor_defensivo(oferta, 0.0, 250_000, m, CONFIG) is None
    sin_directos = modelo(perfil(2, necesidades=DEL, distancia=200))
    assert valor_defensivo(oferta, 10.0, 250_000, sin_directos, CONFIG) is None


def test_defensiva_elige_al_rival_directo_con_mas_q_y_cuenta_ir_por_detras():
    oferta = {**OFERTA, "posicion": "DEL"}
    m = modelo(
        perfil(1, necesidades=DEL, distancia=10, cpw=1.0),
        perfil(2, necesidades=DEL, distancia=-40, cpw=2.0),
    )
    d = valor_defensivo(oferta, 10.0, 250_000, m, CONFIG)
    assert (d.rival_id, d.distancia_puntos) == (2, -40)
    assert d.q == pytest.approx(0.7)
    # El vendedor no puja por su propio jugador.
    d = valor_defensivo({**oferta, "vendedor_id": 2}, 10.0, 250_000, m, CONFIG)
    assert d.rival_id == 1


def test_el_factor_defensivo_sale_de_config():
    oferta = {**OFERTA, "posicion": "DEL"}
    m = modelo(perfil(1, necesidades=DEL, distancia=10))
    otra = deepcopy(CONFIG)
    otra["rivales"]["factor_defensivo"] = 0.6
    base = valor_defensivo(oferta, 10.0, 250_000, m, CONFIG).valor
    assert valor_defensivo(oferta, 10.0, 250_000, m, otra).valor == 2 * base
    otra["rivales"]["distancia_rival_directo"] = 5
    assert valor_defensivo(oferta, 10.0, 250_000, m, otra) is None


# --- Sin mirar al futuro -----------------------------------------------------------


def test_lo_posterior_al_corte_no_cambia_el_modelo():
    pasado = [evento(fecha=hace(3), comprador=1), evento(fecha=hace(2), comprador=2)]
    resultados = [
        {
            "jornada_id": 1,
            "manager_id": 1,
            "puntos": 50,
            "cobro": 700_000,
            "fin": hace(1),
        }
    ]
    futuro = [
        evento(fecha=CORTE + timedelta(hours=1), comprador=1, precio=9_000_000),
        evento(
            fecha=CORTE + timedelta(days=2), tipo="venta", comprador=None, vendedor=2
        ),
    ]
    resultados_futuros = [
        {
            "jornada_id": 2,
            "manager_id": 1,
            "puntos": 99,
            "cobro": 9_000_000,
            "fin": hace(-1),
        }
    ]
    serie = {date(2026, 1, 1): 1_000_000}
    con_futuro = {**serie, date(2026, 10, 19): 50_000_000}
    antes = modelo_de(pasado, valores(serie=serie), resultados=resultados)
    despues = modelo_de(
        pasado + futuro,
        valores(serie=con_futuro),
        resultados=resultados + resultados_futuros,
    )
    assert antes == despues


# --- Integración con D1 ------------------------------------------------------------


def _sin_aporte(jid, valor=3_000_000):
    """No entra en mi once, pero tiene EP en el horizonte (para la defensiva)."""
    return PerfilJugador(jid, "DEL", valor, 0, 1.0, 0.0, (0.5,) * 4, valor)


def test_d1_con_modelo_informa_de_las_pujas_rivales():
    m = modelo(perfil(1, mediana=1.1), perfil(2, mediana=1.1))
    (p,) = correr_compras([oferta_mercado(20)], {20: delantero(20)}, modelo=m).pujas
    d = p.detalle
    assert 0 < d["pujas_rivales_p50"] <= d["pujas_rivales_p80"]
    assert d["rival_probable"] in (1, 2)
    assert d["rivales_esperados"] > 0
    assert d["valor_defensivo"] == 0
    oferta = {**oferta_mercado(20), "posicion": "DEL"}
    assert d["p_ganar"] == pytest.approx(
        competencia.p_ganar(oferta, p.importe, CONFIG, m)
    )
    json.dumps(d)


def test_d1_sin_modelo_no_cambia_y_el_detalle_no_trae_cifras_de_rivales():
    (p,) = correr_compras([oferta_mercado(20)], {20: delantero(20)}).pujas
    assert p.detalle["pujas_rivales_p50"] is None
    assert p.detalle["rival_probable"] is None
    esperada = competencia.p_ganar(oferta_mercado(20), p.importe, CONFIG)
    assert p.detalle["p_ganar"] == pytest.approx(esperada)


def test_d1_el_modelo_cambia_la_puja_si_los_rivales_sobrepagan():
    barato = modelo(perfil(1, mediana=1.0), perfil(2, mediana=1.0))
    caro = modelo(perfil(1, mediana=1.5), perfil(2, mediana=1.5))
    (pb,) = correr_compras(
        [oferta_mercado(20)], {20: delantero(20)}, modelo=barato
    ).pujas
    (pc,) = correr_compras([oferta_mercado(20)], {20: delantero(20)}, modelo=caro).pujas
    assert pc.importe != pb.importe
    assert pc.detalle["pujas_rivales_p50"] > pb.detalle["pujas_rivales_p50"]


def test_d1_la_defensiva_suma_valor_y_es_el_tipo_si_no_hay_otro():
    p = _sin_aporte(20)
    j = features_jugador(jugador_id=20, nombre="X")
    o = oferta_mercado(20, salida=2_000_000)
    directo = modelo(perfil(1, necesidades=DEL, distancia=10))
    lejos = modelo(perfil(1, necesidades=DEL, distancia=300))
    args = (o, p, j, contexto([j]), MIS, PRECIO, 10**9, CONFIG)
    con = evaluar_oferta(*args, modelo=directo)
    sin = evaluar_oferta(*args, modelo=lejos)
    ep_h = sum(0.85**k * 0.5 for k in range(4))
    esperado = round(0.3 * 0.35 * ep_h * PRECIO.euros_por_punto)
    assert con.valor_defensivo == esperado > 0
    assert sin.valor_defensivo == 0
    assert con.valor_justo == sin.valor_justo + esperado
    assert con.tipos == ("defensiva",)
    textos = [f.descripcion for f in con.factores]
    assert "Le quitas a Rival 1 (a 10 pts de ti) un DEL que necesita" in textos
    assert not any(
        t.startswith("Le quitas") for t in (f.descripcion for f in sin.factores)
    )


def test_los_factores_de_rivales_llevan_cifras():
    m = ModeloRivales(
        {1: perfil(1), 2: perfil(2), 3: perfil(3)}, 1.12, 0.1, 30, 1.0,
        nombres={1: "A", 2: "B", 3: "C"}, actividad_media=1.0,
    )  # fmt: skip
    o = {
        "jugador_id": 20,
        "precio_salida": 1_000_000,
        "valor": 1_000_000,
        "posicion": "DEL",
    }
    p50, _ = pujas_rivales_esperadas(o, m, CONFIG)
    textos = [f.descripcion for f in _factores_rivales(o, None, p50, m, CONFIG)]
    esperado = "Los rivales suelen pagar un +"
    assert any(t.startswith(esperado) and "precio de salida" in t for t in textos)
    # 3 rivales × 0,182 = 0,55: probablemente uno.
    assert "Probablemente puje 1 rival" in textos
    dos = ModeloRivales(
        {i: perfil(i, cpw=2.0) for i in range(1, 6)}, 1.12, 0.1, 30, 1.0,
        actividad_media=1.0,
    )  # fmt: skip
    textos = [f.descripcion for f in _factores_rivales(o, None, p50, dos, CONFIG)]
    assert "Probablemente pujen 2 rivales" in textos  # 5 × 0,364 = 1,82 → 2


# --- Recomendador ------------------------------------------------------------------


def _liga_rivales():
    return DatosLiga(
        managers=(
            {"id": 99, "nombre": "Yo", "es_yo": True},
            {"id": 1, "nombre": "Ana", "es_yo": False},
            {"id": 2, "nombre": "Beto", "es_yo": False},
        ),
        puntos={99: 100, 1: 110, 2: 300},
    )


def test_el_recomendador_guarda_un_resumen_por_rival_sin_nombres():
    sit_ = con_mercado(oferta_fichable(), liga=_liga_rivales())
    r = ejecutar_motor(liga_con_fichable(), None, sit_, CONFIG_MOTOR, CORTE)
    resumen = r.inputs["rivales"]
    guardado = json.dumps(r.inputs)
    assert set(resumen["rivales"]) == {1, 2}
    assert resumen["rivales"][1]["distancia_puntos"] == 10
    assert resumen["liga"]["n_subastas"] == 0
    assert "Ana" not in guardado
    assert "Beto" not in guardado
    (puja,) = (x for x in r.recomendaciones if x.tipo == "puja")
    assert puja.detalle["pujas_rivales_p50"] > 0
    assert r.inputs["mercado"]["pujas"][0]["pujas_rivales_p80"] > 0


def test_el_recomendador_sin_rivales_conocidos_sigue_funcionando():
    r = ejecutar_motor(mini_liga(), None, situacion_motor(), CONFIG_MOTOR, CORTE)
    assert r.inputs["rivales"]["rivales"] == {}
    assert r.once is not None


# --- main rivales ------------------------------------------------------------------


def test_texto_de_las_fichas_de_los_rivales():
    plantilla = ("POR",) * 2 + ("DEF",) * 6 + ("MED",) * 6
    m = modelo_de(
        eventos=[evento(comprador=1, precio=1_200_000)] * 3,
        plantillas={1: plantilla},
        puntos={YO: 100, 1: 130, 2: 90},
    )
    texto = main.texto_rivales(m)
    assert texto.startswith("Rivales (3): 3 compras al mercado observadas")
    assert "Rival 1 (confianza" in texto
    assert "Compras en el histórico: 3" in texto
    assert "% a la salida; el resto, +" in texto
    assert "(± " in texto
    assert "compras/semana" in texto
    assert "Necesidades: POR 20 % · DEF 20 % · MED 20 % · DEL 100 %" in texto
    assert "relativo: no conocemos su saldo inicial" in texto
    assert "30 pts por delante de ti" in texto
    assert "10 pts por detrás de ti" in texto
    assert "Puntos: desconocida" in texto


def test_la_orden_rivales_imprime_las_fichas_sin_red_ni_token(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MISTER_REFRESH_TOKEN", raising=False)
    monkeypatch.setattr(main, "cargar_config", lambda: CONFIG_MOTOR)
    assert main.main(["rivales"]) == 0
    assert capsys.readouterr().out.startswith("Rivales (0): 0 compras")
    assert sqlite3.connect(tmp_path / "mister.db").execute(
        "SELECT COUNT(*) FROM recomendaciones"
    ).fetchone() == (0,)


def test_el_informe_de_pujas_muestra_p50_y_p80_de_los_rivales():
    sit_ = con_mercado(oferta_fichable(), liga=_liga_rivales())
    r = ejecutar_motor(liga_con_fichable(), None, sit_, CONFIG_MOTOR, CORTE)
    texto = main.texto_resultado(r)
    assert " · rivales: p50 " in texto
    assert " / p80 " in texto


def test_el_informe_de_pujas_sin_rivales_no_muestra_esa_cifra():
    r = ejecutar_motor(
        liga_con_fichable(), None, con_mercado(oferta_fichable()), CONFIG_MOTOR, CORTE
    )
    assert "rivales: p50" not in main.texto_resultado(r)


# --- Resumen y config --------------------------------------------------------------


def test_el_resumen_se_puede_guardar_como_json_y_no_lleva_nombres():
    m = modelo_de(eventos=[evento()], puntos={YO: 1, 1: 2})
    texto = json.dumps(rivals.resumen_modelo(m))
    assert "Rival" not in texto
    guardado = json.loads(texto)
    assert guardado["liga"]["n_subastas"] == 1
    assert set(guardado["rivales"]) == {"1", "2", "3"}


def test_los_parametros_de_suavizado_y_defecto_salen_de_config():
    eventos = [evento(comprador=2, precio=1_200_000)] * 2
    base = modelo_de(eventos=eventos)
    sin_prior = deepcopy(CONFIG)
    sin_prior["rivales"]["prior_compras"] = 0
    exacto = modelo_de(eventos=eventos, config=sin_prior)
    assert exacto.perfiles[2].mediana_ratio == pytest.approx(1.2)
    assert exacto.perfiles[2].mediana_ratio != base.perfiles[2].mediana_ratio
    otra = deepcopy(CONFIG)
    otra["mercado"]["sobrepago_rival_por_defecto"] = 0.5
    otra["mercado"]["dispersion_pujas_rivales"] = 0.3
    vacio = modelo_de(config=otra)
    assert vacio.liga_mediana == pytest.approx(1.5)
    assert vacio.liga_sigma == pytest.approx(0.3)
    ventana = deepcopy(CONFIG)
    ventana["rivales"]["dias_actividad"] = 7
    corto = modelo_de(eventos=[evento(fecha=hace(10))], config=ventana)
    assert corto.perfiles[1].compras_por_semana == 0.0
    base_actividad = modelo_de(eventos=[evento(fecha=hace(10))])
    assert base_actividad.perfiles[1].compras_por_semana > 0
    minimos = deepcopy(CONFIG)
    minimos["liga"]["minimos_recomendados"] = {"POR": 1, "DEF": 1, "MED": 1, "DEL": 1}
    plantilla = ("POR", "DEF", "MED", "DEL")
    cubierto = modelo_de(plantillas={1: plantilla}, config=minimos)
    assert cubierto.perfiles[1].necesidades == BASE


def test_q_base_por_franja_de_valor():
    config = deepcopy(CONFIG)
    config["rivales"]["franjas_valor"] = [1_000_000, 5_000_000]
    config["rivales"]["q_base"] = [0.01, 0.05, 0.1]
    m = modelo(perfil(1, necesidades=DEL))
    p = m.perfiles[1]
    assert probabilidad_puja(p, "DEL", m, config, 500_000) == pytest.approx(0.01)
    assert probabilidad_puja(p, "DEL", m, config, 3_000_000) == pytest.approx(0.05)
    assert probabilidad_puja(p, "DEL", m, config, 20_000_000) == pytest.approx(0.1)
    # Sin valor de referencia, la franja más baja.
    assert probabilidad_puja(p, "DEL", m, config) == pytest.approx(0.01)


def test_la_puja_rival_es_una_mezcla_a_la_salida_mas_una_cola():
    # Más de la mitad de las compras de esta liga van al precio de salida exacto o con
    # unos euros más: pujar la salida exacta no les gana; salida + 10.000 sí.
    m = modelo(dataclasses.replace(perfil(1, mediana=1.2, sigma=0.1), masa=0.6))
    salida = OFERTA["precio_salida"]
    q = probabilidad_puja(m.perfiles[1], None, m, CONFIG)
    assert rivals.p_ganar(OFERTA, salida, m, CONFIG) == pytest.approx(1 - q)
    gana_a_la_masa = rivals.p_ganar(OFERTA, salida + 10_000, m, CONFIG)
    # Gana a la masa (0,6) y a la poca cola que queda por debajo (mediana +20 %).
    assert 1 - q + q * 0.6 <= gana_a_la_masa < 1 - q + q * 0.65


def test_la_masa_se_estima_con_las_compras_a_la_salida():
    a_la_salida = [evento(comprador=2, precio=1_000_010)] * 6
    con_sobreprecio = [evento(comprador=2, precio=1_300_000)] * 2
    m = modelo_de(eventos=a_la_salida + con_sobreprecio)
    assert m.perfiles[2].masa > 0.6
    assert m.perfiles[2].mediana_ratio > 1.1  # la cola, solo con las de sobreprecio
    # Con la mayoría a la salida, el sobrepago típico es 0 (antes, un +10 %).
    assert rivals.sobrepago_tipico(OFERTA, m, CONFIG) == 0


def test_la_cola_esta_truncada_justo_encima_de_la_salida():
    # Nadie de la cola pujó por debajo de salida + umbral: una puja ahí no les gana.
    m = modelo(perfil(1, mediana=1.1, sigma=0.15))
    q = probabilidad_puja(m.perfiles[1], None, m, CONFIG)
    salida = OFERTA["precio_salida"]
    justo_encima = rivals.p_ganar(OFERTA, salida * 1.004, m, CONFIG)
    assert justo_encima == pytest.approx(1 - q)


def test_el_sobrepago_se_mide_contra_la_salida_de_la_oferta_vista():
    from datetime import date

    eventos = [{**evento(comprador=2, precio=1_020_000), "precio_salida": 1_020_000}]
    series = valores(1, {date(2026, 1, 1): 1_000_000})
    m = modelo_de(eventos=eventos * 6, valores_=series)
    assert m.perfiles[2].masa > 0.5  # a la salida exacta, aunque el valor fuera menor


def _config_atractivo(**cambios):
    config = deepcopy(CONFIG)
    config["rivales"] |= {"q_base": 0.1, "q_max": 0.9, **cambios}
    return config


def test_pujan_mas_por_los_que_suben():
    m = modelo(perfil(1))
    config = _config_atractivo(peso_tendencia=6.0)

    def q(delta):
        oferta = {"precio_salida": 1_000_000, "valor": 1_000_000}
        return rivals.probabilidades_puja({**oferta, "delta_pct_7d": delta}, m, config)[
            1
        ]

    assert q(0.1) / q(0.0) == pytest.approx(math.exp(0.6))
    assert q(-0.1) < q(None) == q(0.0)
    assert q(5.0) == q(0.3)  # tope: un dato raro no dispara la probabilidad


def test_quien_lleva_semanas_sin_comprar_tambien_puede_pujar():
    m = modelo(perfil(1, cpw=0.0), perfil(2, cpw=2.0), actividad_media=1.0)
    sin, con = _config_atractivo(), _config_atractivo(suavizado_actividad=1.0)
    parado, activo = m.perfiles[1], m.perfiles[2]
    assert probabilidad_puja(parado, "DEF", m, sin) == 0
    q_parado = probabilidad_puja(parado, "DEF", m, con)
    assert 0 < q_parado < probabilidad_puja(activo, "DEF", m, con)
