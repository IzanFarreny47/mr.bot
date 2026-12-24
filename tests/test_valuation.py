from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from logic.valuation import (
    PerfilJugador,
    ep_horizonte,
    ep_marginal,
    ep_mejor_once,
    perdida_ep,
    perfil_jugador,
    precio_punto,
    valor_para_mi,
)
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import disponibilidad, features_jugador, mi_plantilla, perfil

GAMMA_4 = sum(0.85**k for k in range(4))  # Σ γ^k del horizonte de 4 jornadas


def precio(jornada, distancia=None, config=CONFIG):
    return precio_punto(config, jornada, distancia)


# --- Precio del punto ------------------------------------------------------------


def test_precio_normal_es_250000():
    p = precio(5)
    assert p.euros_por_punto == 250_000
    assert p.valor_dinero == 1.0
    assert p.jornadas_restantes_mitad == 10
    assert p.factores == ()


@pytest.mark.parametrize(
    ("jornada", "restantes", "valor_dinero"),
    [(13, 2, 0.7), (14, 1, 0.4), (15, 0, 0.1)],
)
def test_el_dinero_pierde_valor_antes_del_reinicio(jornada, restantes, valor_dinero):
    p = precio(jornada)
    assert p.jornadas_restantes_mitad == restantes
    assert p.valor_dinero == pytest.approx(valor_dinero)
    # Lo que paga la liga (100k) es dinero; solo el valor competitivo (150k) se
    # divide (auditoría 2026-11-19, D-4).
    assert p.euros_por_punto == round(100_000 + 150_000 / valor_dinero)


def test_la_jornada_12_aun_es_normal_y_la_16_vuelve_a_serlo():
    assert precio(12).valor_dinero == 1.0
    tras = precio(16)
    assert tras.valor_dinero == 1.0
    assert tras.euros_por_punto == 250_000
    assert tras.jornadas_restantes_mitad == 22


@pytest.mark.parametrize(
    ("jornada", "restantes", "valor_dinero"),
    [(35, 3, 1.0), (36, 2, 0.7), (37, 1, 0.4), (38, 0, 0.1)],
)
def test_el_dinero_pierde_valor_al_final_de_la_temporada(
    jornada, restantes, valor_dinero
):
    p = precio(jornada)
    assert p.jornadas_restantes_mitad == restantes
    assert p.valor_dinero == pytest.approx(valor_dinero)


def test_explica_la_rampa_en_castellano():
    p = precio(14)
    assert p.factores[0].descripcion == (
        "Quedan 2 jornadas para el reinicio: el dinero sobrante vale un 40 %"
    )
    assert p.factores[0].aporte == 475_000 - 250_000
    assert (
        "Última jornada antes de el reinicio" not in precio(15).factores[0].descripcion
    )
    assert precio(15).factores[0].descripcion.startswith("Última jornada")
    assert "el final de la temporada" in precio(37).factores[0].descripcion


def test_el_punto_vale_mas_cuanto_mas_apretada_va_la_cabeza():
    assert precio(5, distancia=0).euros_por_punto == 375_000
    assert precio(5, distancia=15).euros_por_punto == round(250_000 * 1.25)
    # Sin escalón: a 30 puntos ya vale lo normal.
    assert precio(5, distancia=30).euros_por_punto == 250_000
    assert precio(5, distancia=200).euros_por_punto == 250_000
    assert precio(5, distancia=None).euros_por_punto == 250_000
    p = precio(5, distancia=15)
    assert p.factores[0].descripcion == "Vas a 15 pts del líder: cada punto vale más"
    assert p.factores[0].aporte == 62_500


def test_de_lider_cuenta_la_ventaja_sobre_el_segundo():
    assert precio(5, distancia=-15).euros_por_punto == round(250_000 * 1.25)
    texto = precio(5, distancia=-15).factores[0].descripcion
    assert texto == "Vas líder con solo 15 pts de ventaja: cada punto vale más"
    lejos = precio(5, distancia=-120)
    assert lejos.euros_por_punto == 250_000 and lejos.factores == ()
    empate = precio(5, distancia=0).factores[0].descripcion
    assert empate.startswith("Vas empatado en cabeza")


def test_sin_distancia_configurada_solo_cuenta_el_empate():
    otra = deepcopy(CONFIG)
    otra["precio_punto"]["distancia_cerca_lider"] = 0
    assert precio(5, 0, otra).euros_por_punto == 375_000
    assert precio(5, 1, otra).euros_por_punto == 250_000


def test_cerca_del_lider_y_rampa_se_combinan():
    p = precio(14, distancia=12)
    assert p.euros_por_punto == round((100_000 + 150_000 / 0.4) * 1.3)
    assert len(p.factores) == 2


