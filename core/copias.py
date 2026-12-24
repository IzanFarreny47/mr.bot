"""Copias de seguridad de la BD (hoja de ruta tras la Fase 7). El histórico no se
puede recuperar: Mister solo guarda un año de valores y un mes de feed.

Una copia al día en `DATA_DIR/<copias.carpeta>` (`mister-AAAA-MM-DD.db.gz`), hecha
en caliente, comprobada (`PRAGMA quick_check`) y comprimida con gzip (unas 6 veces
menos). Cada copia se basta sola: para recuperarla, `python -m gzip -d <copia>` (en
cualquier sistema) y ponerla en lugar de `mister.db` con el bot parado. Se guardan
las `copias.diarias` más recientes y, de las `copias.semanales` semanas anteriores,
la última de cada una.

Con `copias.remoto`, la copia sube además a la nube con rclone (`subir`), siempre a un
remoto **cifrado** (`crypt`): la BD lleva los nombres de los managers.
"""

from __future__ import annotations

import gzip
import logging
import re
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from core.database import BaseDatos
from core.paths import data_dir
from core.tiempo import dia_madrid

log = logging.getLogger(__name__)

# También las de antes de comprimirlas (`.db`), para que la rotación las acabe borrando.
_NOMBRE = re.compile(r"^mister-(\d{4}-\d{2}-\d{2})\.db(\.gz)?$")
_NIVEL_GZIP = (
    6  # el 9 apenas comprime más y tarda cuatro veces más (importa en el móvil)
)


_MINIMO_DE_LA_ANTERIOR = 0.5  # la BD solo crece


class CopiaDefectuosa(Exception):
    """La copia recién hecha no pasa la comprobación, o pesa mucho menos que la
    anterior: se borra y se avisa."""


def nombre(dia: date) -> str:
    return f"mister-{dia.isoformat()}.db.gz"


def copias(carpeta: Path) -> dict[date, Path]:
    """Las copias de la carpeta por día (lo que no tenga el nombre de una copia, no
    se toca)."""
    if not carpeta.exists():
        return {}
    encontradas: dict[date, Path] = {}
    for ruta in sorted(carpeta.iterdir()):  # `.db.gz` va detrás de `.db`: gana
        coincide = _NOMBRE.match(ruta.name)
        if coincide and ruta.is_file():
            encontradas[date.fromisoformat(coincide[1])] = ruta
    return encontradas


def hacer_copia(bd: BaseDatos, carpeta: Path, dia: date) -> Path:
    """Copia de hoy (sustituye a la de hoy si ya había una), comprobada y comprimida."""
    carpeta.mkdir(parents=True, exist_ok=True)
    destino = carpeta / nombre(dia)
    temporal = carpeta / f"mister-{dia.isoformat()}.db.tmp"
    comprimida = carpeta / f"{destino.name}.tmp"
    temporal.unlink(missing_ok=True)
    bd.copiar_a(temporal)
    try:
        resultado = _comprobar(temporal)
    except sqlite3.DatabaseError as e:
        resultado = f"{type(e).__name__}: {e}"
    if resultado != "ok":
        temporal.unlink(missing_ok=True)
        raise CopiaDefectuosa(f"la copia no pasa la comprobación: {resultado}")
    try:
        with (
            temporal.open("rb") as f,
            gzip.open(comprimida, "wb", compresslevel=_NIVEL_GZIP) as g,
        ):
            shutil.copyfileobj(f, g)
        previas = copias(carpeta)
        ultima = previas[max(previas)].stat().st_size if previas else 0
        if comprimida.stat().st_size < _MINIMO_DE_LA_ANTERIOR * ultima:
            raise CopiaDefectuosa(
                "la copia pesa menos de la mitad que la anterior: ¿se han perdido "
                "datos? No se sustituye ni se borra ninguna. Si es normal, mueve la "
                "última a otra carpeta"
            )
        comprimida.replace(destino)  # solo sustituye a la anterior si todo ha ido bien
    finally:
        temporal.unlink(missing_ok=True)
        comprimida.unlink(missing_ok=True)
    # La de hoy sin comprimir (de antes de comprimir las copias), si la hubiera.
    (carpeta / f"mister-{dia.isoformat()}.db").unlink(missing_ok=True)
    return destino


def _comprobar(ruta: Path) -> str:
    con = sqlite3.connect(ruta)
    try:
        return con.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        con.close()


def a_conservar(dias: list[date], diarias: int, semanales: int) -> set[date]:
    """Las `diarias` más recientes y, de las `semanales` semanas (ISO) anteriores a
    las de esas, la más reciente de cada una."""
    ordenados = sorted(dias, reverse=True)
    recientes = ordenados[:diarias]
    conservar = set(recientes)
    semanas_vistas = {d.isocalendar()[:2] for d in recientes}
    guardadas = 0
    for d in ordenados[diarias:]:
        if guardadas >= semanales:
            break
        semana = d.isocalendar()[:2]
        if semana in semanas_vistas:
            continue
        conservar.add(d)
        semanas_vistas.add(semana)
        guardadas += 1
    return conservar


