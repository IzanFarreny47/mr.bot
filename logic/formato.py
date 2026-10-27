"""Formato de las cifras que salen en los textos (español: coma decimal, punto de
millares). Un solo sitio para que todos los mensajes escriban igual."""

from __future__ import annotations

from datetime import datetime

from core.tiempo import MADRID


def euros(x: int) -> str:
    return f"{x:,}".replace(",", ".") + " €"


def coma(x: float, decimales: int = 1, signo: bool = False) -> str:
    """`x` con coma decimal; con `signo`, el + también se escribe."""
    return f"{x:{'+' if signo else ''}.{decimales}f}".replace(".", ",")


def pct(x: float, decimales: int = 0) -> str:
    """Una fracción como porcentaje: 0,254 → "25 %"."""
    return coma(x * 100, decimales) + " %"


def mult(x: float) -> str:
    """Multiplicador del capitán: 1.5 → "x1,5"."""
    return "x" + f"{x:g}".replace(".", ",")


def millones(x: float) -> str:
    return coma(abs(x) / 1_000_000) + "M"


def hora_madrid(momento: datetime) -> str:
    return momento.astimezone(MADRID).strftime("%d/%m a las %H:%M")
