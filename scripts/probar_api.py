"""Prueba del cliente contra la API real: saldo, plantilla y mercado del día.

Uso: python scripts/probar_api.py   (necesita MISTER_REFRESH_TOKEN en el .env)
Solo lee. Hace 4 peticiones a Mister, con las pausas de config.yaml.
"""

import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from core.api_client import MisterClient, MisterError  # noqa: E402

MADRID = ZoneInfo("Europe/Madrid")


def _config_api() -> dict:
    ruta = RAIZ / "config.yaml"
    if not ruta.exists():
        ruta = RAIZ / "config.example.yaml"
    return yaml.safe_load(ruta.read_text(encoding="utf-8"))["api"]


def _euros(cantidad: int) -> str:
    return f"{cantidad:,} €".replace(",", ".")


def main() -> int:
    load_dotenv(RAIZ / ".env")
    refresh_token = os.environ.get("MISTER_REFRESH_TOKEN")
    if not refresh_token:
        print("Falta MISTER_REFRESH_TOKEN en el .env")
        return 1
    cliente = MisterClient(refresh_token, **_config_api())
    try:
        equipo = cliente.get_mi_equipo()
        mercado = cliente.get_mercado()
    except MisterError as e:
        print(f"{type(e).__name__}: {e}")
        return 1

    saldo = equipo.saldo
    print(f"Saldo: {_euros(saldo.actual)} (futuro {_euros(saldo.futuro)})")
    print(
        f"\nPlantilla ({len(equipo.jugadores)}), valor {_euros(equipo.valor_equipo)}:"
    )
    for j in sorted(equipo.jugadores, key=lambda j: j.posicion):
        valor, clausula = _euros(j.valor), _euros(j.clausula)
        print(f"  {j.posicion} {j.nombre:<25} {valor:>14}  cláusula {clausula}")
    print(f"\nMercado ({len(mercado)}):")
    for o in mercado:
        vendedor = "Mister" if o.vendedor_id is None else "manager"
        cierre = o.fecha_cierre.astimezone(MADRID).strftime("%d/%m %H:%M")
        precio = _euros(o.precio_salida)
        print(f"  {o.posicion} {o.nombre:<25} {precio:>14}  {vendedor}, {cierre}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
