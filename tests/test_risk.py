import pytest

from logic.availability import PrediccionDisponibilidad
from logic.market_trend import PrediccionValor
from logic.risk import motivos, predecir, predecir_todos
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import features_jugador


def disp(p_disponible=1.0, p_titular=0.8) -> PrediccionDisponibilidad:
    return PrediccionDisponibilidad(
        1, p_disponible, p_titular, p_titular, 80.0, 1.0, ()
    )


def valor(techo=False) -> PrediccionValor:
    return PrediccionValor(1, 5_000_000, 0, 0, 0, 0, "estancado", techo, False, 1.0, ())


def riesgo(j=None, d=None, v=None, clausula=None, config=CONFIG):
    return predecir(
        j or features_jugador(), d or disp(), v or valor(), clausula, config
    )


# --- Componentes ---------------------------------------------------------------------


def test_lesion_es_1_si_no_puede_jugar():
    assert riesgo(d=disp(0.0)).componentes["lesion"] == 1.0


def test_lesion_combina_la_duda_con_el_historial_de_lesiones():
    sano = features_jugador(jornadas_lesionado=0)
    assert riesgo(sano, disp(1.0)).componentes["lesion"] == 0.0
    # 1 jornada lesionado de 10 y P(disponible) 0,5: 1 − 0,5 × 0,9
    duda = features_jugador(jornadas_lesionado=1)
    assert riesgo(duda, disp(0.5)).componentes["lesion"] == pytest.approx(0.55)
    # Sin duda, solo cuenta el historial.
    assert riesgo(duda, disp(1.0)).componentes["lesion"] == pytest.approx(0.1)


def test_rol_es_maximo_con_la_mitad_de_titularidades():
    def rol(pct):
        return riesgo(features_jugador(pct_titular_ult=pct)).componentes["rol"]

    assert rol(0.5) == pytest.approx(1.0)
    assert rol(1.0) == pytest.approx(0.0)
    assert rol(0.0) == pytest.approx(0.0)
    assert rol(0.8) == pytest.approx(0.4)


def test_rol_sin_historico_usa_uno_menos_p_titular():
    j = features_jugador(pct_titular_ult=None)
    assert riesgo(j, disp(p_titular=0.3)).componentes["rol"] == pytest.approx(0.7)


def test_valor_es_la_volatilidad_frente_a_la_de_referencia():
    def comp(volatilidad, techo=False):
        j = features_jugador(volatilidad=volatilidad)
        return riesgo(j, v=valor(techo)).componentes["valor"]

    assert comp(0.015) == pytest.approx(0.5)  # referencia 0,03
    assert comp(0.1) == 1.0  # tope
    assert comp(None) == 0.0  # sin historial
    assert comp(0.015, techo=True) == pytest.approx(0.8)  # + extra_techo 0,3
    assert comp(0.03, techo=True) == 1.0  # tope


def test_clausula_solo_cuenta_para_mis_jugadores():
    assert riesgo(clausula=0.4).componentes["clausula"] == pytest.approx(0.4)
    assert riesgo(clausula=None).componentes["clausula"] == 0.0


def test_salida_vale_0_por_falta_de_datos():
    assert riesgo(clausula=0.5).componentes["salida"] == 0.0


# --- Total ---------------------------------------------------------------------------


def casi_cero():
    return features_jugador(pct_titular_ult=1.0, volatilidad=0.0, jornadas_lesionado=0)


def test_total_es_la_suma_ponderada_renormalizada_sin_salida():
    # lesión 0, rol 1, valor 0 y cláusula 0,5: (0,3·1 + 0,1·0,5) / (0,3+0,3+0,2+0,1)
    j = features_jugador(pct_titular_ult=0.5, volatilidad=0.0, jornadas_lesionado=0)
    r = riesgo(j, clausula=0.5)
    assert r.total == pytest.approx(0.35 / 0.9)
    assert r.componentes["rol"] == pytest.approx(1.0)


def test_sin_riesgo_de_clausula_se_renormaliza_sin_su_peso():
    j = features_jugador(pct_titular_ult=0.5, volatilidad=0.0, jornadas_lesionado=0)
    assert riesgo(j, clausula=None).total == pytest.approx(0.3 / 0.8)


def test_total_cambia_con_los_pesos_de_config():
    j = features_jugador(pct_titular_ult=0.5, volatilidad=0.0, jornadas_lesionado=0)
    otra = {**CONFIG, "riesgo": {**CONFIG["riesgo"], "pesos": {
        "lesion": 0.0, "rol": 1.0, "valor": 0.0, "clausula": 0.0, "salida": 0.0,
    }}}  # fmt: skip
    assert riesgo(j, config=otra).total == pytest.approx(1.0)


def test_un_jugador_seguro_tiene_riesgo_casi_nulo():
    assert riesgo(casi_cero()).total == pytest.approx(0.0)


def test_lesionado_sube_el_total_y_lo_explica():
    r = riesgo(casi_cero(), d=disp(0.0))
    assert r.total == pytest.approx(0.3 / 0.8)
    assert r.factores[0].descripcion == "Riesgo de lesión: 100 %"
    assert 0 <= r.total <= 1


def test_motivos_ordena_los_componentes_por_peso():
    j = features_jugador(pct_titular_ult=0.5, volatilidad=0.03, jornadas_lesionado=0)
    r = riesgo(j, d=disp(0.0))  # lesión 1 (peso 0,3), rol 1 (0,3), valor 1 (0,2)
    assert motivos(r, CONFIG, 2) == ["lesión", "rol"]
    assert motivos(r, CONFIG, 3) == ["lesión", "rol", "valor"]


def test_predecir_todos_salta_a_quien_no_tiene_datos():
    jugadores = {1: features_jugador(jugador_id=1), 2: features_jugador(jugador_id=2)}
    resultado = predecir_todos(
        {1: 0.2},
        jugadores,
        {1: disp(), 2: disp()},
        {1: valor(), 3: valor()},
        [1, 2, 3],
        CONFIG,
    )
    assert list(resultado) == [1]
    assert resultado[1].componentes["clausula"] == pytest.approx(0.2)
