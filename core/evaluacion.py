"""Fase 7: evalúa las recomendaciones guardadas con lo que pasó de verdad (une la BD
con `logic.evaluacion`, que es pura)."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from core.database import BaseDatos
from core.tiempo import MADRID, dia_madrid
from logic.evaluacion import DatosEvaluacion, ResultadoRecomendacion, evaluar
from logic.evaluacion_once import EvaluacionOnce, evaluar_once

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


# Jornadas que se evalúan hacia atrás y cuántas de las fichas de mi plantilla tienen
# que estar ya releídas para medirla (sin ellas, quien no jugó no tiene fila).
JORNADAS_ONCE = 8
COBERTURA_ONCE = 0.9


def evaluar_onces(bd: BaseDatos, config: dict, ahora: datetime) -> list[EvaluacionOnce]:
    """El once del bot frente al mejor posible y al mío, en las últimas jornadas
    acabadas (`logic/evaluacion_once.py`). Las de antes del último reinicio no: la
    plantilla de después no es la de entonces."""
    inicio_epoca = bd.inicio_epoca(ahora)
    jornadas = [
        j
        for j in bd.jornadas_todas()
        if j["inicio"] is not None
        and j["fin"] is not None
        and j["fin"] <= ahora
        and (inicio_epoca is None or j["inicio"] >= inicio_epoca)
    ]
    jornadas = sorted(jornadas, key=lambda j: j["inicio"])[-JORNADAS_ONCE:]
    if not jornadas:
        return []
    desde = dia_madrid(jornadas[0]["inicio"]) - timedelta(days=7)
    recomendadas = bd.alineaciones_recomendadas(desde)
    plantillas = bd.mi_plantilla_por_dia(desde)
    reales = bd.mis_puntos_jornada()
    resultado = []
    for j in jornadas:
        inicio = j["inicio"]
        antes = [
            r
            for r in recomendadas
            if r["fecha_corte"] is not None
            and inicio - timedelta(days=7) <= r["fecha_corte"] < inicio
        ]
        dias = [d for d in plantillas if d <= dia_madrid(inicio)]
        if not antes or not dias:
            continue
        recomendada = antes[-1]
        mios = plantillas[max(dias)]
        posiciones = bd.posiciones(mios)
        titulares = (recomendada["detalle"] or {}).get("titulares", [])
        todos = (set(mios) | set(titulares) | {recomendada["capitan_id"]}) - {None}
        puntos_todos = bd.puntos_en_jornadas(todos)
        puntos = {
            jid: p
            for (jid, jornada), p in puntos_todos.items()
            if jornada == j["jornada_id"]
        }
        if len([jid for jid in mios if jid in puntos]) < COBERTURA_ONCE * len(mios):
            continue  # fichas aún sin releer: se medirá cuando estén
        dia = dia_madrid(inicio)
        valores = {jid: v for (jid, d), v in bd.valores_entre(mios, dia, dia).items()}
        evaluacion = evaluar_once(
            j["numero"],
            j["jornada_id"],
            recomendada,
            {jid: posiciones[jid] for jid in mios if jid in posiciones},
            puntos,
            valores,
            reales.get(j["jornada_id"]),
            config,
        )
        if evaluacion is not None:
            resultado.append(evaluacion)
    return resultado
