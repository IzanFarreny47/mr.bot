"""Cuándo se espera que vuelva un lesionado, según el texto de la fuente («Baja hasta
principios de enero», «Baja confirmada para la jornada 17»). Pura."""

from __future__ import annotations

import re
from datetime import date, timedelta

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
_DESDE = re.compile(r"(\d{1,2})/(\d{1,2})")
_PARTIDOS = re.compile(r"\((\d+)/(\d+)\)")


def fecha_desde(texto: str | None, hoy: date) -> date | None:
    """El último «21/12» que ya ha pasado («Desde 21/12 (3 días)»)."""
    m = _DESDE.search(texto or "")
    if m is None:
        return None
    for año in (hoy.year, hoy.year - 1):
        try:
            dia = date(año, int(m[2]), int(m[1]))
        except ValueError:
            continue
        if dia <= hoy:
            return dia
    return None


def fecha_vuelta(texto: str | None, hoy: date, desde: str | None = None) -> date | None:
    """El día en que se espera que vuelva: «hasta enero» es el 1 de enero. Es el primer
    mes con ese nombre contando desde que se lesionó (`desde`, el texto de la fuente):
    un cruzado roto en diciembre «hasta agosto» es el agosto que viene, no el pasado.
    None si el texto no lo dice."""
    m = _HASTA.search((texto or "").lower())
    if m is None:
        return None
    mes = _MESES.index(m[2]) + 1
    dia = _DIA.get(m[1], 1)
    if m[3]:
        return date(int(m[3]), mes, dia)
    inicio = fecha_desde(desde, hoy)
    if inicio is None:  # sin saberlo, lo más que puede llevar atrasada es un mes
        inicio = (hoy.replace(day=1) - timedelta(days=1)).replace(day=1)
    return date(inicio.year + (mes < inicio.month), mes, dia)


def partidos_de_sancion(detalle: str | None) -> int:
    """Los que le quedan después del próximo: «Sanción disciplinaria (3/4)», uno."""
    m = _PARTIDOS.search(detalle or "")
    return max(0, int(m[2]) - int(m[1])) if m else 0


def jornada_de_baja(texto: str | None) -> int | None:
    """La jornada de la que habla («Baja confirmada para la jornada 17», «Duda para
    la jornada 18»)."""
    m = _JORNADA.search((texto or "").lower())
    return int(m[1]) if m else None
