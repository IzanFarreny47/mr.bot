"""Línea de órdenes del bot: `python main.py backfill` (fichas y estadísticas por
jornada; se reanuda si se corta) y `python main.py recoger`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, datetime

from dotenv import load_dotenv

from core.api_client import MisterClient, MisterError, TokenCaducado
from core.config import cargar_config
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


def _crear_cliente(config: dict, token: str, comando: str) -> MisterClient:
    ajustes = dict(config["api"])
    if comando == "backfill":
        for clave in ("pausa_min_s", "pausa_max_s", "max_peticiones"):
            ajustes[clave] = config["backfill"][clave]
    return MisterClient(token, **ajustes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py", description=__doc__)
    parser.add_argument("comando", choices=["backfill", "recoger"])
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    load_dotenv(RAIZ / ".env")
    token = os.environ.get("MISTER_REFRESH_TOKEN")
    if not token:
        print(MENSAJE_SIN_TOKEN, file=sys.stderr)
        return 1

    config = cargar_config()
    cliente = _crear_cliente(config, token, args.comando)
    with BaseDatos(ruta_bd()) as bd:
        ejecucion = bd.iniciar_ejecucion(args.comando, datetime.now(UTC))
        estado, error, codigo = "error", None, 1
        try:
            resumen = (
                backfill(cliente, bd)
                if args.comando == "backfill"
                else recoger(cliente, bd, config)
            )
            estado = "ok" if resumen.completo else "incompleta"
            codigo = 0
        except TokenCaducado:
            error, codigo = MENSAJE_TOKEN_CADUCADO, 2
        except MisterError as e:
            error = f"{type(e).__name__}: {e}"
        except BaseException as e:
            # Fallo propio (BD, código...) o Ctrl+C: se deja constancia y se propaga.
            error = f"{type(e).__name__}: {e}"
            raise
        finally:
            bd.terminar_ejecucion(
                ejecucion, datetime.now(UTC), estado, cliente.peticiones, error
            )
        if codigo == 0:
            print(resumen)
        else:
            print(error, file=sys.stderr)
        return codigo


if __name__ == "__main__":
    sys.exit(main())
