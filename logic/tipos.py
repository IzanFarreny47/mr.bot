"""Tipos comunes de los modelos del motor."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Factor:
    """Una razón de una predicción: frase en español y su peso con signo, en la
    unidad de la predicción (probabilidad en M1, puntos en M2)."""

    descripcion: str
    aporte: float


def principales(factores: Iterable[Factor], n: int = 4) -> tuple[Factor, ...]:
    """Los `n` factores de mayor |aporte| (a igualdad, el primero que llegó)."""
    return tuple(sorted(factores, key=lambda f: -abs(f.aporte))[:n])


@dataclass(frozen=True, slots=True)
class Recomendacion:
    """Lo que el bot sugiere (plan C.6). `accion` es la frase; `importe` en euros;
    `score` ordena las recomendaciones del mismo tipo; `confianza` va de 0 a 1."""

    tipo: str  # alineacion | puja | venta | ...
    accion: str
    jugador_id: int | None
    importe: int | None
    score: float
    confianza: float
    factores: tuple[Factor, ...]
    detalle: dict
