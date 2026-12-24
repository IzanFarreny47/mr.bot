"""Latido: un aviso desde fuera si el bot deja de funcionar.

Un equipo apagado no puede avisar de que lo está, y si Telegram no contesta tampoco
llegan los avisos de error. Cada vuelta de tareas que acaba, y con Telegram contestando,
llama a una dirección de un vigilante externo (p. ej. healthchecks.io, gratis); si pasa
un rato sin recibirla, es él quien avisa. Lo demás que falle (Mister, la liga) ya lo
cuenta el bot por Telegram. No se avisa del fallo al momento: el margen del vigilante
es lo que separa un corte suelto de una avería.

La dirección va en `.env` (`LATIDO_URL`): quien la tenga puede fingir que el bot vive.
No se manda ningún dato: ni de la liga ni del equipo.
"""

from __future__ import annotations

import logging
import os
from typing import Protocol

import requests

log = logging.getLogger(__name__)

VARIABLE = "LATIDO_URL"
TIMEOUT_S = 10


class _Avisador(Protocol):
    def responde(self) -> bool: ...


def latir(notifier: _Avisador) -> bool:
    """Llama a `LATIDO_URL` si Telegram contesta. Sin configurar no hace nada (ni
    pregunta a Telegram). Nunca lanza: el vigilante no puede parar al bot."""
    url = os.environ.get(VARIABLE, "").strip()
    if not url:
        return False
    if not url.startswith("https://"):
        log.warning("%s no empieza por https://: no se usa", VARIABLE)
        return False
    if not notifier.responde():
        return False
    try:
        r = requests.get(url, timeout=TIMEOUT_S)
    except requests.RequestException as e:
        # Sin el texto del error: lleva la dirección.
        log.warning("Latido sin enviar (%s)", type(e).__name__)
        return False
    if r.status_code != 200:
        log.warning("Latido rechazado (HTTP %s)", r.status_code)
        return False
    return True
