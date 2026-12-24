"""Cuándo se espera que vuelva un lesionado, según el texto de la fuente («Baja hasta
principios de enero», «Baja confirmada para la jornada 17»). Pura."""

from __future__ import annotations

import re
from datetime import date

_MESES = (
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre "
    "diciembre"
).split()
_DIA = {"principios": 5, "mediados": 15, "mediadios": 15, "finales": 25}
_HASTA = re.compile(
    rf"(?:({'|'.join(_DIA)}) de )?({'|'.join(_MESES)})"
    r"(?:\s*-\s*\w+)?(?: (?:de )?(\d{4}))?"
)
_JORNADA = re.compile(r"jornada (\d+)")
# Un mes que ya pasó hace más de esto es del año que viene.
_MESES_ATRAS = 5


def fecha_vuelta(texto: str | None, hoy: date) -> date | None:
    """El día en que se espera que vuelva: «hasta enero» es el 1 de enero. None si el
    texto no lo dice."""
    m = _HASTA.search((texto or "").lower())
    if m is None:
        return None
    mes = _MESES.index(m[2]) + 1
    dia = _DIA.get(m[1], 1)
    if m[3]:
        return date(int(m[3]), mes, dia)
    atras = (hoy.month - mes) % 12
    if atras <= _MESES_ATRAS:  # este mes o uno que ya ha pasado
        return date(hoy.year if mes <= hoy.month else hoy.year - 1, mes, dia)
    return date(hoy.year if mes > hoy.month else hoy.year + 1, mes, dia)


def jornada_de_baja(texto: str | None) -> int | None:
    """La jornada que seguro se pierde («Baja confirmada para la jornada 17»)."""
    m = _JORNADA.search((texto or "").lower())
    return int(m[1]) if m else None
