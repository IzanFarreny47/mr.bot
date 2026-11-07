"""El estilo de juego (`perfil`): la preferencia de riesgo del usuario, encima de los
parámetros de base (los calibrados con datos). Puro: recibe la config y devuelve otra.

Cada estilo multiplica tres cosas (`perfiles.<estilo>` en la config):

- `umbrales`: los umbrales de compra (`mercado.umbral_compra_clara` 🟢 y
  `umbral_interesante` 🟡). Más alto, solo pujas más claras.
- `puntos`: el valor competitivo de un punto (`precio_punto.valor_competitivo`, lo que
  vale un punto además de lo que paga la liga). Más alto, pesan más los puntos.
- `subidas` y `bajadas`: lo que pesan la subida y la bajada esperadas del valor
  (`valoracion.peso_subidas` y `peso_bajadas`). Van por separado: un conservador se
  fía menos de las subidas y teme más las bajadas (con un solo factor, bajarlo haría
  que un jugador que va a caer pareciera menos malo); un especulador pesa más las
  subidas.

Los parámetros de base se pensaron para ganar la liga: ese estilo los deja igual. La
recalibración mueve la base; los estilos se mueven con ella.
"""

from __future__ import annotations

import copy
import logging

log = logging.getLogger(__name__)

ESTILOS = {
    "ganar_liga": (
        "🏆",
        "Ganar la liga",
        "prioriza los puntos: el dinero vale lo justo",
    ),
    "equilibrado": ("⚖️", "Equilibrado", "puntos y dinero, a partes más iguales"),
    "conservador": ("🛡️", "Conservador", "solo pujas muy claras"),
    "especulador": ("📈", "Especulador", "ficha más para revender"),
}
POR_DEFECTO = "ganar_liga"


def estilo(config: dict) -> str:
    """El estilo elegido (el de por defecto si no hay o no se conoce)."""
    elegido = config.get("perfil", POR_DEFECTO)
    if elegido not in ESTILOS:
        log.warning("Estilo de juego desconocido (%r): %s", elegido, POR_DEFECTO)
        return POR_DEFECTO
    return elegido


def aplicar_perfil(config: dict) -> dict:
    """La config con los factores del estilo aplicados. Sin `perfiles` (p. ej. en
    los tests), la deja igual."""
    if "perfiles" not in config:
        return config
    factores = config["perfiles"].get(estilo(config), {})
    resultado = copy.deepcopy(config)
    mercado = resultado["mercado"]
    for clave in ("umbral_compra_clara", "umbral_interesante"):
        mercado[clave] = round(mercado[clave] * factores.get("umbrales", 1.0))
    precio = resultado["precio_punto"]
    precio["valor_competitivo"] = round(
        precio["valor_competitivo"] * factores.get("puntos", 1.0)
    )
    valoracion = resultado.setdefault("valoracion", {})
    for clave, factor in (("peso_subidas", "subidas"), ("peso_bajadas", "bajadas")):
        valoracion[clave] = valoracion.get(clave, 1.0) * factores.get(factor, 1.0)
    return resultado
