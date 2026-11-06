from dataclasses import replace

from core.backtest_puntos import comparar
from tests.builders import CONFIG_MOTOR, CORTE, mini_liga


def test_compara_las_jornadas_acabadas_con_la_media_de_la_temporada():
    datos = mini_liga()
    r = comparar(lambda corte: datos, CONFIG_MOTOR, CORTE)
    c = r["sin datos externos"]
    assert r["con datos externos"] is None
    # 15 jugadores en las jornadas 3-7 (las 2 primeras no tienen media previa).
    assert c.casos == 15 * 5
    assert c.error_bot >= 0 and c.error_media >= 0
    assert 0 <= c.brier_bot <= 1
    assert sum(n for _, n, _, _ in c.calibracion) == c.casos


def test_una_jornada_a_medio_recoger_no_cuenta():
    datos = mini_liga()
    # De la jornada 7 solo están 3 jugadores: aún no se han releído las demás fichas.
    puntos = [p for p in datos.puntos if p["numero"] != 7 or p["jugador_id"] <= 3]
    r = comparar(lambda corte: replace(datos, puntos=puntos), CONFIG_MOTOR, CORTE)
    assert r["sin datos externos"].casos == 15 * 4
