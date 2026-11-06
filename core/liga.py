"""Protección de liga (hoja de ruta tras la Fase 7).

La sesión de Mister (el refresh-token) es del usuario, no de una liga: si en la web se
cambia a otra liga, el bot podría seguir recogiendo con la sesión en esa otra y mezclar
sus datos con los de la de verdad (otra plantilla, otros rivales, otro saldo). Los datos
mezclados no se pueden separar después.

Por eso la BD guarda de qué liga son sus datos (`id_community`, tabla `liga`) y, antes
de guardar nada, cada recogida comprueba que la sesión sigue en ella. Si no, se para
sin guardar (`LigaDistinta`): las tareas avisan por Telegram y reintentan cada
`horarios.reintento_liga_min` minutos, hasta que el usuario vuelva a su liga en la web.

La primera vez se fija la liga de la sesión, salvo que la BD ya tenga datos de otra (mi
`id_uc` guardado no es el de la sesión: el `id_uc` es por liga). Una BD sin
clasificación guardada solo puede tener datos de jugadores (valores, fichas), que son
de LaLiga y valen en cualquier liga. Cambiar de liga a propósito:
`python main.py liga --cambiar`.

Se comprueba al abrir la sesión: si se cambia de liga en la web a mitad de una
recogida, lo que quede de ella no se detecta (la siguiente sí).
"""

from __future__ import annotations

import logging
from datetime import datetime
from enum import Enum

from core.api_client import MisterError
from core.database import BaseDatos

log = logging.getLogger(__name__)

MENSAJE_LIGA_DISTINTA = (
    "La sesión de Mister está en otra liga, no en la que vigila el bot: no se guarda "
    "nada hasta que vuelvas a tu liga en la web de Mister (se reintenta solo). "
    "Si el cambio es a propósito: python main.py liga --cambiar"
)


class Estado(Enum):
    MISMA = "misma"  # la sesión está en la liga fijada
    OTRA = "otra"  # la sesión está en otra liga que la fijada
    SIN_FIJAR = "sin_fijar"  # nada fijado ni datos de otra liga: se fijará la de ahora
    SIN_FIJAR_OTRA = "sin_fijar_otra"  # nada fijado, pero los datos son de otra liga


class LigaDistinta(MisterError):
    """La sesión está en otra liga que la de los datos guardados."""

    def __init__(self, sesion: int) -> None:
        super().__init__(MENSAJE_LIGA_DISTINTA)
        self.sesion = sesion


def estado(cliente, bd: BaseDatos) -> Estado:
    """Si la sesión está en la liga de la BD. No hace peticiones aparte: la sesión
    se abre igual para recoger."""
    guardada = bd.liga()
    if guardada is not None:
        return (
            Estado.MISMA if guardada["id_community"] == cliente.liga_id else Estado.OTRA
        )
    anterior = bd.mi_id()
    if anterior is not None and anterior != cliente.manager_id:
        return Estado.SIN_FIJAR_OTRA
    return Estado.SIN_FIJAR


def comprobar_liga(cliente, bd: BaseDatos, ahora: datetime) -> None:
    """Lanza `LigaDistinta` si la sesión no está en la liga de la BD; la primera vez,
    la fija."""
    actual = estado(cliente, bd)
    if actual in (Estado.OTRA, Estado.SIN_FIJAR_OTRA):
        raise LigaDistinta(cliente.liga_id)
    if actual is Estado.SIN_FIJAR:
        bd.fijar_liga(cliente.liga_id, cliente.manager_id, ahora)
        log.info("Liga fijada: los datos de esta BD son de la liga de la sesión")


def cambiar_liga(cliente, bd: BaseDatos, ahora: datetime) -> Estado:
    """Fija la liga de la sesión como la de la BD; devuelve el estado de antes (si
    era `MISMA`, no cambia nada)."""
    antes = estado(cliente, bd)
    if antes is not Estado.MISMA:
        bd.fijar_liga(cliente.liga_id, cliente.manager_id, ahora)
    if antes in (Estado.OTRA, Estado.SIN_FIJAR_OTRA):
        log.warning("Liga cambiada a propósito: los datos nuevos son de otra liga")
    return antes
