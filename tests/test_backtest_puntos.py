from dataclasses import replace
from datetime import timedelta

import pytest

from core.backtest_puntos import ajustar, comparar, recorrer, validar
from tests.builders import CONFIG_MOTOR, CORTE, casos_de_puntos, mini_liga


def _liga():
    """La mini-liga con el calendario también de las jornadas jugadas."""
    datos = mini_liga()
    pasadas = [
        {
            "jornada_id": j["jornada_id"],
            "equipo_id": 10,
            "rival_id": 20 + j["numero"],
            "inicio": j["inicio"],
            "local": True,
        }
        for j in datos.jornadas
        if j["numero"] < 8
    ]
    return replace(datos, calendario=[*pasadas, *datos.calendario])


def test_compara_las_jornadas_acabadas_con_la_media_de_la_temporada():
    datos = _liga()
    r = comparar(lambda corte: datos, CONFIG_MOTOR, CORTE)
    c = r["sin datos externos"]
    assert r["con datos externos"] is None
    # 15 jugadores en las jornadas 3-7 (las 2 primeras no tienen media previa).
    assert c.casos == 15 * 5
    assert c.error_bot >= 0 and c.error_media >= 0
    assert 0 <= c.brier_bot <= 1
    assert sum(n for _, n, _, _ in c.calibracion) == c.casos


def test_una_jornada_a_medio_recoger_no_cuenta():
    datos = _liga()
    # De la jornada 7 solo están 3 jugadores: aún no se han releído las demás fichas.
    puntos = [p for p in datos.puntos if p["numero"] != 7 or p["jugador_id"] <= 3]
    r = comparar(lambda corte: replace(datos, puntos=puntos), CONFIG_MOTOR, CORTE)
    assert r["sin datos externos"].casos == 15 * 4


def test_ajustar_recupera_la_verdad():
    nuevos = ajustar(casos_de_puntos(jornadas=20))
    previa = nuevos["puntos_esperados"]["previa_precio"]
    # (con las mismas posiciones para todos, su parte va a la constante)
    assert previa["constante"] == pytest.approx(3, abs=0.2)
    assert previa["log_valor"] == pytest.approx(1, abs=0.1)
    juega = nuevos["disponibilidad"]["correccion"]["sin_fuente"]
    assert juega["log_valor"] == pytest.approx(1, abs=0.15)
    # Sin casos con alineación probable, los de todos.
    assert nuevos["disponibilidad"]["correccion"]["con_fuente"] == juega
    assert ajustar(casos_de_puntos(jornadas=1)) is None


def test_validar_avanza_en_el_tiempo_y_mejora_unos_parametros_malos():
    casos = casos_de_puntos(jornadas=12)
    v = validar(casos, CONFIG_MOTOR)
    assert 3 <= v.jornadas < 12  # las primeras no tienen casos para ajustar
    assert v.ecm_nuevo < v.ecm_actual and v.brier_nuevo < v.brier_actual
    assert validar(casos, CONFIG_MOTOR, casos[-1].fin.date()) is None


def test_lo_que_predice_al_validar_es_lo_que_predice_el_bot():
    """`_predecir` rehace la cuenta con otros parámetros: con los de la config tiene
    que dar lo mismo que el camino normal (availability y expected_points)."""
    from copy import deepcopy

    from core.backtest_puntos import _predecir

    config = deepcopy(CONFIG_MOTOR)
    pesos = {"logit": 0.7, "log_valor": 0.3, "delta_7d": 1.0, "ultima": 0.05}
    pesos["constante"] = 0.2
    config["disponibilidad"]["correccion"] = {
        "con_fuente": pesos,
        "sin_fuente": {**pesos, "constante": -0.2},
    }
    config["puntos_esperados"] |= {
        "previa_precio": {"constante": 3.7, "log_valor": 0.6, "DEF": -0.3},
        "peso_forma": 0.0,
        "peso_rival": 0.5,
    }
    casos = recorrer(lambda corte: _liga(), config, CORTE)
    assert casos and any(c.jugador.valor for c in casos)
    for c in casos:
        p, ep = _predecir(c, config)
        assert p == pytest.approx(c.p_juega)
        assert ep == pytest.approx(c.ep)


def test_un_partido_adelantado_no_mezcla_jornadas():
    """La 7 con un partido suelto jugado semanas antes: el corte es el de la 7 de
    verdad, y lo previsto, para su partido de la 7."""
    datos = _liga()
    normales = recorrer(lambda corte: datos, CONFIG_MOTOR, CORTE)
    jornadas = [
        {**j, "inicio": j["inicio"] - timedelta(days=30)} if j["numero"] == 7 else j
        for j in datos.jornadas
    ]
    con_suelto = recorrer(
        lambda corte: replace(datos, jornadas=jornadas), CONFIG_MOTOR, CORTE
    )
    siete = max(c.corte for c in con_suelto)
    assert abs(siete - max(c.corte for c in normales)) < timedelta(days=4)
    assert [c.jornada for c in con_suelto] == sorted(c.jornada for c in con_suelto)


def test_validar_no_entrena_con_lo_que_aun_no_habia_acabado():
    casos = casos_de_puntos(jornadas=12)
    # Todas acaban después de la última predicción: no hay con qué ajustar.
    fin = max(c.corte for c in casos) + timedelta(days=1)
    assert validar([replace(c, fin=fin) for c in casos], CONFIG_MOTOR) is None
