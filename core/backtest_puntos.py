"""Fase 7: backtesting de M1 (¿juega?) y M2 (puntos esperados) por jornadas.

Para cada jornada ya acabada se calculan las variables con corte `HORAS_ANTES` antes
de su primer partido (`calcular_features` ignora lo posterior) y se compara lo que
habría predicho el bot con lo que pasó, frente a una referencia sencilla: la media
de puntos por jornada del jugador en la temporada y la frecuencia con que jugó. Las
jornadas con datos de futbolfantasy (alineaciones probables, lesiones) se separan:
el bot los usa a diario, pero el histórico de antes de que se recogieran no los tiene.

`ajustar` saca de esas mismas jornadas los pesos de la corrección de M1
(`disponibilidad.correccion`) y la previa por precio de M2
(`puntos_esperados.previa_precio`), y `validar` los compara con los de la configuración
avanzando en el tiempo. Aprenden de todos los jugadores de la liga, los tenga quien los
tenga. Aquí no se cambia nada: solo se mide y se propone.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from core.tiempo import dia_madrid
from logic import availability, expected_points
from logic.features import (
    DatosMotor,
    FeaturesJugador,
    calcular_features,
    fechas_efectivas,
)

HORAS_ANTES = 2
# Una jornada con muchas menos filas que las demás está a medio recoger (las fichas
# de los que no jugaron aún no se han releído): medirla sesgaría el resultado.
COBERTURA_MINIMA = 0.95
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


@dataclass(frozen=True, slots=True)
class Caso:
    """Un jugador en una jornada acabada: lo que se sabía antes y lo que pasó."""

    jornada: int  # posición en el orden en que se jugaron
    corte: datetime  # hasta cuándo se sabía
    fin: datetime  # el efectivo: sin partidos aplazados
    externos: bool  # había datos de futbolfantasy ese día
    con_fuente: bool  # y él, alineación probable
    jugador: FeaturesJugador
    p_señales: float  # P(juega) antes de `disponibilidad.correccion`
    p_juega: float
    ep: float
    factor: float  # rival y campo de su próximo partido: ep = p_juega × mu × factor
    puntos: float
    jugo: bool
    media_previa: float | None  # la referencia: su media y su frecuencia anteriores
    frecuencia_previa: float | None


def recorrer(
    cargar: Callable[[datetime], DatosMotor], config: dict, ahora: datetime
) -> list[Caso]:
    """Todas las jornadas acabadas antes de `ahora`, cada una con lo que se sabía
    `HORAS_ANTES` antes de empezar. `cargar(corte)` da los datos como los tenía el bot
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
    # Las fechas en que se juega de verdad cada jornada: con las brutas, un partido
    # adelantado ponía el corte de la 6 semanas antes, cuando la próxima era la 4.
    jornadas = sorted(
        (
            (inicio, fin, jornada)
            for jornada, (inicio, fin) in fechas_efectivas(datos.jornadas).items()
            if inicio is not None
            and fin is not None
            and fin < ahora
            and filas_por_jornada.get(jornada, 0) >= COBERTURA_MINIMA * tipica
        )
    )
    sin_corregir = {
        **config,
        "disponibilidad": {**config["disponibilidad"], "correccion": None},
    }
    casos = []
    for orden, (inicio, fin, jornada) in enumerate(jornadas):
        corte = inicio - timedelta(hours=HORAS_ANTES)
        hoy = calcular_features(cargar(corte), config, corte)
        señales = availability.predecir_todos(hoy, sin_corregir)
        disp = availability.predecir_todos(hoy, config)
        puntos = expected_points.predecir_todos(hoy, disp, config)
        anteriores = [k for _, acaba, k in jornadas if acaba < corte]
        for jid, p in puntos.items():
            real = reales.get((jid, jornada))
            if real is None or not _es_su_partido(hoy.jugadores[jid], jornada, fin):
                continue
            previos = [reales[(jid, k)] for k in anteriores if (jid, k) in reales]
            basta = len(previos) >= JORNADAS_PREVIAS
            mu = p.ep_jornadas[0].mu if p.ep_jornadas else p.mu_partido
            f = hoy.jugadores[jid]
            casos.append(
                Caso(
                    orden,
                    corte,
                    fin,
                    bool(hoy.fecha_datos_externos),
                    f.prob_titular_externa is not None,
                    f,
                    señales[jid].p_juega,
                    disp[jid].p_juega,
                    p.ep_proxima,
                    mu / p.mu_partido if p.mu_partido else 1.0,
                    real[0],
                    real[1],
                    float(np.mean([x[0] for x in previos])) if basta else None,
                    float(np.mean([x[1] for x in previos])) if basta else None,
                )
            )
    return casos


