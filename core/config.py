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
    if (RAIZ / "config.yaml").exists():
        config = combinar_config(config, actualizar_config(leer("config.yaml")))
    from core import ajustes

    return combinar_config(config, ajustes.leer())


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
