"""Orquestación del backfill y de la recogida diaria (sin red propia).

Cada paso se guarda en cuanto termina: si algo falla después, lo anterior queda.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from core.api_client import ContratoRoto, LimitePeticiones, MisterNoDisponible
from core.database import BaseDatos
from core.models import JugadorCatalogo

log = logging.getLogger(__name__)


def _ahora() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ResumenBackfill:
    descargados: int
    pendientes: int

    @property
    def completo(self) -> bool:
        return self.pendientes == 0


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


def _guardar_catalogo(
    cliente, bd: BaseDatos, ahora: Callable[[], datetime]
) -> list[JugadorCatalogo]:
    catalogo = cliente.get_todos_los_jugadores()
    momento = ahora()
    bd.guardar_jugadores(catalogo, momento)
    bd.guardar_valores_catalogo(catalogo, momento)
    return catalogo


def backfill(
    cliente, bd: BaseDatos, *, ahora: Callable[[], datetime] = _ahora
) -> ResumenBackfill:
    catalogo = _guardar_catalogo(cliente, bd, ahora)
    pendientes = bd.fichas_pendientes(catalogo)
    descargados, _ = _descargar_fichas(cliente, bd, pendientes, ahora)
    return ResumenBackfill(descargados, len(pendientes) - descargados)


def _descargar_fichas(
    cliente, bd: BaseDatos, ids: list[int], ahora: Callable[[], datetime]
) -> tuple[int, bool]:
    """Baja y guarda fichas. Devuelve (descargadas, sin incidencias).

    Una ficha ilegible se salta (no bloquea a las demás) y se reintenta en la
    siguiente ejecución; sin peticiones o sin Mister, se para y se reanuda luego.
    """
    descargadas, sin_incidencias = 0, True
    for jugador_id in ids:
        try:
            ficha = cliente.get_jugador(jugador_id)
        except ContratoRoto as e:
            log.warning("ficha de %d ilegible, se salta: %s", jugador_id, e)
            sin_incidencias = False
            continue
        except (LimitePeticiones, MisterNoDisponible) as e:
            log.warning("fichas interrumpidas (%s): se reanudará", type(e).__name__)
            return descargadas, False
        bd.guardar_ficha(ficha, ahora())
        descargadas += 1
    return descargadas, sin_incidencias


def recoger(
    cliente,
    bd: BaseDatos,
    config: dict,
    *,
    ahora: Callable[[], datetime] = _ahora,
) -> ResumenRecogida:
    catalogo = _guardar_catalogo(cliente, bd, ahora)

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

    # Sin eventos guardados (None) se baja todo el histórico que conserve Mister.
    eventos = cliente.get_feed(bd.ultima_fecha_evento())
    bd.guardar_eventos(eventos)

    por_actualizar = bd.fichas_pendientes(catalogo)
    lote = por_actualizar[: config["recogida"]["max_fichas"]]
    fichas, completo = _descargar_fichas(cliente, bd, lote, ahora)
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
