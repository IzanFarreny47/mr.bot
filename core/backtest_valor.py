"""Fase 7: backtesting y calibración de M3 (la inercia del valor) con el histórico.

Construye, para cada jugador y día, las mismas variables que usa el bot
(`market_trend.variables_valor`, con las definiciones de `features._valor`) y el
cambio real de valor a 1 y 7 días. La validación avanza en el tiempo: para cada mes
se ajusta con los meses anteriores (sin que su objetivo llegue al mes de prueba) y se
mide en ese mes; nunca se mezclan. `python main.py calibrar` compara los pesos de la
configuración con los recalibrados y propone los nuevos: cambiarlos es a mano, en
`config.yaml`, dejando constancia del motivo.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from logic.features import DIAS_HUECO_MAX
from logic.market_trend import VARIABLES, inercia, variables_valor

HORIZONTES = (1, 7)
# Lo que entra en la calibración: jugadores que valen algo y sin saltos absurdos
# (correcciones de Mister, altas a mitad de temporada).
VALOR_MINIMO = 200_000
CAMBIO_MAXIMO = 1.0
MESES_MINIMOS = 3  # meses con los que se empieza a validar
DIAS_AÑO = 365  # el máximo y el mínimo del año, como `features._DIAS_VALOR`


@dataclass(frozen=True, slots=True)
class Metricas:
    filas: int
    acierto_signo: float  # fracción de días que acierta si sube o baja
    error_medio: float  # error absoluto medio (fracción de valor)
    r2: float


def panel(valores: pd.DataFrame, dias_volatilidad: int) -> pd.DataFrame:
    """Una fila por jugador y día con las `VARIABLES`, el valor y los cambios reales
    `y1`, `y7`. `valores`: columnas jugador_id, fecha (día), valor.
    `dias_volatilidad`: `features.dias_volatilidad`, el mismo que usa el bot."""
    partes = []
    for jid, g in valores.sort_values("fecha").groupby("jugador_id"):
        serie = g.set_index(pd.to_datetime(g["fecha"]))["valor"].asfreq("D")
        partes.append(_variables(jid, serie, dias_volatilidad))
    if not partes:
        return pd.DataFrame(columns=["jugador_id", "fecha", "valor", *VARIABLES])
    return pd.concat(partes, ignore_index=True)


def _variables(jid: int, serie: pd.Series, dias_volatilidad: int) -> pd.DataFrame:
    """Las de `features._valor` día a día: cada delta compara con exactamente k
    días antes (si falta, nulo), la racha se corta si falta un día o no cambia."""
    v = serie.astype(float)
    df = pd.DataFrame({"jugador_id": jid, "fecha": v.index, "valor": v.values})
    deltas = {k: (v / v.shift(k) - 1).to_numpy(copy=True) for k in (1, 3, 7)}
    # Como `features._valor`: sin el día exacto, los de 1 y 3 días con el ritmo
    # diario desde el último día con dato de la semana.
    posiciones = np.arange(len(v), dtype=float)
    ultimo = pd.Series(np.where(v.notna(), posiciones, np.nan)).ffill().shift(1).values
    for k in (1, 3):
        for i in np.where(np.isnan(deltas[k]) & v.notna().values)[0]:
            j = ultimo[i]
            if np.isnan(j) or i - j > DIAS_HUECO_MAX or not v.iloc[int(j)] > 0:
                continue
            ritmo = (v.iloc[i] / v.iloc[int(j)]) ** (1 / (i - j)) - 1
            deltas[k][i] = (1 + ritmo) ** k - 1
    diaria = v / v.shift(1) - 1
    volatilidad = diaria.rolling(dias_volatilidad, min_periods=2).std().values
    maximo = v.rolling(DIAS_AÑO, min_periods=1).max().values
    minimo = v.rolling(DIAS_AÑO, min_periods=1).min().values
    rachas = _rachas(np.sign((v - v.shift(1)).values))
    filas = []
    for i in range(len(v)):
        if np.isnan(v.iloc[i]):
            filas.append(dict.fromkeys(VARIABLES, np.nan))
            continue
        filas.append(
            variables_valor(
                nulo(deltas[1][i]),
                nulo(deltas[3][i]),
                nulo(deltas[7][i]),
                rachas[i],
                nulo(volatilidad[i]),
                (maximo[i] - v.iloc[i]) / maximo[i] if maximo[i] > 0 else None,
                int(v.iloc[i]),
                int(minimo[i]),
            )
        )
    df = pd.concat([df, pd.DataFrame(filas)], axis=1)
    for h in HORIZONTES:
        df[f"y{h}"] = (v.shift(-h) / v - 1).values
    # Sin delta de 7 días no hay con qué medir la inercia.
    df["d7_conocido"] = ~np.isnan(deltas[7])
    return df


def nulo(x: float) -> float | None:
    return None if np.isnan(x) else float(x)


def _rachas(signos: np.ndarray) -> list[int]:
    rachas, racha = [], 0
    for s in signos:
        if np.isnan(s) or s == 0:
            racha = 0
        elif racha and np.sign(racha) == s:
            racha += int(s)
        else:
            racha = int(s)
        rachas.append(racha)
    return rachas


def filas_validas(p: pd.DataFrame, h: int) -> pd.DataFrame:
    y = f"y{h}"
    p = p[p["d7_conocido"].astype(bool) & p[y].notna() & (p["valor"] >= VALOR_MINIMO)]
    cambios = p[["d1", "d3", "d7", y]].abs()
    return p[(cambios < CAMBIO_MAXIMO).all(axis=1)]


def predecir(p: pd.DataFrame, pesos: dict[str, float]) -> np.ndarray:
    return np.array([inercia(x, pesos) for x in p[list(VARIABLES)].to_dict("records")])


def metricas(y: np.ndarray, f: np.ndarray) -> Metricas:
    con_cambio = y != 0
    acierto = float((np.sign(y[con_cambio]) == np.sign(f[con_cambio])).mean())
    resto = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - float(((y - f) ** 2).sum()) / resto if resto else 0.0
    return Metricas(len(y), acierto, float(np.abs(y - f).mean()), r2)


def ajustar(p: pd.DataFrame, h: int) -> dict[str, float]:
    """Pesos por mínimos cuadrados (con constante) para el horizonte `h`."""
    X = np.c_[p[list(VARIABLES)].to_numpy(float), np.ones(len(p))]
    coef, *_ = np.linalg.lstsq(X, p[f"y{h}"].to_numpy(float), rcond=None)
    pesos = dict(zip(VARIABLES, coef[:-1].tolist(), strict=True))
    return {**pesos, "constante": float(coef[-1])}


def validar(
    p: pd.DataFrame, h: int, pesos: dict[str, float] | None = None
) -> Metricas | None:
    """Métricas avanzando en el tiempo. Con `pesos`, los fijos (los de la config);
    sin ellos, reajustando cada mes con los anteriores."""
    p = filas_validas(p, h)
    meses = sorted(p["fecha"].dt.to_period("M").unique())
    ys, fs = [], []
    for mes in meses[MESES_MINIMOS:]:
        prueba = p[p["fecha"].dt.to_period("M") == mes]
        if pesos is None:
            antes = p[p["fecha"] + pd.Timedelta(days=h) < mes.start_time]
            if antes.empty:
                continue
            usados = ajustar(antes, h)
        else:
            usados = pesos
        ys.append(prueba[f"y{h}"].to_numpy(float))
        fs.append(predecir(prueba, usados))
    if not ys:
        return None
    return metricas(np.concatenate(ys), np.concatenate(fs))


def validar_desde(
    p: pd.DataFrame, h: int, pesos: dict[str, float], desde: pd.Timestamp
) -> tuple[Metricas, Metricas] | None:
    """Solo en los días posteriores a `desde` (la última calibración): los `pesos`
    de la config frente a reajustarlos cada semana con todo lo anterior a esa semana
    (sin que su objetivo la alcance). Ninguno de los dos ha visto esos días: es la
    comparación honesta para decidir si recalibrar."""
    p = filas_validas(p, h)
    nuevas = p[p["fecha"] > desde]
    if nuevas.empty:
        return None
    ys, actuales, reajustados = [], [], []
    for semana, prueba in nuevas.groupby(nuevas["fecha"].dt.to_period("W")):
        antes = p[p["fecha"] + pd.Timedelta(days=h) < semana.start_time]
        if antes.empty:
            continue
        ys.append(prueba[f"y{h}"].to_numpy(float))
        actuales.append(predecir(prueba, pesos))
        reajustados.append(predecir(prueba, ajustar(antes, h)))
    if not ys:
        return None
    y = np.concatenate(ys)
    return (
        metricas(y, np.concatenate(actuales)),
        metricas(y, np.concatenate(reajustados)),
    )


def calibrar(valores: pd.DataFrame, config: dict) -> dict:
    """Por horizonte: métricas de los pesos de la config, de los recalibrados cada
    mes y de "no cambia nada", y los pesos nuevos ajustados con todo el histórico."""
    p = panel(valores, config["features"]["dias_volatilidad"])
    cfg = config["tendencia_valor"]
    salida = {}
    for h in HORIZONTES:
        validas = filas_validas(p, h)
        salida[h] = {
            "actuales": validar(p, h, cfg[f"pesos_{h}d"]),
            "recalibrados": validar(p, h),
            "sin_cambio": validar(p, h, {v: 0.0 for v in VARIABLES}),
            "pesos_nuevos": ajustar(validas, h) if len(validas) else None,
            "desde": validas["fecha"].min() if len(validas) else None,
            "hasta": validas["fecha"].max() if len(validas) else None,
        }
    return salida
