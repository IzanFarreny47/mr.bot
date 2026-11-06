from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from core.backtest_valor import ajustar, calibrar, panel, validar
from logic.features import _valor
from logic.market_trend import VARIABLES, variables_valor

INICIO = date(2026, 1, 1)


def _serie(valores, falta=()):
    """(día, valor) desde INICIO, sin los días de `falta` (índices)."""
    return [
        (INICIO + timedelta(days=i), v) for i, v in enumerate(valores) if i not in falta
    ]


def test_las_variables_son_las_del_bot_dia_a_dia():
    # Sube, baja, se queda igual y falta un día: todos los casos de rachas y deltas.
    valores = [1_000_000 + 37_000 * ((i * 7) % 5 - 2) * (i % 3) for i in range(30)]
    serie = _serie(valores, falta={12, 20})
    p = panel(pd.DataFrame(serie, columns=["fecha", "valor"]).assign(jugador_id=1), 14)
    p = p.dropna(subset=["valor"]).set_index("fecha")
    for k in range(1, len(serie)):
        hasta = serie[: k + 1]
        v = _valor(hasta, 14)
        esperado = variables_valor(
            v.get("delta_pct_1d"),
            v.get("delta_pct_3d"),
            v.get("delta_pct_7d"),
            v["racha"],
            v["volatilidad"],
            v.get("dist_max"),
            v["valor"],
            v["valor_min_365"],
        )
        fila = p.loc[pd.Timestamp(hasta[-1][0])]
        assert {c: fila[c] for c in VARIABLES} == pytest.approx(esperado), hasta[-1][0]


def _sintetico(meses=6, jugadores=40):
    """Valores que siguen una inercia conocida: y7 ≈ 0,8 × d7."""
    rng = np.random.default_rng(1)
    filas = []
    for jid in range(jugadores):
        v, tendencia = 1_000_000.0, 0.0
        for d in range(30 * meses):
            tendencia = 0.9 * tendencia + rng.normal(0, 0.004)
            v *= 1 + tendencia
            filas.append((jid, INICIO + timedelta(days=d), round(v)))
    return pd.DataFrame(filas, columns=["jugador_id", "fecha", "valor"])


def test_recalibrar_mejora_a_no_cambiar_nada_y_las_metricas_tienen_sentido():
    p = panel(_sintetico(), 14)
    ceros = {v: 0.0 for v in VARIABLES}
    recalibrado = validar(p, 7)
    nada = validar(p, 7, ceros)
    assert recalibrado.r2 > 0.3
    assert recalibrado.error_medio < nada.error_medio
    assert 0.5 < recalibrado.acierto_signo <= 1


def test_ajustar_devuelve_un_peso_por_variable_y_la_constante():
    pesos = ajustar(panel(_sintetico(meses=2), 14).dropna(subset=["y7", *VARIABLES]), 7)
    assert set(pesos) == {*VARIABLES, "constante"}


def test_calibrar_compara_con_la_config():
    config = {
        "features": {"dias_volatilidad": 14},
        "tendencia_valor": {
            "pesos_1d": {v: 0.0 for v in VARIABLES},
            "pesos_7d": {v: 0.0 for v in VARIABLES},
        },
    }
    r = calibrar(_sintetico(meses=5), config)
    assert set(r) == {1, 7}
    assert r[7]["actuales"] == r[7]["sin_cambio"]
    assert r[7]["recalibrados"].r2 > r[7]["actuales"].r2
