"""El estilo de juego (`perfil`): la preferencia de riesgo del usuario, encima de los
parámetros de base (los calibrados con datos). Puro: recibe la config y devuelve otra.

Cada estilo multiplica tres cosas (`perfiles.<estilo>` en la config):

- `umbrales`: los umbrales de compra (`mercado.umbral_compra_clara` 🟢 y
  `umbral_interesante` 🟡). Más alto, solo pujas más claras.
- `puntos`: el precio entero de un punto (lo que paga la liga más su valor
  competitivo; `precio_punto.factor_estilo`). Más alto, pesan más los puntos.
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


_avisados: set[str] = set()


def estilo(config: dict) -> str:
    """El estilo elegido (el de por defecto si no hay o no se conoce; avisa una vez
    por valor desconocido, no en cada carga de la config)."""
    elegido = config.get("perfil", POR_DEFECTO)
    if not isinstance(elegido, str) or elegido not in ESTILOS:
        if repr(elegido) not in _avisados:
            _avisados.add(repr(elegido))
            log.warning("Estilo de juego desconocido (%r): %s", elegido, POR_DEFECTO)
        return POR_DEFECTO
    return elegido


def factores(config: dict) -> dict:
    """Los factores del estilo elegido ({} si faltan o están mal escritos: un
    config.yaml raro no puede tumbar el bot ni el menú que lo arregla)."""
    perfiles = config.get("perfiles")
    if not isinstance(perfiles, dict):
        return {}
    elegidos = perfiles.get(estilo(config))
    return elegidos if isinstance(elegidos, dict) else {}


def aplicar_perfil(config: dict) -> dict:
    """La config con los factores del estilo aplicados (sin `perfiles`, p. ej. en
    los tests, la deja igual)."""
    if "perfiles" not in config:
        return config
    f = factores(config)
    resultado = copy.deepcopy(config)
    mercado = resultado["mercado"]
    for clave in ("umbral_compra_clara", "umbral_interesante"):
        mercado[clave] = round(mercado[clave] * f.get("umbrales", 1.0))
    # Sobre el precio entero del punto (lo que paga la liga más el valor
    # competitivo): `dinero_por_punto` es una regla de la liga y no se toca.
    resultado["precio_punto"]["factor_estilo"] = f.get("puntos", 1.0)
    valoracion = resultado.setdefault("valoracion", {})
    for clave, factor in (("peso_subidas", "subidas"), ("peso_bajadas", "bajadas")):
        valoracion[clave] = valoracion.get(clave, 1.0) * f.get(factor, 1.0)
    return resultado
