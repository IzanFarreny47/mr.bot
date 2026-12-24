from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from core.backtest_valor import (
    ajustar,
    calibrar,
    calibrar_sorpresa,
    panel,
    predecir,
    validar,
)
from logic.features import _valor
from logic.market_trend import VARIABLES, inercia, pesos_de, variables_valor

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
    r = calibrar(panel(_sintetico(meses=5), 14), config)
    assert set(r) == {1, 7}
    assert r[7]["actuales"] == r[7]["sin_cambio"]
    assert r[7]["recalibrados"].r2 > r[7]["actuales"].r2


def test_calibrar_sorpresa_recupera_los_euros_por_punto():
    """Valores planos que suben 30.000 € por punto de sorpresa al día siguiente."""
    rng = np.random.default_rng(1)
    cfg = {
        "eur_punto_1d": [0],
        "eur_punto_7d": [0],
        "max_fraccion_valor": 0.05,
        "valor_max": 20_000_000,
        "jornadas_previas": 0,
        "media_previa": 0,
    }
    ceros = {v: 0.0 for v in VARIABLES}
    config = {
        "tendencia_valor": {"pesos_1d": ceros, "pesos_7d": ceros, "sorpresa": cfg}
    }
    inicio = pd.Timestamp("2026-08-14 19:00", tz="UTC")
    jornadas = [
        {
            "jornada_id": k,
            "numero": k,
            "inicio": (inicio + pd.Timedelta(days=14 * k)).to_pydatetime(),
            "fin": (inicio + pd.Timedelta(days=14 * k + 2)).to_pydatetime(),
        }
        for k in range(1, 9)
    ]
    puntos, valores = [], []
    for jid in range(200):
        pts = rng.integers(0, 13, len(jornadas))
        valor, dia = 5_000_000, date(2026, 8, 14)
        subidas = {}
        for k, j in enumerate(jornadas):
            puntos.append(
                {"jugador_id": jid, "jornada_id": j["jornada_id"], "puntos": pts[k],
                 "jugo": True}
            )  # fmt: skip
            if k:
                sorpresa = pts[k] - pts[:k].mean()
                subidas[j["fin"].date() + timedelta(days=1)] = 30_000 * sorpresa
        for _ in range(130):
            valor += subidas.get(dia, 0)
            valores.append((jid, dia, valor))
            dia += timedelta(days=1)
    p = panel(pd.DataFrame(valores, columns=["jugador_id", "fecha", "valor"]), 14)
    filas = {
        (c.horizonte, c.dias): c for c in calibrar_sorpresa(p, puntos, jornadas, config)
    }
    dia_0 = filas[(1, 0)]
    assert dia_0.eur_punto == pytest.approx(30_000, rel=0.03)
    assert dia_0.error_con < 0.2 * dia_0.error_sin
    assert dia_0.error_config == pytest.approx(dia_0.error_sin)  # la config, a 0
    assert abs(filas[(1, 2)].eur_punto) < 1_000  # al segundo día ya ha subido


def test_por_franjas_cada_precio_tiene_sus_pesos():
    """Dos franjas con inercias distintas: ajustar por franjas recupera las dos, y la
    predicción de una vez es la misma que la del bot, fila a fila."""
    rng = np.random.default_rng(3)
    n = 3000
    x = pd.DataFrame(rng.normal(0, 0.05, (n, len(VARIABLES))), columns=list(VARIABLES))
    x["valor"] = np.where(np.arange(n) % 2, 500_000.0, 5_000_000.0)
    x["y7"] = np.where(x["valor"] < 1e6, 2.0, 0.5) * x["d7"] + 0.01
    pesos = ajustar(x, 7, [1_000_000])
    assert [round(w["d7"], 3) for w in pesos] == [2.0, 0.5]
    f = predecir(x, pesos, [1_000_000])
    assert np.allclose(f, x["y7"])
    fila = x.iloc[0]
    assert f[0] == pytest.approx(
        inercia(fila, pesos_de(pesos, fila["valor"], [1_000_000]))
    )
    # Una franja con pocas filas usa los pesos de todas.
    assert ajustar(x, 7, [1_000_000, 90_000_000])[2] == ajustar(x, 7)
