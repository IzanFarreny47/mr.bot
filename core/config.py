"""Carga de la configuración: `config.example.yaml`, encima `config.yaml` y encima
`DATA_DIR/ajustes.yaml` (lo cambiado desde el menú de Telegram, `core/ajustes.py`)."""

from __future__ import annotations

import logging

import yaml

from core.paths import RAIZ

log = logging.getLogger(__name__)


def combinar_config(base: dict, propia: dict) -> dict:
    """`config.yaml` sobre `config.example.yaml`: las secciones que falten en un
    config.yaml antiguo toman los valores por defecto."""
    resultado = dict(base)
    for clave, valor in propia.items():
        if isinstance(valor, dict) and isinstance(base.get(clave), dict):
            resultado[clave] = combinar_config(base[clave], valor)
        else:
            resultado[clave] = valor
    return resultado


def cargar_config() -> dict:
    def leer(nombre: str) -> dict:
        return yaml.safe_load((RAIZ / nombre).read_text(encoding="utf-8")) or {}

    config = leer("config.example.yaml")
    propia: dict = {}
    if (RAIZ / "config.yaml").exists():
        propia = actualizar_config(leer("config.yaml"))
        config = combinar_config(config, propia)
    from core import ajustes

    del_menu = ajustes.sin_modelos_viejos(config, ajustes.leer())
    for claves in _pisadas(propia, del_menu):
        log.info(
            "%s: manda lo cambiado desde el menú (ajustes.yaml), no config.yaml",
            ".".join(claves),
        )
    from logic.perfil import aplicar_perfil

    # El estilo de juego, encima de todo (no se guarda: se aplica al cargar).
    return aplicar_perfil(combinar_config(config, del_menu))


def _pisadas(
    propia: dict, del_menu: dict, ruta: tuple[str, ...] = ()
) -> list[tuple[str, ...]]:
    """Las claves que están en los dos con valores distintos."""
    pisadas = []
    for clave, valor in del_menu.items():
        if clave not in propia:
            continue
        if isinstance(valor, dict) and isinstance(propia[clave], dict):
            pisadas += _pisadas(propia[clave], valor, (*ruta, clave))
        elif propia[clave] != valor:
            pisadas.append((*ruta, clave))
    return pisadas


def actualizar_config(propia: dict) -> dict:
    """Traduce las claves antiguas de un config.yaml: `liga.reinicio_jornada` (la
    jornada del reinicio) pasó a ser `liga.fin_ciclo` (la última antes de él)."""
    liga = propia.get("liga")
    if isinstance(liga, dict) and "reinicio_jornada" in liga:
        reinicio = liga.pop("reinicio_jornada")
        if "fin_ciclo" not in liga:
            liga["fin_ciclo"] = None if reinicio is None else reinicio - 1
            log.warning(
                "config.yaml: liga.reinicio_jornada ya no se usa; se toma "
                "fin_ciclo = %s (cámbialo en el archivo)",
                liga["fin_ciclo"],
            )
    return propia
