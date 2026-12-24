"""¿Y si lo hubiera comprado? (Fase 7). Pura.

Para cada oferta que ha pasado por el mercado se compara lo que el bot esperaba de
comprarla con lo que habría pasado, se comprara o no: así aprende de todas sus
predicciones y no solo de lo que hace el usuario.

Lo que habría pasado, en euros y a una semana vista:

- Dinero: el valor del jugador a los 7 días menos el del día (lo esperado: M3).
- Puntos: lo que habría sumado a mi once en las jornadas del horizonte que ya han
  acabado. El once se elige con lo que se esperaba entonces (no con el mejor visto
  después: nadie lo habría acertado) y cuentan los puntos reales del fichado.
  Las que faltan por saber cuentan como lo esperado (lo pagado las incluía) y, si son
  la mayor parte, el caso aún no se mide.
- La puja: si habría ganado. Si lo compró un rival, había que superar su precio; si no
  lo compró nadie, bastaba con la salida.

Se separa lo que el bot **propuso** de verdad (con el saldo y las plazas de ese día) de
las ofertas que **compensaban** según los modelos de ahora, hubiera dinero o no: lo
primero es para el usuario; lo segundo, para saber si el bot valora bien.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

PUNTOS_POCOS = 0.5  # puntos pendientes que no cambian el resultado


@dataclass(frozen=True, slots=True)
class CompraSimulada:
    jugador_id: int
    nombre: str
    corte: datetime
    precio_salida: int
    valor: int
    clasificacion: str  # clara | interesante | no (como `compras.clasificar`)
    puja: int | None  # la mejor según los modelos de ahora; None si no compensaba
    propuesta: int | None  # la que el bot propuso ese día; None si no la propuso
    precio_rival: int | None  # lo que pagó otro; None si no se lo llevó ninguno
    comprada_por_mi: bool
    dinero_esperado: int  # cambio de valor a 7 días
    dinero_real: int
    puntos_esperados: float  # sobre mi once, en las jornadas acabadas del horizonte
    puntos_reales: float
    puntos_pendientes: float  # esperados en las jornadas que faltan por saber
    jornadas: int  # cuántas se saben
    euros_por_punto: int

    @property
    def medible(self) -> bool:
        """Se sabe al menos la mitad de los puntos que se esperaban (o son pocos)."""
        pendientes = abs(self.puntos_pendientes)
        return pendientes <= max(PUNTOS_POCOS, abs(self.puntos_esperados))

    def gana(self, puja: int) -> bool:
        return self.precio_rival is None or puja > self.precio_rival

    def beneficio_esperado(self, precio: int | None = None) -> float:
        return self._beneficio(self.dinero_esperado, self.puntos_esperados, precio)

    def beneficio_real(self, precio: int | None = None) -> float:
        return self._beneficio(self.dinero_real, self.puntos_reales, precio)

    def _beneficio(self, dinero: int, puntos: float, precio: int | None) -> float:
        pagado = precio if precio is not None else (self.puja or self.precio_salida)
        puntos += self.puntos_pendientes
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
    sin_medir: int  # con casi todas sus jornadas por saber: no entran en lo demás
    # Las que compensaban, a la mejor puja si ganaba: todas y por clasificación.
    compensaban: GrupoSimulado | None
    grupos: dict[str, GrupoSimulado]
    descartadas: GrupoSimulado | None  # las de "no", compradas a la salida
    sin_seguir: GrupoSimulado | None  # propuestas, ganables y no hechas, a esa puja
    # Cuánto pasa de verdad por cada euro o punto esperado en las que compensaban
    # (1 = lo que dice; < 1 = el bot es optimista justo con las que elige).
    ratio_dinero: float | None
    ratio_puntos: float | None
    # De las propuestas y no hechas, la que mejor y la que peor habría salido.
    mejor: CompraSimulada | None = None
    peor: CompraSimulada | None = None


def _grupo(
    casos: list[CompraSimulada], propuesta: bool = False
) -> GrupoSimulado | None:
    """A la puja de cada caso o, con `propuesta`, a la que se propuso ese día."""
    if not casos:
        return None
    precios = [c.propuesta if propuesta else None for c in casos]
    pares = list(zip(casos, precios, strict=True))
    reales = [c.beneficio_real(p) for c, p in pares]
    return GrupoSimulado(
        len(casos),
        sum(r > 0 for r in reales),
        sum(c.beneficio_esperado(p) for c, p in pares) / len(casos),
        sum(reales) / len(casos),
    )


def _ratio(esperado: Iterable[float], real: Iterable[float]) -> float | None:
    total = sum(esperado)
    return sum(real) / total if total > 0 else None


def resumir(todos: list[CompraSimulada]) -> ResumenSimulacion:
    casos = [c for c in todos if c.medible]
    buenas = [c for c in casos if c.clasificacion != "no" and c.puja is not None]
    ganables = [c for c in buenas if c.gana(c.puja)]
    sin_seguir = sorted(
        (
            c
            for c in casos
            if c.propuesta is not None and c.gana(c.propuesta) and not c.comprada_por_mi
        ),
        key=lambda c: c.beneficio_real(c.propuesta),
    )
    grupos = {}
    for nombre in ("clara", "interesante"):
        grupo = _grupo([c for c in ganables if c.clasificacion == nombre])
        if grupo is not None:
            grupos[nombre] = grupo
    return ResumenSimulacion(
        ofertas=len(todos),
        sin_medir=len(todos) - len(casos),
        compensaban=_grupo(ganables),
        grupos=grupos,
        descartadas=_grupo([c for c in casos if c.clasificacion == "no"]),
        sin_seguir=_grupo(sin_seguir, propuesta=True),
        ratio_dinero=_ratio(
            (c.dinero_esperado for c in buenas), (c.dinero_real for c in buenas)
        ),
        ratio_puntos=_ratio(
            (c.puntos_esperados for c in buenas), (c.puntos_reales for c in buenas)
        ),
        mejor=sin_seguir[-1] if sin_seguir else None,
        peor=sin_seguir[0] if sin_seguir else None,
    )
