"""Fase 7: backtesting de M1 (¿juega?) y M2 (puntos esperados) por jornadas.

Para cada jornada ya acabada se calculan las variables con corte `HORAS_ANTES` antes
de su primer partido (`calcular_features` ignora lo posterior) y se compara lo que
habría predicho el bot con lo que pasó, frente a una referencia sencilla: la media
de puntos por jornada del jugador en la temporada y la frecuencia con que jugó. Las
jornadas con datos de futbolfantasy (alineaciones probables, lesiones) se separan:
el bot los usa a diario, pero el histórico de antes de que se recogieran no los tiene.
Solo mide: no cambia nada.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from logic import availability, expected_points
from logic.features import DatosMotor, calcular_features

HORAS_ANTES = 2
# Una jornada con muchas menos filas que las demás está a medio recoger (las fichas
# de los que no jugaron aún no se han releído): medirla sesgaría el resultado.
COBERTURA_MINIMA = 0.8
JORNADAS_PREVIAS = 2  # jornadas jugadas que necesita un jugador para la referencia
TRAMOS_P_JUEGA = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0001)


@dataclass(frozen=True, slots=True)
class Comparacion:
    jornadas: int
    casos: int
    error_bot: float  # error absoluto medio en puntos (M2)
    error_media: float
    correlacion_bot: float
    correlacion_media: float
    sesgo_bot: float  # puntos esperados medios menos los reales
    brier_bot: float  # M1: P(juega) frente a si jugó
    brier_frecuencia: float
    calibracion: tuple[
        tuple[str, int, float, float], ...
    ]  # tramo, casos, P media, jugó


def comparar(
    cargar: Callable[[datetime], DatosMotor], config: dict, ahora: datetime
) -> dict[str, Comparacion | None]:
    """`{"con datos externos": …, "sin datos externos": …}` sobre las jornadas
    acabadas antes de `ahora`. `cargar(corte)` da los datos como los tenía el bot
    ese día (los externos son los del día del corte)."""
    datos = cargar(ahora)
    reales = {
        (p["jugador_id"], p["jornada_id"]): (
            (p["puntos"] or 0) if p["jugo"] else 0,
            bool(p["jugo"]),
        )
        for p in datos.puntos
    }
    filas_por_jornada: dict[int, int] = {}
    for _, jornada in reales:
        filas_por_jornada[jornada] = filas_por_jornada.get(jornada, 0) + 1
    tipica = float(np.median(list(filas_por_jornada.values()))) if reales else 0.0
    jornadas = sorted(
        (
            j
            for j in datos.jornadas
            if j["inicio"]
            and j["fin"]
            and j["fin"] < ahora
            and filas_por_jornada.get(j["jornada_id"], 0) >= COBERTURA_MINIMA * tipica
        ),
        key=lambda j: j["inicio"],
    )
    grupos: dict[str, list[tuple]] = {
        "con datos externos": [],
        "sin datos externos": [],
    }
    jornadas_de: dict[str, set[int]] = {nombre: set() for nombre in grupos}
    for j in jornadas:
        corte = j["inicio"] - timedelta(hours=HORAS_ANTES)
        hoy = calcular_features(cargar(corte), config, corte)
        disp = availability.predecir_todos(hoy, config)
        puntos = expected_points.predecir_todos(hoy, disp, config)
        anteriores = [k["jornada_id"] for k in jornadas if k["fin"] < corte]
        grupo = (
            "con datos externos" if hoy.fecha_datos_externos else "sin datos externos"
        )
        for jid, p in puntos.items():
            real = reales.get((jid, j["jornada_id"]))
            previos = [reales[(jid, k)] for k in anteriores if (jid, k) in reales]
            if real is None or len(previos) < JORNADAS_PREVIAS:
                continue
            grupos[grupo].append(
                (
                    p.ep_proxima,
                    float(np.mean([x[0] for x in previos])),
                    real[0],
                    disp[jid].p_juega,
                    float(np.mean([x[1] for x in previos])),
                    float(real[1]),
                )
            )
            jornadas_de[grupo].add(j["jornada_id"])
    return {
        nombre: _comparacion(filas, len(jornadas_de[nombre]))
        for nombre, filas in grupos.items()
    }


def _comparacion(filas: list[tuple], jornadas: int) -> Comparacion | None:
    if len(filas) < 2:
        return None
    ep, media, real, p_juega, frecuencia, jugo = map(np.array, zip(*filas, strict=True))
    calibracion = []
    for bajo, alto in zip(TRAMOS_P_JUEGA, TRAMOS_P_JUEGA[1:], strict=False):
        tramo = (p_juega >= bajo) & (p_juega < alto)
        if tramo.any():
            calibracion.append(
                (
                    f"{bajo:.0%}–{min(alto, 1):.0%}",
                    int(tramo.sum()),
                    float(p_juega[tramo].mean()),
                    float(jugo[tramo].mean()),
                )
            )
    return Comparacion(
        jornadas=jornadas,
        casos=len(filas),
        error_bot=float(np.abs(ep - real).mean()),
        error_media=float(np.abs(media - real).mean()),
        correlacion_bot=_correlacion(ep, real),
        correlacion_media=_correlacion(media, real),
        sesgo_bot=float(ep.mean() - real.mean()),
        brier_bot=float(((p_juega - jugo) ** 2).mean()),
        brier_frecuencia=float(((frecuencia - jugo) ** 2).mean()),
        calibracion=tuple(calibracion),
    )


def _correlacion(a: np.ndarray, b: np.ndarray) -> float:
    if a.std() == 0 or b.std() == 0:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])