def rotar(carpeta: Path, diarias: int, semanales: int) -> list[Path]:
    """Borra las copias que ya no hacen falta; devuelve las borradas."""
    todas = copias(carpeta)
    conservar = a_conservar(list(todas), diarias, semanales)
    borradas = []
    for dia, ruta in todas.items():
        if dia not in conservar:
            ruta.unlink()
            borradas.append(ruta)
    return borradas


class SubidaFallida(Exception):
    """La copia no ha llegado fuera del equipo (la de aquí está bien). `clase`: qué
    ha fallado, sin horas ni detalles que cambien de una noche a otra: es lo que decide
    si el aviso se repite."""

    def __init__(self, texto: str, clase: str | None = None) -> None:
        super().__init__(texto)
        self.clase = clase or texto


# Para la subida entera: se hace con el candado de las tareas cogido, y el informe no
# puede esperar a una nube que no contesta. Una copia son unos 5 MB.
_LIMITE_SUBIDA_S = 300


def _rclone_hasta(fin: float) -> Callable[..., str]:
    """`_rclone` con el tiempo que quede hasta `fin` (reloj `time.monotonic`)."""
    return lambda *argumentos: _rclone(*argumentos, espera_s=fin - time.monotonic())


def _rclone(*argumentos: str, espera_s: float) -> str:
    orden = argumentos[0]
    if espera_s <= 0:
        raise SubidaFallida(f"rclone {orden} ha tardado demasiado")
    try:
        r = subprocess.run(
            ["rclone", *argumentos],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=espera_s,
        )
    except FileNotFoundError:
        raise SubidaFallida("rclone no está instalado (ver deploy/README.md)") from None
    except subprocess.TimeoutExpired:
        raise SubidaFallida(f"rclone {orden} ha tardado demasiado") from None
    if r.returncode:
        # Solo la última línea: es la del error.
        detalle = (r.stderr.strip().splitlines() or ["sin detalle"])[-1]
        raise SubidaFallida(f"rclone {orden}: {detalle[:200]}", f"rclone {orden}")
    return r.stdout


def subir(
    ruta: Path, config: dict, rclone: Callable[..., str] | None = None
) -> str | None:
    """Sube la copia a `copias.remoto` (p. ej. "copias-mister:") y borra allí las que
    ya no tocan, con la misma rotación. None si no está configurado. Nunca iguala las
    dos carpetas (`rclone sync`): si aquí se perdieran las copias, borraría las de
    allí, que es justo cuando hacen falta."""
    remoto = config["copias"].get("remoto")
    if not remoto:
        return None
    if ":" not in remoto:
        # Para rclone, una ruta sin ":" es una carpeta de este equipo: "subiría" la
        # copia sin cifrar aquí mismo.
        raise SubidaFallida(f'copias.remoto tiene que llevar ":" ({remoto}:)')
    rclone = rclone or _rclone_hasta(time.monotonic() + _LIMITE_SUBIDA_S)
    nombre_remoto = remoto.split(":")[0] + ":"
    tipos = dict(
        linea.split(None, 1)
        for linea in rclone("listremotes", "--long").splitlines()
        if len(linea.split(None, 1)) == 2
    )
    if nombre_remoto not in tipos:
        raise SubidaFallida(f"rclone no tiene ningún remoto {nombre_remoto}")
    if tipos[nombre_remoto].split()[0] != "crypt":
        raise SubidaFallida(f"{nombre_remoto} no está cifrado (tiene que ser crypt)")
    base = remoto if remoto.endswith((":", "/")) else f"{remoto}/"
    rclone("copyto", str(ruta), f"{base}{ruta.name}")
    alli = {}
    for linea in rclone("lsf", "--files-only", base).splitlines():
        coincide = _NOMBRE.match(linea.strip())
        if coincide:
            alli[date.fromisoformat(coincide[1])] = linea.strip()
    if ruta.name not in alli.values():
        raise SubidaFallida("la copia no aparece en el remoto después de subirla")
    cfg = config["copias"]
    conservar = a_conservar(list(alli), cfg["diarias"], cfg["semanales"])
    for dia, archivo in alli.items():
        if dia not in conservar:
            rclone("deletefile", f"{base}{archivo}")
            log.info("Copia antigua borrada del remoto: %s", archivo)
    return f"{base}{ruta.name}"


def copia_ahora(bd: BaseDatos, config: dict, ahora: datetime) -> Path:
    """La copia de hoy (día de Madrid) en `DATA_DIR/<copias.carpeta>`: la usan la
    tarea diaria y `python main.py copia`. Una copia atrasada que se haga pasada la
    medianoche lleva la fecha de cuando se hace: es lo que contiene."""
    carpeta = data_dir() / config["copias"]["carpeta"]
    return copia_del_dia(bd, carpeta, dia_madrid(ahora), config)


def copia_del_dia(bd: BaseDatos, carpeta: Path, dia: date, config: dict) -> Path:
    """Hace la copia de `dia` y rota las antiguas."""
    cfg = config["copias"]
    ruta = hacer_copia(bd, carpeta, dia)
    for borrada in rotar(carpeta, cfg["diarias"], cfg["semanales"]):
        log.info("Copia antigua borrada: %s", borrada.name)
    return ruta