def test_sin_reinicio_la_unica_rampa_es_la_del_final():
    sin_reinicio = deepcopy(CONFIG)
    sin_reinicio["liga"]["fin_ciclo"] = None
    assert precio(14, config=sin_reinicio).valor_dinero == 1.0
    assert precio(36, config=sin_reinicio).valor_dinero == pytest.approx(0.7)


def test_los_parametros_del_precio_salen_de_config():
    base = precio(14, distancia=10)
    cambios = {
        "valor_competitivo": 50_000,
        "rampa_jornadas": 2,
        "valor_dinero_final": 0.5,
        "multiplicador_si_cerca_lider": 2.0,
        "distancia_cerca_lider": 5,
    }
    for clave, valor in cambios.items():
        otra = deepcopy(CONFIG)
        otra["precio_punto"][clave] = valor
        assert precio(14, 10, otra) != base, clave
    otra = deepcopy(CONFIG)
    otra["liga"]["dinero_por_punto"] = 200_000
    assert precio(5, config=otra).euros_por_punto == 350_000
    otra["liga"]["jornadas_temporada"] = 30
    assert precio(30, config=otra).valor_dinero == pytest.approx(0.1)


# --- Valor para mí ---------------------------------------------------------------


def test_un_jugador_peor_que_mi_once_vale_solo_su_valor_financiero():
    nuevo = perfil(40, "DEL", 1.0, valor=3_000_000, delta_7d=200_000)
    v = valor_para_mi(nuevo, mi_plantilla(), precio(5), CONFIG)
    assert v.ep_marginal_h == pytest.approx(0)
    assert v.valor_puntos == 0
    assert v.valor_financiero == 3_200_000
    assert v.valor_justo == 3_200_000


def test_un_jugador_que_seria_mi_capitan_gana_valor():
    # Delantero EP 8 (6M, x2): mi mejor once pasa de 52 (con mi 6 de capitán) a 58.
    nuevo = perfil(40, "DEL", 8.0)
    v = valor_para_mi(nuevo, mi_plantilla(), precio(5), CONFIG)
    assert v.ep_marginal_h == pytest.approx(6 * GAMMA_4)
    assert v.valor_puntos == round(v.ep_marginal_h * 250_000)
    assert v.valor_justo == v.valor_financiero + v.valor_puntos
    assert v.valor_justo > v.valor_financiero


def test_un_jugador_mio_se_compara_con_mi_plantilla_sin_el():
    plantilla = mi_plantilla()
    mio = plantilla[14]  # el delantero de EP 6
    v = valor_para_mi(mio, plantilla, precio(5), CONFIG)
    # Con él: 46 + 6 de capitán; sin él: 44 + 4 de capitán.
    assert v.ep_marginal_h == pytest.approx(4 * GAMMA_4)


def test_el_capitan_barato_vale_mas_que_la_estrella_para_mi():
    barato = perfil(40, "DEL", 6.0, valor=4_000_000)
    estrella = perfil(41, "DEL", 6.0, valor=15_000_000)
    v_barato = valor_para_mi(barato, mi_plantilla(), precio(5), CONFIG)
    v_estrella = valor_para_mi(estrella, mi_plantilla(), precio(5), CONFIG)
    assert v_barato.ep_marginal_h > v_estrella.ep_marginal_h


def test_sin_partidos_en_el_horizonte_no_aporta_puntos():
    sin_partidos = PerfilJugador(40, "DEL", 6_000_000, 0, 1.0, 8.0, (), 6_000_000)
    assert ep_marginal(sin_partidos, mi_plantilla(), CONFIG) == 0


def test_el_fin_de_ciclo_no_descuenta_el_valor_del_jugador():
    # Jugador y dinero se convierten 1:1 y se pierden igual en un reinicio: el valor
    # va en euros de hoy (antes ×valor_dinero: toda compra parecía perder dinero).
    nuevo = perfil(40, "DEL", 1.0, valor=3_000_000, delta_7d=-1_000_000)
    v = valor_para_mi(nuevo, mi_plantilla(), precio(14), CONFIG)
    assert v.valor_financiero == 2_000_000
    assert not any("reventa" in f.descripcion for f in v.factores)


def test_comprar_a_su_valor_y_revenderlo_no_pierde_dinero_al_final_del_ciclo():
    nuevo = perfil(40, "DEL", 0.0, valor=10_000_000, delta_7d=0)
    for jornada in (5, 13, 14, 15):
        v = valor_para_mi(nuevo, mi_plantilla(), precio(jornada), CONFIG)
        assert v.valor_justo - 10_000_000 == 0


