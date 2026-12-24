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
    """1.370.000 → "1,4M"; por debajo de 100.000 €, en miles: "0,0M" no dice nada."""
    if 0 < round(abs(x)) < 95_000:
        return corto(round(abs(x)))
    return coma(abs(x) / 1_000_000) + "M"


def hora_madrid(momento: datetime) -> str:
    return momento.astimezone(MADRID).strftime("%d/%m a las %H:%M")


def corto(x: int, exacto: bool = False) -> str:
    """Euros abreviados para leer en el móvil: 1.370.000 → "1,37M", 460.000 → "460k".
    Con `exacto` (un importe que hay que teclear, como una puja) no se redondea: si
    abreviar perdería cifras, se escribe entero."""
    signo = "-" if x < 0 else ""
    n = abs(x)
    if n < 1000 or (exacto and n % 1000):
        return euros(x)  # "0k" escondería un saldo de -300 €
    if round(n / 1000) < 1000:  # 999.700 € ya es "1M", no "1000k"
        return f"{signo}{round(n / 1000)}k"
    decimales = 3 if exacto else 2
    texto = f"{n / 1_000_000:.{decimales}f}".rstrip("0").rstrip(".")
    return f"{signo}{texto.replace('.', ',')}M"
