"""Competencia en las pujas: probabilidad de ganar una puja ciega (plan C.4, D1).

Versión provisional: la mejor puja rival sigue una lognormal sin datos reales. El paso 6
(M5, rivales) la sustituirá por una estimación con el feed y los saldos; para eso basta
con cambiar `p_ganar`, que es lo único que `compras.py` usa.
"""

from __future__ import annotations

import math


def p_ganar(oferta: dict, x: int, config: dict) -> float:
    """P(ganar) pujando `x` euros por la oferta (dict del mercado: `valor` y
    `precio_salida`). Siempre entre `p_sin_pujas` y 1, y creciente en `x`.

    `p_sin_pujas + (1 − p_sin_pujas) × F(x)`, con F la distribución de la mejor puja
    rival: lognormal de mediana `valor × (1 + sobrepago_rival_por_defecto)` y
    dispersión `dispersion_pujas_rivales` (σ del logaritmo)."""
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