def test_los_puntos_valen_mas_cuando_el_dinero_vale_menos():
    nuevo = perfil(40, "DEL", 8.0)
    normal = valor_para_mi(nuevo, mi_plantilla(), precio(5), CONFIG)
    final = valor_para_mi(nuevo, mi_plantilla(), precio(15), CONFIG)
    assert final.valor_puntos == round(final.ep_marginal_h * 1_600_000)
    assert final.valor_puntos > normal.valor_puntos
    assert final.valor_financiero == normal.valor_financiero


def test_los_parametros_de_la_valoracion_salen_de_config():
    nuevo = perfil(40, "DEL", 8.0)
    base = valor_para_mi(nuevo, mi_plantilla(), precio(5), CONFIG)
    otra = deepcopy(CONFIG)
    otra["descuento_jornadas"] = 0.5
    assert valor_para_mi(nuevo, mi_plantilla(), precio(5), otra) != base
    otra = deepcopy(CONFIG)
    otra["horizonte_jornadas"] = 1
    assert valor_para_mi(nuevo, mi_plantilla(), precio(5), otra) != base
    otra = deepcopy(CONFIG)
    otra["liga"]["capitan"] = [{"valor_max": None, "mult": 1.0}]
    assert valor_para_mi(nuevo, mi_plantilla(), precio(5), otra) != base


# --- EP del once ------------------------------------------------------------------


def test_ep_mejor_once_suma_el_once_y_el_capitan():
    # 10 de campo de EP 4 + el delantero de EP 6 (capitán x2, vale 6M) + el portero 4.
    assert ep_mejor_once(mi_plantilla(), 0, CONFIG) == pytest.approx(46 + 6)


def test_sin_once_posible_cuenta_los_huecos_como_cero_y_no_todo_el_once():
    # Con 5 jugadores no hay once válido: antes daba 0 y el valor marginal de un
    # jugador "imprescindible" era el once entero (auditoría 2026-11-19, U5).
    pocos = mi_plantilla()[:5]
    assert 0 < ep_mejor_once(pocos, 0, CONFIG) <= sum(p.eps[0] for p in pocos)
    plantilla = mi_plantilla()
    portero = next(p for p in plantilla if p.posicion == "POR")
    sin_portero = [p for p in plantilla if p.posicion != "POR"]
    # Si el único portero falta, su valor marginal es lo suyo, no el once entero.
    once = ep_mejor_once(plantilla, 0, CONFIG)
    assert once - ep_mejor_once(sin_portero, 0, CONFIG) < once / 2
    assert portero.eps[0] < once / 2


def test_ep_horizonte_descuenta_cada_jornada_y_acepta_negativos():
    j = perfil(40, "DEL", 5.0)
    assert ep_horizonte(j, CONFIG) == pytest.approx(5.0 * GAMMA_4)
    assert ep_horizonte(j, CONFIG, ks=[0, 2]) == pytest.approx(5.0 * (1 + 0.85**2))
    assert ep_horizonte(j, CONFIG, ks=[0, 9]) == pytest.approx(5.0)  # sin partido: 0
    assert ep_horizonte(perfil(41, "DEL", -2.0), CONFIG) < 0


def test_perdida_ep_es_lo_que_se_pierde_sin_ellos_y_ep_marginal_su_envoltorio():
    plantilla = mi_plantilla()
    mejor = plantilla[14]  # el delantero de EP 6
    # Con él: 46 + 6 de capitán; sin él: 44 + 4 de capitán.
    esperada = 4 * GAMMA_4
    assert perdida_ep(plantilla, [mejor.jugador_id], CONFIG) == pytest.approx(esperada)
    assert perdida_ep(plantilla, [mejor.jugador_id], CONFIG, ks=[0]) == pytest.approx(4)
    assert perdida_ep(plantilla, [], CONFIG) == 0
    assert ep_marginal(mejor, plantilla, CONFIG) == pytest.approx(esperada)


def test_la_confianza_del_perfil_es_la_menor_de_m1_y_m2():
    disp = replace(disponibilidad(1), confianza=0.8)
    pts = SimpleNamespace(
        p20=3.0,
        ep_jornadas=(SimpleNamespace(ep=4.0, jugado=False, p_juega=0.9),),
        confianza=0.5,
    )
    valor = SimpleNamespace(valor=5_000_000, delta_7d=0)
    args = (features_jugador(), disp, pts, valor, 5_000_000)
    assert perfil_jugador(*args).confianza == 0.5
    pts.confianza = 0.9
    assert perfil_jugador(*args).confianza == 0.8


def test_el_once_con_huecos_tambien_tiene_capitan():
    from logic.valuation import _ep_once_con_huecos

    # 2 porteros y 3 defensas de 4 pts (6M: capitán x2): caben 1 portero y 3
    # defensas (16 pts) y el extra del capitán (+4).
    pocos = mi_plantilla()[:5]
    assert _ep_once_con_huecos(pocos, 0, CONFIG) == 16 + 4
