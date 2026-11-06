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
from core.notifier import Aviso, dar_por_avisado
from logic import mensajes

log = logging.getLogger(__name__)

# Una clasificación con menos managers no dice nada.
MINIMO_MANAGERS = 2


def es_reinicio(antes: dict[int, int], ahora: dict[int, int], fraccion: float) -> bool:
    """La suma de los puntos de los managers que estaban (y tenían puntos) ha caído por
    debajo de `fraccion` de lo que era. Dentro de un ciclo los puntos no bajan (una
    corrección de Mister toca a pocos y en poco); basta la suma para que un reinicio
    visto tarde (con alguna jornada ya jugada después) también cuente."""
    comunes = [m for m in ahora if antes.get(m, 0) > 0]
    if len(comunes) < MINIMO_MANAGERS:
        return False
    return sum(ahora[m] for m in comunes) < fraccion * sum(antes[m] for m in comunes)


def comprobar_reinicio(
    bd: BaseDatos, antes: dict[int, int], momento: datetime, config: dict
) -> bool:
    """Tras guardar la clasificación: anota una época nueva si ha habido reinicio."""
    fraccion = config["epocas"]["fraccion_reinicio"]
    if not es_reinicio(antes, bd.puntos_clasificacion(), fraccion):
        return False
    bd.anotar_epoca(momento, "detectada", momento)
    log.warning("Reinicio de la liga detectado: empieza una época nueva")
    return True


def aviso_epoca(bd: BaseDatos, ahora: datetime, config: dict) -> Aviso | None:
    """El aviso de la época nueva si se anotó hace poco (`epocas.dias_aviso`; se
    manda una vez: la firma es su inicio). Si Telegram falla, la siguiente recogida
    lo vuelve a intentar."""
    epoca = bd.ultima_epoca()
    dias = config["epocas"]["dias_aviso"]
    if epoca is None or ahora - epoca["anotada_en"] > timedelta(days=dias):
        return None
    return Aviso(
        "epoca", mensajes.reinicio(), epoca["inicio"].isoformat(), urgente=True
    )


def avisar_epoca(notifier, bd: BaseDatos, ahora: datetime, config: dict) -> None:
    """Manda el aviso de la época nueva, si toca; un fallo solo se anota."""
    if notifier is None:
        return
    aviso = aviso_epoca(bd, ahora, config)
    if aviso is None:
        return
    try:
        notifier.avisar(bd, aviso)
    except Exception as ex:
        log.warning("No se pudo avisar del reinicio: %s", ex)


def deshacer_epoca(bd: BaseDatos, ahora: datetime, config: dict) -> datetime | None:
    """Quita la última época (un reinicio que no lo era) y da por avisada la que
    queda: si no, se avisaría otra vez de un reinicio antiguo."""
    quitada = bd.borrar_ultima_epoca()
    aviso = aviso_epoca(bd, ahora, config)
    if aviso is not None:
        dar_por_avisado(bd, aviso, ahora)
    return quitada
