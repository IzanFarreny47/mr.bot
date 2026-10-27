"""Competencia en las pujas: probabilidad de ganar una puja ciega (plan C.4, D1).

Con el modelo de rivales de M5 (`logic/rivals.py`) sale de los datos de la liga. Sin él
(o sin rivales conocidos) queda la versión provisional: la mejor puja rival sigue una
lognormal sin datos reales. `compras.py` usa `p_ganar` (o `preparar`, que la deja
lista para recorrer una rejilla de pujas).
"""

from __future__ import annotations

import math
from collections.abc import Callable

from logic import rivals
from logic.rivals import ModeloRivales


def preparar(
    oferta: dict,
    config: dict,
    modelo: ModeloRivales | None = None,
    preparada: rivals.PujasOferta | None = None,
) -> Callable[[int], float]:
    """`x ↦ P(ganar)` de una oferta, con lo que no depende de `x` calculado una sola
    vez: para recorrer una rejilla de pujas. Con `modelo` usa los rivales de M5
    (`preparada`, si ya se calcularon); sin él, la versión provisional."""
    if modelo is not None and modelo.perfiles:
        return (preparada or rivals.preparar(oferta, modelo, config)).p_ganar
    cfg = config["mercado"]
    p_sin = cfg["p_sin_pujas"]
    referencia = oferta.get("valor") or oferta["precio_salida"]
    mediana = referencia * (1 + cfg["sobrepago_rival_por_defecto"])
    sigma = cfg["dispersion_pujas_rivales"]

    def provisional(x: int) -> float:
        if x <= 0:
            return p_sin
        z = (math.log(x) - math.log(mediana)) / sigma
        f = 0.5 * (1 + math.erf(z / math.sqrt(2)))
        return p_sin + (1 - p_sin) * f

    return provisional


def p_ganar(
    oferta: dict, x: int, config: dict, modelo: ModeloRivales | None = None
) -> float:
    """P(ganar) pujando `x` euros por la oferta (dict del mercado: `valor` y
    `precio_salida`; `posicion` y `vendedor_id` si se conocen). Creciente en `x`.

    Con `modelo`, el de M5 (`rivals.p_ganar`). Sin él, el provisional:
    `p_sin_pujas + (1 − p_sin_pujas) × F(x)`, con F la distribución de la mejor puja
    rival: lognormal de mediana `valor × (1 + sobrepago_rival_por_defecto)` y
    dispersión `dispersion_pujas_rivales` (σ del logaritmo)."""
    return preparar(oferta, config, modelo)(x)
