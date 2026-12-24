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

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from core.tiempo import dia_madrid
from logic.features import DIAS_HUECO_MAX, fechas_efectivas
from logic.market_trend import (
    VARIABLES,
    efecto_sorpresa,
    puntos_sorpresa,
    variables_valor,
)

HORIZONTES = (1, 7)
# Lo que entra en la calibración: jugadores que valen algo y sin saltos absurdos
# (correcciones de Mister, altas a mitad de temporada).
VALOR_MINIMO = 200_000
CAMBIO_MAXIMO = 1.0
MESES_MINIMOS = 3  # meses con los que se empieza a validar
DIAS_AÑO = 365  # el máximo y el mínimo del año, como `features.DIAS_HISTORIAL`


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


Pesos = dict[str, float] | list[dict[str, float]]  # únicos, o uno por franja
# Una franja con menos filas usa los pesos ajustados con todas.
MIN_FILAS_FRANJA = 400


def predecir(p: pd.DataFrame, pesos: Pesos, franjas: Sequence[int] = ()) -> np.ndarray:
    """La inercia de cada fila (`market_trend.inercia`), de una vez."""
    X = np.c_[p[list(VARIABLES)].to_numpy(float), np.ones(len(p))]
    juegos = [pesos] if isinstance(pesos, dict) else pesos
    coef = np.array(
        [[w.get(v, 0.0) for v in (*VARIABLES, "constante")] for w in juegos]
    )
    if isinstance(pesos, dict):
        return X @ coef[0]
    franja = np.searchsorted(franjas, p["valor"].to_numpy(float), side="right")
    return (X * coef[np.minimum(franja, len(coef) - 1)]).sum(axis=1)


def metricas(y: np.ndarray, f: np.ndarray) -> Metricas:
    con_cambio = y != 0
    acierto = float((np.sign(y[con_cambio]) == np.sign(f[con_cambio])).mean())
    resto = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - float(((y - f) ** 2).sum()) / resto if resto else 0.0
    return Metricas(len(y), acierto, float(np.abs(y - f).mean()), r2)


def ajustar(p: pd.DataFrame, h: int, franjas: Sequence[int] = ()) -> Pesos:
    """Pesos por mínimos cuadrados (con constante) para el horizonte `h`; con
    `franjas`, unos por cada franja de precio."""
    if franjas:
        franja = np.searchsorted(franjas, p["valor"].to_numpy(float), side="right")
        grupos = [p[franja == i] for i in range(len(franjas) + 1)]
        return [ajustar(g if len(g) >= MIN_FILAS_FRANJA else p, h) for g in grupos]
    X = np.c_[p[list(VARIABLES)].to_numpy(float), np.ones(len(p))]
    coef, *_ = np.linalg.lstsq(X, p[f"y{h}"].to_numpy(float), rcond=None)
    pesos = dict(zip(VARIABLES, coef[:-1].tolist(), strict=True))
    return {**pesos, "constante": float(coef[-1])}