def _es_su_partido(j: FeaturesJugador, jornada: int, fin: datetime) -> bool:
    """Lo previsto era para esa jornada y su partido se jugó con ella (no aplazado: su
    resultado se supo semanas después). Sin próximos en el calendario, no se sabe."""
    if not j.proximos:
        return True
    p = j.proximos[0]
    if p.jugado:  # adelantado: ya se sabía, no había nada que predecir
        return False
    return p.jornada_id == jornada and (p.inicio is None or p.inicio <= fin)


def comparar_casos(casos: list[Caso]) -> dict[str, Comparacion | None]:
    """`{"con datos externos": …, "sin datos externos": …}`: el bot frente a la media
    y la frecuencia del jugador en la temporada."""
    salida = {}
    for nombre, externos in (
        ("con datos externos", True),
        ("sin datos externos", False),
    ):
        grupo = [
            c for c in casos if c.externos == externos and c.media_previa is not None
        ]
        filas = [
            (c.ep, c.media_previa, c.puntos, c.p_juega, c.frecuencia_previa, c.jugo)
            for c in grupo
        ]
        salida[nombre] = _comparacion(filas, len({c.jornada for c in grupo}))
    return salida


def comparar(
    cargar: Callable[[datetime], DatosMotor], config: dict, ahora: datetime
) -> dict[str, Comparacion | None]:
    return comparar_casos(recorrer(cargar, config, ahora))


def _comparacion(filas: list[tuple], jornadas: int) -> Comparacion | None:
    if len(filas) < 2:
        return None
    ep, media, real, p_juega, frecuencia, jugo = np.array(filas, dtype=float).T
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


# --- Ajuste de M1 y M2 -----------------------------------------------------------

MIN_CASOS_AJUSTE = 400  # con menos no se ajusta un grupo
_L2_JUEGA = 2.0  # freno de los pesos (sobre variables tipificadas)
_L2_PUNTOS = 20.0
_POSICIONES = ("POR", "DEF", "MED")  # frente a DEL


