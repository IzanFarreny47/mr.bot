"""Rutas del proyecto, iguales en Windows, macOS, Linux y Raspberry Pi."""

import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def solo_mio(ruta: Path) -> None:
    """Que solo el dueño pueda leer el archivo (el `.env` lleva los tokens). En Windows
    no cambia nada: allí mandan los permisos de la carpeta."""
    ruta.chmod(0o600)


def data_dir() -> Path:
    """Carpeta de datos: `DATA_DIR` (si es relativa, desde la raíz) o `./data`."""
    valor = os.environ.get("DATA_DIR")
    # Unir con una ruta absoluta devuelve esa misma ruta absoluta.
    carpeta = RAIZ / Path(valor) if valor else RAIZ / "data"
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta


def ruta_bd() -> Path:
    return data_dir() / "mister.db"
