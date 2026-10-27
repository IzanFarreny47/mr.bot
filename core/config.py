"""Carga de la configuración: `config.yaml` sobre `config.example.yaml`."""

from __future__ import annotations

import yaml

from core.paths import RAIZ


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
        config = combinar_config(config, leer("config.yaml"))
    return config