def _logistica(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Regresión logística con freno (Newton); la constante, la última, sin él."""
    A = np.c_[X, np.ones(len(X))]
    freno = np.diag([_L2_JUEGA] * X.shape[1] + [1e-6])
    b = np.zeros(A.shape[1])
    for _ in range(50):
        p = 1 / (1 + np.exp(-A @ b))
        peso = p * (1 - p) + 1e-9
        paso = np.linalg.solve(
            A.T @ (A * peso[:, None]) + freno, A.T @ (y - p) - freno @ b
        )
        b += paso
        if np.abs(paso).max() < 1e-8:
            break
    return b


def _ajustar_correccion(casos: list[Caso]) -> dict[str, float] | None:
    """Los pesos de `availability.variables_correccion`. None con pocos casos."""
    casos = [c for c in casos if c.p_señales > 0 and c.jugador.valor]
    y = np.array([c.jugo for c in casos], dtype=float)
    if len(casos) < MIN_CASOS_AJUSTE or y.min() == y.max():
        return None
    nombres = availability.VARIABLES_CORRECCION
    x = [availability.variables_correccion(c.p_señales, c.jugador) for c in casos]
    X = np.array([[f[v] for v in nombres] for f in x])
    b = _logistica(X, y)
    return dict(zip((*nombres, "constante"), b.tolist(), strict=True))


def _ajustar_previa(casos: list[Caso]) -> dict[str, float] | None:
    """Puntos por partido jugado según el precio y la posición (quienes jugaron)."""
    casos = [c for c in casos if c.jugo and c.jugador.valor]
    if len(casos) < MIN_CASOS_AJUSTE:
        return None
    X = np.array(
        [
            [
                math.log(c.jugador.valor / 1e6),
                expected_points.millones_caros(c.jugador.valor / 1e6),
            ]
            + [c.jugador.posicion == p for p in _POSICIONES]
            + [1.0]
            for c in casos
        ],
        dtype=float,
    )
    y = np.array([c.puntos for c in casos], dtype=float)
    freno = np.diag([_L2_PUNTOS] * (X.shape[1] - 1) + [1e-6])
    b = np.linalg.solve(X.T @ X + freno, X.T @ y)
    claves = ("log_valor", "millon_caro", *_POSICIONES, "constante")
    return dict(zip(claves, b.tolist(), strict=True))


def ajustar(casos: list[Caso]) -> dict | None:
    """Los parámetros nuevos de M1 y M2, como van en la configuración. Con alineación
    probable, pesos propios si hay casos bastantes; si no, los de todos."""
    todos = _ajustar_correccion(casos)
    previa = _ajustar_previa(casos)
    if todos is None or previa is None:
        return None
    con = _ajustar_correccion([c for c in casos if c.con_fuente])
    return {
        "disponibilidad": {
            "correccion": {"con_fuente": con or todos, "sin_fuente": todos}
        },
        "puntos_esperados": {"previa_precio": previa},
    }


def _predecir(c: Caso, config: dict) -> tuple[float, float]:
    """(P(juega), puntos esperados) del caso con los parámetros de `config`."""
    cfg = config["puntos_esperados"]
    p = availability.corregir(
        c.p_señales, c.jugador, config["disponibilidad"], c.con_fuente
    )
    k, j = cfg["prior_partidos"], c.jugador
    base = expected_points.previa(j, cfg)
    if base is None:
        return p, c.ep / c.p_juega * p if c.p_juega > 0 else 0.0
    suma = j.partidos * j.media_partido if j.partidos and j.media_partido else 0.0
    n = j.partidos if j.media_partido is not None else 0
    return p, p * c.factor * (suma + k * base) / (n + k)


@dataclass(frozen=True, slots=True)
class Validacion:
    """Errores en las jornadas de prueba, cada una con lo ajustado en las anteriores."""

    jornadas: int
    casos: int
    brier_actual: float
    brier_nuevo: float
    ecm_actual: float  # error cuadrático medio, en puntos²
    ecm_nuevo: float


def validar(
    casos: list[Caso], config: dict, desde: date | None = None
) -> Validacion | None:
    """Los parámetros de `config` frente a reajustarlos antes de cada jornada; con
    `desde`, solo en las que acabaron después (las que `config` no ha visto)."""
    filas, jornadas = [], 0
    for n in sorted({c.jornada for c in casos}):
        prueba = [c for c in casos if c.jornada == n]
        if desde is not None and dia_madrid(prueba[0].fin) <= desde:
            continue
        # Solo lo que ya había acabado cuando se predijo esta.
        nuevos = ajustar([c for c in casos if c.fin < prueba[0].corte])
        if nuevos is None:
            continue
        reajustada = {
            **config,
            **{s: {**config[s], **nuevos[s]} for s in nuevos},
        }
        jornadas += 1
        for c in prueba:
            actual, nuevo = _predecir(c, config), _predecir(c, reajustada)
            filas.append(
                (
                    (actual[0] - c.jugo) ** 2,
                    (nuevo[0] - c.jugo) ** 2,
                    (actual[1] - c.puntos) ** 2,
                    (nuevo[1] - c.puntos) ** 2,
                )
            )
    if not filas:
        return None
    return Validacion(jornadas, len(filas), *np.mean(filas, axis=0).tolist())
