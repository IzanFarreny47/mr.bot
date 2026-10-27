"""Línea de órdenes del bot: `python main.py backfill` y `python main.py recoger`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

from core.api_client import MisterClient, MisterError, TokenCaducado
from core.database import BaseDatos
from core.paths import RAIZ, ruta_bd
from core.recogida import backfill, recoger

MENSAJE_SIN_TOKEN = (
    "Falta MISTER_REFRESH_TOKEN: copia la cookie refresh-token de Mister en .env"
)
MENSAJE_TOKEN_CADUCADO = (
    "La sesión de Mister ha caducado: copia otra vez la cookie refresh-token "
    "en MISTER_REFRESH_TOKEN (.env)"
)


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


def _crear_cliente(config: dict, token: str, comando: str) -> MisterClient:
    ajustes = dict(config["api"])
    if comando == "backfill":
        for clave in ("pausa_min_s", "pausa_max_s", "max_peticiones"):
            ajustes[clave] = config["backfill"][clave]
    return MisterClient(token, **ajustes)


def _ejecutar(comando: str, cliente: MisterClient, bd: BaseDatos, config: dict):
    if comando == "backfill":
        return backfill(cliente, bd)
    return recoger(cliente, bd, config)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py", description=__doc__)
    parser.add_argument("comando", choices=["backfill", "recoger"])
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    load_dotenv(Path(RAIZ) / ".env")
    token = os.environ.get("MISTER_REFRESH_TOKEN")
    if not token:
        print(MENSAJE_SIN_TOKEN, file=sys.stderr)
        return 1

    config = cargar_config()
    cliente = _crear_cliente(config, token, args.comando)
    with BaseDatos(ruta_bd()) as bd:
        ejecucion = bd.iniciar_ejecucion(args.comando, datetime.now(UTC))
        try:
            resumen = _ejecutar(args.comando, cliente, bd, config)
        except TokenCaducado:
            error, codigo = MENSAJE_TOKEN_CADUCADO, 2
        except MisterError as e:
            error, codigo = f"{type(e).__name__}: {e}", 1
        except BaseException as e:
            # Fallo propio (BD, código...) o Ctrl+C: se deja constancia y se propaga.
            bd.terminar_ejecucion(
                ejecucion,
                datetime.now(UTC),
                "error",
                cliente.peticiones,
                f"{type(e).__name__}: {e}",
            )
            raise
        else:
            estado = "ok" if resumen.completo else "incompleta"
            bd.terminar_ejecucion(
                ejecucion, datetime.now(UTC), estado, cliente.peticiones
            )
            print(resumen)
            return 0
        bd.terminar_ejecucion(
            ejecucion, datetime.now(UTC), "error", cliente.peticiones, error
        )
        print(error, file=sys.stderr)
        return codigo


if __name__ == "__main__":
    sys.exit(main())
