"""¿Y si lo hubiera comprado? (Fase 7). Pura.

Para cada oferta que ha pasado por el mercado se compara lo que el bot esperaba de
comprarla con lo que habría pasado, se comprara o no: así aprende de todas sus
predicciones y no solo de lo que hace el usuario.

Lo que habría pasado, en euros y a una semana vista:

- Dinero: el valor del jugador a los 7 días menos el del día (lo esperado: M3).
- Puntos: lo que habría sumado a mi once en las jornadas del horizonte que ya han
  acabado. El once se elige con lo que se esperaba entonces (no con el mejor visto
  después: nadie lo habría acertado) y cuentan los puntos reales del fichado.
- La puja: si la recomendada habría ganado. Si lo compró un rival, había que superar
  su precio; si no lo compró nadie, bastaba con la salida.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class CompraSimulada:
    jugador_id: int
    nombre: str
    corte: datetime
    precio_salida: int
    valor: int
    clasificacion: str  # clara | interesante | no (como `compras.clasificar`)
    puja: int | None  # la que recomendaba; None si no compensaba pujar
    ganaria: bool | None  # None: sin puja
    comprada_por_mi: bool
    dinero_esperado: int  # cambio de valor a 7 días
    dinero_real: int
    puntos_esperados: float  # sobre mi once, en las jornadas acabadas del horizonte
    puntos_reales: float
    jornadas: int  # cuántas de esas jornadas hay
    euros_por_punto: int

    def beneficio_esperado(self, precio: int | None = None) -> float:
        return self._beneficio(self.dinero_esperado, self.puntos_esperados, precio)

    def beneficio_real(self, precio: int | None = None) -> float:
        return self._beneficio(self.dinero_real, self.puntos_reales, precio)

    def _beneficio(self, dinero: int, puntos: float, precio: int | None) -> float:
        pagado = precio if precio is not None else (self.puja or self.precio_salida)
        return self.valor + dinero + puntos * self.euros_por_punto - pagado


@dataclass(frozen=True, slots=True)
class GrupoSimulado:
    n: int
    aciertos: int  # las que habrían salido a cuenta
    esperado: float  # media, en euros
    real: float


@dataclass(frozen=True, slots=True)
class ResumenSimulacion:
    ofertas: int
    grupos: dict[str, GrupoSimulado]  # por clasificación, a la puja del bot si ganaba
    descartadas: GrupoSimulado | None  # las de "no", compradas a la salida
    sin_seguir: GrupoSimulado | None  # recomendadas, ganables y no compradas
    # Cuánto pasa de verdad por cada euro o punto esperado, en las recomendadas
    # (1 = lo que dice; < 1 = el bot es optimista justo con las que elige).
    ratio_dinero: float | None
    ratio_puntos: float | None
    recomendadas: GrupoSimulado | None = None  # todas las ganables, seguidas o no
    # De las que no se siguieron, la que mejor y la que peor habría salido.
    mejor: CompraSimulada | None = None
    peor: CompraSimulada | None = None


def _grupo(casos: list[CompraSimulada]) -> GrupoSimulado | None:
    if not casos:
        return None
    reales = [c.beneficio_real() for c in casos]
    return GrupoSimulado(
        len(casos),
        sum(r > 0 for r in reales),
        sum(c.beneficio_esperado() for c in casos) / len(casos),
        sum(reales) / len(casos),
    )


def _ratio(esperado: Iterable[float], real: Iterable[float]) -> float | None:
    total = sum(esperado)
    return sum(real) / total if total > 0 else None


def resumir(casos: list[CompraSimulada]) -> ResumenSimulacion:
    recomendadas = [c for c in casos if c.clasificacion != "no" and c.puja is not None]
    ganables = [c for c in recomendadas if c.ganaria]
    sin_seguir = sorted(
        (c for c in ganables if not c.comprada_por_mi), key=lambda c: c.beneficio_real()
    )
    grupos = {}
    for nombre in ("clara", "interesante"):
        grupo = _grupo([c for c in ganables if c.clasificacion == nombre])
        if grupo is not None:
            grupos[nombre] = grupo
    return ResumenSimulacion(
        ofertas=len(casos),
        grupos=grupos,
        descartadas=_grupo([c for c in casos if c.clasificacion == "no"]),
        sin_seguir=_grupo(sin_seguir),
        ratio_dinero=_ratio(
            (c.dinero_esperado for c in recomendadas),
            (c.dinero_real for c in recomendadas),
        ),
        ratio_puntos=_ratio(
            (c.puntos_esperados for c in recomendadas),
            (c.puntos_reales for c in recomendadas),
        ),
        recomendadas=_grupo(ganables),
        mejor=sin_seguir[-1] if sin_seguir else None,
        peor=sin_seguir[0] if sin_seguir else None,
    )
