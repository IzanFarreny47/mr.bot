"""Cuándo se espera que vuelva un lesionado, según el texto de la fuente («Baja hasta
principios de enero», «Baja confirmada para la jornada 17»). Pura."""

from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, timedelta

_MESES = (
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre "
    "diciembre"
).split()
_DIAS = {  # del mes, el primero y el último
    "principios": (5, 10),
    "mediados": (15, 20),
    "mediadios": (15, 20),
    "finales": (25, 31),
}
_ATRASO = timedelta(days=60)  # más que esto no es un retraso: es el año que viene
_HASTA = re.compile(
    rf"(?:({'|'.join(_DIAS)}) de )?({'|'.join(_MESES)})"
    r"(?:\s*-\s*\w+)?(?: (?:de )?(\d{4}))?"
)
_JORNADA = re.compile(r"jornada (\d+)")
_DESDE = re.compile(r"(\d{1,2})/(\d{1,2})")
_TARJETAS = re.compile(r"\bJ(\d+)\b")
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


def plazo_vuelta(
    texto: str | None, hoy: date, desde: str | None = None
) -> tuple[date, date] | None:
    """Entre qué días se espera que vuelva: «hasta enero» es del 1 al 31 de enero; se
    cuenta con él desde el primero y llega tarde si pasa el último. Es el primer mes con
    ese nombre contando desde que se lesionó (`desde`, el texto de la fuente): un
    cruzado roto en diciembre «hasta agosto» es el agosto que viene, no el pasado. None
    si el texto no lo dice."""
    m = _HASTA.search((texto or "").lower())
    if m is None:
        return None
    mes = _MESES.index(m[2]) + 1
    if m[3]:
        return _plazo(int(m[3]), mes, m[1])
    inicio = fecha_desde(desde, hoy)
    if inicio is None:  # sin saberlo, lo más que puede llevar atrasada es un mes
        inicio = (hoy.replace(day=1) - timedelta(days=1)).replace(day=1)
    plazo = _plazo(inicio.year + (mes < inicio.month), mes, m[1])
    # Lesionado en mayo «hasta mayo», leído en diciembre: es el mayo que viene.
    if mes == inicio.month and hoy - plazo[1] > _ATRASO:
        return _plazo(inicio.year + 1, mes, m[1])
    return plazo


def _plazo(año: int, mes: int, parte: str | None) -> tuple[date, date]:
    ultimo = monthrange(año, mes)[1]
    primero, hasta = _DIAS.get(parte, (1, ultimo))
    return date(año, mes, primero), date(año, mes, min(hasta, ultimo))


def partidos_de_sancion(detalle: str | None) -> int:
    """Los que le quedan después del próximo: «Sanción disciplinaria (3/4)», uno."""
    m = _PARTIDOS.search(detalle or "")
    return max(0, int(m[2]) - int(m[1])) if m else 0


def jornada_de_sancion(detalle: str | None) -> int | None:
    """La que se pierde por tarjetas: «Acumulación de tarjetas 1r ciclo J17 J13…» son
    las jornadas en que las vio, y la sanción es para la siguiente a la última (los 20
    casos de oct-dic)."""
    vistas = [int(n) for n in _TARJETAS.findall(detalle or "")]
    return max(vistas) + 1 if vistas else None


def jornada_de_baja(texto: str | None) -> int | None:
    """La jornada de la que habla («Baja confirmada para la jornada 17», «Duda para
    la jornada 18»)."""
    m = _JORNADA.search((texto or "").lower())
    return int(m[1]) if m else None
