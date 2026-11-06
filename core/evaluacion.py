"""Fase 7: evalúa las recomendaciones guardadas con lo que pasó de verdad (une la BD
con `logic.evaluacion`, que es pura)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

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


def evaluar_onces(bd: BaseDatos, config: dict, ahora: datetime) -> list[EvaluacionOnce]:
    """El once del bot frente al mejor posible y al mío, en las últimas jornadas
    acabadas (`logic/evaluacion_once.py`). Las de antes del último reinicio no: la
    plantilla de después no es la de entonces. Ajustes en `evaluacion`."""
    cfg = config["evaluacion"]
    inicio_epoca = bd.inicio_epoca(ahora)
    jornadas = sorted(
        (
            j
            for j in bd.jornadas_todas()
            if j["inicio"] is not None
            and j["fin"] is not None
            and j["fin"] <= ahora
            and (inicio_epoca is None or j["inicio"] >= inicio_epoca)
        ),
        key=lambda j: j["inicio"],
    )[-cfg["jornadas_once"] :]
    if not jornadas:
        return []
    margen = timedelta(days=cfg["dias_plantilla_once"])
    desde = dia_madrid(jornadas[0]["inicio"]) - margen
    recomendadas = bd.alineaciones_recomendadas(desde)
    plantillas = bd.mi_plantilla_por_dia(desde)
    reales = bd.mis_puntos_jornada()
    ids = {jid for dia in plantillas.values() for jid in dia}
    for r in recomendadas:
        ids |= set((r["detalle"] or {}).get("titulares", []))
        if r["capitan_id"] is not None:
            ids.add(r["capitan_id"])
    puntos_todos = bd.puntos_en_jornadas(ids)
    posiciones = bd.posiciones(ids)
    valores_todos = bd.valores_entre(ids, desde, dia_madrid(jornadas[-1]["inicio"]))
    resultado = []
    for j in jornadas:
        inicio, dia = j["inicio"], dia_madrid(j["inicio"])
        # El último once para esta jornada (no para otra) antes del primer partido.
        antes = [
            r
            for r in recomendadas
            if r["fecha_corte"] is not None
            and inicio - margen <= r["fecha_corte"] < inicio
            and r.get("jornada") in (None, j["numero"])
        ]
        # Mi plantilla de ese día o de poco antes (una vieja no sirve).
        dias = [d for d in plantillas if dia - margen <= d <= dia]
        if not antes or not dias:
            continue
        recomendada = antes[-1]
        mios = plantillas[max(dias)]
        titulares = (recomendada["detalle"] or {}).get("titulares", [])
        puntos = {
            jid: p
            for (jid, jornada), p in puntos_todos.items()
            if jornada == j["jornada_id"]
        }
        # Sin la ficha releída, quien no jugó no tiene fila: se mide cuando estén.
        necesarios = set(mios) | set(titulares)
        con_dato = len([jid for jid in necesarios if jid in puntos])
        if con_dato < cfg["cobertura_once"] * len(necesarios):
            continue
        evaluacion = evaluar_once(
            j["numero"],
            j["jornada_id"],
            recomendada,
            {jid: posiciones[jid] for jid in mios if jid in posiciones},
            puntos,
            _valor_al_empezar(valores_todos, necesarios, dia),
            reales.get(j["jornada_id"]),
            config,
        )
        if evaluacion is not None:
            resultado.append(evaluacion)
    return resultado


def _valor_al_empezar(
    valores: dict[tuple[int, date], int], jugadores: set[int], dia: date
) -> dict[int, int]:
    """El último valor conocido de cada jugador hasta `dia` (si el equipo estaba
    apagado ese día, el de antes): fija el multiplicador del capitán."""
    ultimo: dict[int, tuple[date, int]] = {}
    for (jid, d), v in valores.items():
        if jid in jugadores and d <= dia and (jid not in ultimo or d > ultimo[jid][0]):
            ultimo[jid] = (d, v)
    return {jid: v for jid, (_, v) in ultimo.items()}
