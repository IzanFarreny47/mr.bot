"""Piezas comunes a las fuentes externas."""

from __future__ import annotations

import requests


class FuenteNoDisponible(Exception):
    """La fuente no responde o su HTML ha cambiado: el bot sigue sin esos datos."""

    def __init__(self, fuente: str, motivo: str) -> None:
        super().__init__(f"{fuente}: {motivo}")
        self.fuente = fuente
        self.motivo = motivo


def crear_sesion(user_agent: str) -> requests.Session:
    """Sesión con un User-Agent que identifica al proyecto (sin camuflaje)."""
    sesion = requests.Session()
    sesion.headers["User-Agent"] = user_agent
    return sesion
