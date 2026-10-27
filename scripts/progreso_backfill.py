"""Progreso del backfill: fichas y estadísticas pendientes, ritmo y hora estimada.

Uso: python scripts/progreso_backfill.py            (una vez)
     python scripts/progreso_backfill.py --seguir   (cada 30 s; Ctrl+C para salir)
Solo lee la base de datos.
"""

import sqlite3
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from core.paths import ruta_bd  # noqa: E402

MADRID = ZoneInfo("Europe/Madrid")
VENTANA_MIN = 10
PAUSA_S = 30


def _linea(con: sqlite3.Connection) -> str:
    pendientes = con.execute(
        "SELECT COUNT(*) FROM puntos_jornada p LEFT JOIN estadisticas_jornada e "
        "ON e.jugador_id = p.jugador_id AND e.jornada_id = p.jornada_id "
        "WHERE p.jugo = 1 AND e.jugador_id IS NULL"
    ).fetchone()[0]
    hechas = con.execute("SELECT COUNT(*) FROM estadisticas_jornada").fetchone()[0]
    fichas = con.execute(
        "SELECT COUNT(*) FROM jugadores WHERE activo = 1 AND ficha_leida_en IS NULL"
    ).fetchone()[0]
    desde = (datetime.now(UTC) - timedelta(minutes=VENTANA_MIN)).isoformat(
        timespec="seconds"
    )
    recientes = con.execute(
        "SELECT COUNT(*) FROM estadisticas_jornada WHERE leido_en >= ?", (desde,)
    ).fetchone()[0]
    ritmo = recientes / VENTANA_MIN  # por minuto
    total = hechas + pendientes
    texto = (
        f"{datetime.now(MADRID):%H:%M:%S}  estadísticas {hechas}/{total} "
        f"({hechas / total:.0%})  pendientes {pendientes}  fichas pendientes {fichas}"
    )
    if pendientes and ritmo:
        fin = datetime.now(MADRID) + timedelta(minutes=pendientes / ritmo)
        texto += f"  ritmo {ritmo:.1f}/min  fin hacia las {fin:%H:%M}"
    elif pendientes:
        texto += "  (sin avances en los últimos 10 min: ¿está corriendo?)"
    else:
        texto += "  ¡terminado!"
    return texto


def main() -> int:
    seguir = "--seguir" in sys.argv
    con = sqlite3.connect(f"file:{ruta_bd()}?mode=ro", uri=True, timeout=10)
    try:
        while True:
            print(_linea(con), flush=True)
            if not seguir:
                return 0
            time.sleep(PAUSA_S)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
