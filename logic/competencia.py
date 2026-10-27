"""Competencia en las pujas: probabilidad de ganar una puja ciega (plan C.4, D1).

Con el modelo de rivales de M5 (`logic/rivals.py`) sale de los datos de la liga. Sin él
(o sin rivales conocidos) queda la versión provisional: la mejor puja rival sigue una
lognormal sin datos reales. `compras.py` solo usa `p_ganar`.
"""

from __future__ import annotations

import math

from logic import rivals
from logic.rivals import ModeloRivales


def p_ganar(
    oferta: dict, x: int, config: dict, modelo: ModeloRivales | None = None
) -> float:
    """P(ganar) pujando `x` euros por la oferta (dict del mercado: `valor` y
    `precio_salida`; `posicion` y `vendedor_id` si se conocen). Creciente en `x`.

    Con `modelo`, el de M5 (`rivals.p_ganar`). Sin él, el provisional:
    `p_sin_pujas + (1 − p_sin_pujas) × F(x)`, con F la distribución de la mejor puja
    rival: lognormal de mediana `valor × (1 + sobrepago_rival_por_defecto)` y
    dispersión `dispersion_pujas_rivales` (σ del logaritmo)."""
    if modelo is not None and modelo.perfiles:
        return rivals.p_ganar(oferta, x, modelo, config)
    cfg = config["mercado"]
    p_sin = cfg["p_sin_pujas"]
    if x <= 0:
        return p_sin
    referencia = oferta.get("valor") or oferta["precio_salida"]
    mediana = referencia * (1 + cfg["sobrepago_rival_por_defecto"])
    sigma = cfg["dispersion_pujas_rivales"]
    z = (math.log(x) - math.log(mediana)) / sigma
    f = 0.5 * (1 + math.erf(z / math.sqrt(2)))
    return p_sin + (1 - p_sin) * f
