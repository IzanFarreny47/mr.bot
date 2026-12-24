"""El candado que evita que dos procesos del bot (el servicio, `pendientes`, el menú)
hagan las tareas a la vez.

Es un bloqueo del sistema sobre un archivo, no la existencia del archivo: si el proceso
muere (corte de luz, sin memoria), el sistema lo suelta solo. Antes un archivo huérfano
paraba al bot media hora, y una tarea de más de media hora dejaba entrar a otra."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt


def _coger(descriptor: int) -> bool:
    try:
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def _soltar(descriptor: int) -> None:
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    else:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)


@contextmanager
def candado(ruta: Path) -> Iterator[bool]:
    """Da True si lo ha conseguido (y lo suelta al salir) y False si lo tiene otro. El
    archivo se queda: borrarlo dejaría entrar a dos, cada uno con el suyo."""
    descriptor = os.open(ruta, os.O_CREAT | os.O_RDWR)
    try:
        mio = _coger(descriptor)
        try:
            yield mio
        finally:
            if mio:
                _soltar(descriptor)
    finally:
        os.close(descriptor)