def validar(
    p: pd.DataFrame, h: int, pesos: Pesos | None = None, franjas: Sequence[int] = ()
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
            usados = ajustar(antes, h, franjas)
        else:
            usados = pesos
        ys.append(prueba[f"y{h}"].to_numpy(float))
        fs.append(predecir(prueba, usados, franjas))
    if not ys:
        return None
    return metricas(np.concatenate(ys), np.concatenate(fs))


def validar_desde(
    p: pd.DataFrame,
    h: int,
    pesos: Pesos,
    desde: pd.Timestamp,
    franjas: Sequence[int] = (),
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
        actuales.append(predecir(prueba, pesos, franjas))
        reajustados.append(predecir(prueba, ajustar(antes, h, franjas), franjas))
    if not ys:
        return None
    y = np.concatenate(ys)
    return (
        metricas(y, np.concatenate(actuales)),
        metricas(y, np.concatenate(reajustados)),
    )


def calibrar(p: pd.DataFrame, config: dict) -> dict:
    """Por horizonte: métricas de los pesos de la config, de los recalibrados cada
    mes y de "no cambia nada", y los pesos nuevos ajustados con todo el histórico.
    `p`: el de `panel`."""
    cfg = config["tendencia_valor"]
    franjas = cfg.get("franjas_valor") or ()
    salida = {}
    for h in HORIZONTES:
        validas = filas_validas(p, h)
        salida[h] = {
            "actuales": validar(p, h, cfg[f"pesos_{h}d"], franjas),
            "recalibrados": validar(p, h, franjas=franjas),
            "sin_cambio": validar(p, h, {v: 0.0 for v in VARIABLES}),
            "pesos_nuevos": ajustar(validas, h, franjas) if len(validas) else None,
            "desde": validas["fecha"].min() if len(validas) else None,
            "hasta": validas["fecha"].max() if len(validas) else None,
        }
    return salida


# --- Sorpresa de la jornada ------------------------------------------------------

DIAS_SORPRESA = 6  # días tras acabar la jornada (0 = el mismo día) que se miden
MIN_FILAS_SORPRESA = 300
JORNADAS_PREVIAS_SORPRESA = 3  # las primeras, sin media con la que comparar


@dataclass(frozen=True, slots=True)
class CalibracionSorpresa:
    """A un horizonte y `dias` días tras la jornada. Errores en euros."""

    horizonte: int
    dias: int
    filas: int
    eur_punto: float  # con todas las jornadas
    minimo: float  # el menor y el mayor al ir añadiendo jornadas (estabilidad)
    maximo: float
    error_sin: float  # solo la inercia
    error_con: float  # más la sorpresa ajustada con las jornadas anteriores
    error_config: float  # más la sorpresa de la config


def _filas_sorpresa(
    puntos: list[dict], jornadas: list[dict], cfg: dict
) -> pd.DataFrame:
    """La sorpresa de cada jugador en cada jornada, con las cuentas del bot. Sin las
    jornadas con un partido suelto: su fin no dice cuándo se vieron los puntos."""
    efectivas = fechas_efectivas(jornadas)
    fines = {
        j["jornada_id"]: dia_madrid(j["fin"])
        for j in jornadas
        if j["fin"] is not None and efectivas[j["jornada_id"]][1] == j["fin"]
    }
    filas, suma, n = [], defaultdict(float), defaultdict(int)
    for p in sorted(puntos, key=lambda p: p["jornada_id"]):
        jid = p["jugador_id"]
        suyos = (p["puntos"] or 0) if p["jugo"] else 0
        if p["jornada_id"] in fines and n[jid] >= JORNADAS_PREVIAS_SORPRESA:
            sorpresa = puntos_sorpresa(suyos, suma[jid], n[jid], cfg)
            fin = pd.Timestamp(fines[p["jornada_id"]])
            filas.append((jid, p["jornada_id"], fin, sorpresa))
        suma[jid] += suyos
        n[jid] += 1
    return pd.DataFrame(filas, columns=["jugador_id", "jornada_id", "fin", "sorpresa"])


def _eur_punto(resto: pd.Series, sorpresa: pd.Series) -> float:
    """Pendiente (con constante) de lo que la inercia no explica, sin los extremos."""
    bajo, alto = resto.quantile([0.01, 0.99])
    X = np.c_[sorpresa.to_numpy(float), np.ones(len(sorpresa))]
    coef, *_ = np.linalg.lstsq(X, resto.clip(bajo, alto).to_numpy(float), rcond=None)
    return float(coef[0])


def calibrar_sorpresa(
    p: pd.DataFrame, puntos: list[dict], jornadas: list[dict], config: dict
) -> list[CalibracionSorpresa]:
    """Euros por punto de sorpresa que explican lo que la inercia deja sin explicar.
    Se valida jornada a jornada: cada una, con lo ajustado en las anteriores."""
    cfg = config["tendencia_valor"]
    sorpresas = _filas_sorpresa(puntos, jornadas, cfg["sorpresa"])
    if sorpresas.empty or p.empty:
        return []
    salida = []
    for h in HORIZONTES:
        validas = filas_validas(p, h)
        validas = validas[validas["fecha"] >= sorpresas["fin"].min()]
        for dias in range(DIAS_SORPRESA):
            m = validas.assign(fin=validas["fecha"] - pd.Timedelta(days=dias)).merge(
                sorpresas, on=["jugador_id", "fin"]
            )
            m = m[m["valor"] <= cfg["sorpresa"]["valor_max"]].reset_index(drop=True)
            if len(m) >= MIN_FILAS_SORPRESA:
                salida.append(_calibrar_dia(m, h, dias, cfg))
    return [c for c in salida if c is not None]


def _calibrar_dia(m: pd.DataFrame, h: int, dias: int, cfg: dict):
    franjas = cfg.get("franjas_valor") or ()
    resto = (m[f"y{h}"] - predecir(m, cfg[f"pesos_{h}d"], franjas)) * m["valor"]
    ajustes, sin, con, actual = [], [], [], []
    for jornada in sorted(m["jornada_id"].unique()):
        prueba = m["jornada_id"] == jornada
        # Lo de antes, con su objetivo ya sabido cuando empieza la prueba.
        antes = m["fecha"] + pd.Timedelta(days=h) < m.loc[prueba, "fecha"].min()
        if antes.sum() < MIN_FILAS_SORPRESA:
            continue
        ajuste = _eur_punto(resto[antes], m.loc[antes, "sorpresa"])
        ajustes.append(ajuste)
        clave = f"eur_punto_{h}d"
        probada = {**cfg["sorpresa"], clave: [ajuste] * (dias + 1)}
        for destino, usada in ((con, probada), (actual, cfg["sorpresa"])):
            efecto = [
                efecto_sorpresa(s, dias, h, v, usada)
                for s, v in zip(
                    m.loc[prueba, "sorpresa"], m.loc[prueba, "valor"], strict=True
                )
            ]
            destino.append(np.abs(resto[prueba].to_numpy() - np.array(efecto)))
        sin.append(np.abs(resto[prueba].to_numpy()))
    if not sin:
        return None
    return CalibracionSorpresa(
        h,
        dias,
        sum(map(len, sin)),
        _eur_punto(resto, m["sorpresa"]),
        min(ajustes),
        max(ajustes),
        *(float(np.concatenate(x).mean()) for x in (sin, con, actual)),
    )
