"""Orquestación del backfill y de la recogida diaria (sin red propia).

Cada paso se guarda en cuanto termina: si algo falla después, lo anterior queda.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from core.api_client import LimitePeticiones
from core.database import BaseDatos

log = logging.getLogger(__name__)


def _ahora() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ResumenBackfill:
    descargados: int
    pendientes: int
    completo: bool


@dataclass(frozen=True, slots=True)
class ResumenRecogida:
    jugadores: int
    mercado: int
    managers: int
    plantillas: int
    eventos: int
    fichas: int
    fichas_pendientes: int
    completo: bool


def backfill(
    cliente, bd: BaseDatos, *, ahora: Callable[[], datetime] = _ahora
) -> ResumenBackfill:
    catalogo = cliente.get_todos_los_jugadores()
    momento = ahora()
    bd.guardar_jugadores(catalogo, momento)
    bd.guardar_valores_catalogo(catalogo, momento)

    pendientes = bd.jugadores_sin_backfill(j.jugador_id for j in catalogo)
    descargados = 0
    for jugador_id in pendientes:
        try:
            ficha = cliente.get_jugador(jugador_id)
        except LimitePeticiones:
            log.warning(
                "tope de peticiones alcanzado: se reanudará en la siguiente ejecución"
            )
            break
        bd.guardar_ficha(ficha, ahora())
        descargados += 1
    quedan = len(pendientes) - descargados
    return ResumenBackfill(descargados, quedan, completo=quedan == 0)


def recoger(
    cliente,
    bd: BaseDatos,
    config: dict,
    *,
    ahora: Callable[[], datetime] = _ahora,
) -> ResumenRecogida:
    catalogo = cliente.get_todos_los_jugadores()
    momento = ahora()
    bd.guardar_jugadores(catalogo, momento)
    bd.guardar_valores_catalogo(catalogo, momento)

    ofertas = cliente.get_mercado()
    bd.guardar_mercado(ofertas, ahora())

    mi_id = cliente.manager_id
    managers = cliente.get_clasificacion()
    bd.guardar_clasificacion(managers, mi_id, ahora())

    proteccion = config["liga"]["proteccion_clausula_dias"]
    plantillas = 0
    for m in managers:
        if not m.activo:
            continue
        if m.manager_id == mi_id:
            plantilla = cliente.get_mi_equipo()  # trae también el saldo
        else:
            plantilla = cliente.get_equipo_manager(m.manager_id)
        bd.guardar_plantilla(plantilla, ahora(), proteccion)
        plantillas += 1

    # La primera vez se baja todo el histórico que conserve Mister.
    desde = bd.ultima_fecha_evento() or datetime(2000, 1, 1, tzinfo=UTC)
    eventos = cliente.get_feed(desde)
    bd.guardar_eventos(eventos)

    por_actualizar = bd.jugadores_con_puntos_nuevos(catalogo)
    lote = por_actualizar[: config["recogida"]["max_fichas"]]
    fichas = 0
    completo = True
    for jugador_id in lote:
        try:
            ficha = cliente.get_jugador(jugador_id)
        except LimitePeticiones:
            log.warning("tope de peticiones alcanzado al actualizar fichas")
            completo = False
            break
        bd.guardar_ficha(ficha, ahora())
        fichas += 1
    return ResumenRecogida(
        jugadores=len(catalogo),
        mercado=len(ofertas),
        managers=len(managers),
        plantillas=plantillas,
        eventos=len(eventos),
        fichas=fichas,
        fichas_pendientes=len(por_actualizar) - fichas,
        completo=completo,
    )
