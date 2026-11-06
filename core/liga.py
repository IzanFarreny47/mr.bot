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
`id_uc` guardado no es el de la sesión: el `id_uc` es por liga). Cambiar de liga a
propósito: `python main.py liga --cambiar`.
"""

from __future__ import annotations

import logging
from datetime import datetime

from core.api_client import MisterError
from core.database import BaseDatos

log = logging.getLogger(__name__)

MENSAJE_LIGA_DISTINTA = (
    "La sesión de Mister está en otra liga, no en la que vigila el bot: no se guarda "
    "nada hasta que vuelvas a tu liga en la web de Mister (se reintenta solo). "
    "Si el cambio es a propósito: python main.py liga --cambiar"
)


class LigaDistinta(MisterError):
    """La sesión está en otra liga que la de los datos guardados."""

    def __init__(self, guardada: int | None, sesion: int) -> None:
        super().__init__(MENSAJE_LIGA_DISTINTA)
        self.guardada = guardada  # None: la BD tiene datos de otra liga sin fijar
        self.sesion = sesion


def comprobar_liga(cliente, bd: BaseDatos, ahora: datetime) -> None:
    """Lanza `LigaDistinta` si la sesión no está en la liga de la BD; la primera vez,
    la fija. No hace peticiones aparte: la sesión se abre igual para recoger."""
    sesion = cliente.liga_id
    guardada = bd.liga()
    if guardada is not None:
        if guardada["id_community"] != sesion:
            raise LigaDistinta(guardada["id_community"], sesion)
        return
    mi_id = cliente.manager_id
    anterior = bd.mi_manager_guardado()
    if anterior is not None and anterior != mi_id:
        raise LigaDistinta(None, sesion)
    bd.fijar_liga(sesion, mi_id, ahora)
    log.info("Liga fijada: los datos de esta BD son de la liga de la sesión actual")


def cambiar_liga(cliente, bd: BaseDatos, ahora: datetime) -> bool:
    """Fija la liga de la sesión como la de la BD. Devuelve si ha cambiado."""
    sesion = cliente.liga_id
    guardada = bd.liga()
    if guardada is not None and guardada["id_community"] == sesion:
        return False
    bd.fijar_liga(sesion, cliente.manager_id, ahora)
    if guardada is not None or bd.mi_manager_guardado() not in (
        None,
        cliente.manager_id,
    ):
        log.warning("Liga cambiada a propósito: los datos nuevos son de otra liga")
    return True
