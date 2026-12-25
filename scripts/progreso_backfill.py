"""Progreso del backfill: lo que falta, el ritmo y la hora estimada.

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

from core.config import cargar_config  # noqa: E402
from core.paths import ruta_bd  # noqa: E402

MADRID = ZoneInfo("Europe/Madrid")
VENTANA_MIN = 10
PAUSA_S = 30


def _linea(con: sqlite3.Connection, con_estadisticas: bool) -> str:
    def contar(sql: str, *datos: str) -> int:
        return con.execute(sql, datos).fetchone()[0]

    desde = (datetime.now(UTC) - timedelta(minutes=VENTANA_MIN)).isoformat(
        timespec="seconds"
    )
    total = contar("SELECT COUNT(*) FROM jugadores WHERE activo = 1")
    pendientes = contar(
        "SELECT COUNT(*) FROM jugadores WHERE activo = 1 AND ficha_leida_en IS NULL"
    )
    recientes = contar(
        "SELECT COUNT(*) FROM jugadores WHERE ficha_leida_en >= ?", desde
    )
    texto = f"{datetime.now(MADRID):%H:%M:%S}  fichas {total - pendientes}/{total}"
    if con_estadisticas:  # backfill.estadisticas
        faltan = contar(
            "SELECT COUNT(*) FROM puntos_jornada p LEFT JOIN estadisticas_jornada e "
            "ON e.jugador_id = p.jugador_id AND e.jornada_id = p.jornada_id "
            "WHERE p.jugo = 1 AND e.jugador_id IS NULL"
        )
        recientes += contar(
            "SELECT COUNT(*) FROM estadisticas_jornada WHERE leido_en >= ?", desde
        )
        texto += f"  estadísticas pendientes {faltan}"
        pendientes += faltan
    ritmo = recientes / VENTANA_MIN  # por minuto
    if not total:
        texto += "  (aún no ha empezado)"
    elif pendientes and ritmo:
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
    con_estadisticas = cargar_config()["backfill"]["estadisticas"]
    try:
        while True:
            print(_linea(con, con_estadisticas), flush=True)
            if not seguir:
                return 0
            time.sleep(PAUSA_S)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
