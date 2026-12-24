"""Latido: un aviso desde fuera si el bot deja de funcionar.

Un equipo apagado no puede avisar de que lo está. Cada vuelta de tareas llama a una
dirección de un vigilante externo (p. ej. healthchecks.io, gratis); si pasa un rato sin
recibirla, es él quien avisa. La dirección va en `.env` (`LATIDO_URL`): quien la tenga
puede fingir que el bot vive. No se manda ningún dato: ni de la liga ni del equipo.
"""

from __future__ import annotations

import logging
import os

import requests

log = logging.getLogger(__name__)

VARIABLE = "LATIDO_URL"
TIMEOUT_S = 10


def latir(bien: bool = True) -> bool:
    """Llama a `LATIDO_URL` (con `/fail` si la vuelta ha fallado). Sin configurar no
    hace nada. Nunca lanza: que falle el vigilante no puede parar al bot."""
    url = os.environ.get(VARIABLE, "").strip().rstrip("/")
    if not url:
        return False
    if not url.startswith("https://"):
        log.warning("%s no empieza por https://: no se usa", VARIABLE)
        return False
    try:
        r = requests.get(url if bien else f"{url}/fail", timeout=TIMEOUT_S)
    except requests.RequestException as e:
        # Sin el texto del error: lleva la dirección.
        log.warning("Latido sin enviar (%s)", type(e).__name__)
        return False
    if r.status_code != 200:
        log.warning("Latido rechazado (HTTP %s)", r.status_code)
        return False
    return True
