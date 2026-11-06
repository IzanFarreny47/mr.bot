"""Épocas de la liga (hoja de ruta tras la Fase 7).

Algunas ligas se reinician a mitad de temporada: lo deciden sus managers, no Mister, y
Mister vuelve a dejar a todos a cero (puntos, dinero, equipos). El bot no tiene fecha
que leer: lo **detecta** porque los puntos totales de la clasificación nunca bajan
dentro de un ciclo, y en un reinicio bajan los de todos. Entonces anota una época nueva
en la BD (sin borrar nada) y avisa por Telegram. Si una liga reinicia de otra forma:
`python main.py reinicio` (y `reinicio --deshacer` si se ha anotado uno que no lo era).

Qué cuenta solo desde la época: lo que es de la liga y se compara con el pasado (el
cambio de la semana en el informe semanal: puntos, patrimonio). Plantilla, saldo,
cláusulas y clasificación ya son siempre la última lectura. Qué se mantiene: valores
y puntos de los jugadores (son de LaLiga) y cómo puja y clausula cada rival (son las
mismas personas).

`liga.fin_ciclo` (config) dice cuándo acaba el ciclo para que el dinero pierda valor en
las últimas jornadas; la época dice cuándo ha empezado el siguiente.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from core.database import BaseDatos
from core.notifier import Aviso
from logic import mensajes

log = logging.getLogger(__name__)

# Por debajo de esta fracción de los puntos de antes (sumando a todos), es un reinicio
# y no una corrección de puntos de Mister (que toca a unos pocos y en poco).
FRACCION_REINICIO = 0.5
MINIMO_MANAGERS = 2
# Cuánto tiempo después de empezar una época se sigue intentando avisar de ella (si
# Telegram falla, la siguiente tarea lo vuelve a intentar).
DIAS_AVISO = 7


def es_reinicio(antes: dict[int, int], ahora: dict[int, int]) -> bool:
    """Los puntos de todos los managers (los que estaban y tenían puntos) han bajado,
    y mucho."""
    comunes = [m for m in ahora if antes.get(m, 0) > 0]
    if len(comunes) < MINIMO_MANAGERS:
        return False
    if any(ahora[m] >= antes[m] for m in comunes):
        return False
    return sum(ahora[m] for m in comunes) < FRACCION_REINICIO * sum(
        antes[m] for m in comunes
    )


def comprobar_reinicio(bd: BaseDatos, antes: dict[int, int], momento: datetime) -> bool:
    """Tras guardar la clasificación: anota una época nueva si ha habido reinicio."""
    if not es_reinicio(antes, bd.puntos_clasificacion()):
        return False
    bd.anotar_epoca(momento, "detectada", momento)
    log.warning("Reinicio de la liga detectado: empieza una época nueva")
    return True


def aviso_epoca(bd: BaseDatos, ahora: datetime) -> Aviso | None:
    """El aviso de la época nueva si ha empezado hace poco (se manda una vez: la
    firma es su inicio)."""
    inicio = bd.inicio_epoca(ahora)
    if inicio is None or ahora - inicio > timedelta(days=DIAS_AVISO):
        return None
    return Aviso("epoca", mensajes.reinicio(), inicio.isoformat(), urgente=True)
