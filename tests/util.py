import json
from pathlib import Path

from core.database import BaseDatos

FIXTURES = Path(__file__).parent / "fixtures" / "mister"


def texto(nombre: str) -> str:
    return (FIXTURES / nombre).read_text(encoding="utf-8")


def datos(nombre: str):
    return json.loads(texto(nombre))["data"]


def contar(bd: BaseDatos, tabla: str) -> int:
    return bd._con.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
