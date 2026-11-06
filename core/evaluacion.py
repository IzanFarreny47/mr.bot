"""Fase 7: evalúa las recomendaciones guardadas con lo que pasó de verdad (une la BD
con `logic.evaluacion`, que es pura)."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from core.database import BaseDatos
from core.tiempo import MADRID, dia_madrid
from logic.evaluacion import DatosEvaluacion, ResultadoRecomendacion, evaluar

# Se rehacen las de este último tiempo: a los 7 días ya está todo, el resto es margen
# por si el equipo estuvo apagado o la jornada se alargó.
DIAS_EVALUACION = 30


def _momento(r: dict) -> datetime | None:
    return r["fecha_corte"]


def evaluar_recomendaciones(
    bd: BaseDatos, ahora: datetime
) -> list[ResultadoRecomendacion]:
    """Calcula y guarda el resultado, hasta donde se sabe a `ahora`, de las
    recomendaciones de los últimos `DIAS_EVALUACION` días."""
    hoy = dia_madrid(ahora)
    desde = hoy - timedelta(days=DIAS_EVALUACION)
    recomendaciones = bd.recomendaciones_desde(desde)
    inicio = bd.inicio_epoca(ahora)
    if inicio is not None:
        # Las de antes de un reinicio se quedan con el resultado que tenían: la
        # plantilla de después no dice si se siguieron (se vacía entera).
        recomendaciones = [
            r for r in recomendaciones if _momento(r) is None or _momento(r) >= inicio
        ]
    jugadores = {r["jugador_id"] for r in recomendaciones if r["jugador_id"]}
    datos = DatosEvaluacion(
        mi_id=bd.mi_id(),
        valores=bd.valores_entre(jugadores, desde, hoy),
        puntos=bd.puntos_en_jornadas(jugadores),
        plantilla=bd.mi_plantilla_por_dia(desde),
        compras=tuple(bd.compras_desde(datetime.combine(desde, time(), tzinfo=MADRID))),
        jornadas=tuple(bd.jornadas_todas()),
    )
    resultados = evaluar(recomendaciones, datos, ahora)
    bd.guardar_resultados(resultados, ahora)
    return resultados
