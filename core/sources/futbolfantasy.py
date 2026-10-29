"""futbolfantasy.com: lesiones, sanciones y alineaciones probables (HTML).

Los parsers son funciones puras sobre el HTML; las funciones de red son finas.
Si la web cambia, lo primero que se rompe son las constantes de aquí arriba.
"""

from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from core.models import AlineacionExterna, EstadoExterno
from core.sources.base import FuenteNoDisponible

log = logging.getLogger(__name__)

FUENTE = "futbolfantasy"
URL_LESIONADOS = "https://www.futbolfantasy.com/laliga/lesionados"
URL_SANCIONADOS = "https://www.futbolfantasy.com/laliga/sancionados"
TIMEOUT_S = 30

# Lesionados: una sección por equipo; cada jugador es un `div.elemento`.
SEL_SECCION_LESIONADOS = "section.mod.lesionados"
SEL_ELEMENTO_LESIONADO = "div.elemento"
# Sancionados: mismo esquema; el contenedor existe aunque no haya sancionados.
SEL_CONTENEDOR_SANCIONADOS = ".lesionados_subwrapper"
SEL_SECCION_SANCIONADOS = "section.mod.sancionados"
SEL_ELEMENTO_SANCIONADO = "div.elemento.sancionado"
SEL_ENLACE_EQUIPO = "a[href*='/laliga/equipos/']"
SEL_JUGADOR = "a.jugador"
SEL_ICONO = ".icono img"
SEL_PROBABILIDAD = ".probabilidad-widget"
SEL_LESION = ".comentario .lesion"
SEL_DESDE = ".rounded-card__date"
SEL_HASTA = ".rounded-card__status"
SEL_SANCION = "span.sancion"
# Los entrenadores sancionados salen en la misma lista, sin enlace de jugador: se
# reconocen por la foto (`uploads/images/entrenadores/`).
SEL_FOTO = ".fotocontainer img"
RUTA_FOTO_ENTRENADOR = "/images/entrenadores/"
ESTADO_POR_ICONO = {
    "lesionado_box_min.png": "lesion",
    "duda_box_min.png": "duda",
    "disponible_box_min.png": "disponible",
}
# Partidos de la jornada en curso: columna "Posibles onces jornada" del pie.
TITULO_PARTIDOS = "Posibles onces"
RE_PARTIDO = re.compile(r"/partidos/(\d+-[\w-]+)")
RE_JORNADA = re.compile(r"Posibles alineaciones Jornada (\d+)")
# Partido: cada jugador probable es un `camiseta-wrapper` con su rol.
SEL_ALINEACIONES = ".alineaciones-confrontadas"
SEL_COLUMNA_EQUIPO = ".alineacion_superwrapper"
SEL_JUGADOR_PARTIDO = "div.camiseta-wrapper[data-onceff]"
SEL_CAMISETA = "a.camiseta"
SEL_ENLACE_JUGADOR = "a[href*='/jugadores/']"
RE_SLUG_JUGADOR = re.compile(r"/jugadores/([^/?#]+)")
RE_SLUG_EQUIPO = re.compile(r"/laliga/equipos/([^/?#]+)")
ROLES = {"titular", "suplente"}


# --- Parsers (puros, sin red) -------------------------------------------------


def _sopa(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _texto(nodo) -> str | None:
    if nodo is None:
        return None
    texto = " ".join(nodo.get_text().split())
    return texto or None


def _slug_equipo(nodo) -> str | None:
    for a in nodo.select(SEL_ENLACE_EQUIPO):
        coincide = RE_SLUG_EQUIPO.search(a["href"])
        if coincide:
            return coincide[1]
    return None


def _es_entrenador(elemento) -> bool:
    foto = elemento.select_one(SEL_FOTO)
    if foto is None:
        return False
    return RUTA_FOTO_ENTRENADOR in (foto.get("data-src") or foto.get("src") or "")


def _probabilidad(texto: str | None) -> float | None:
    """'60%' → 0.6."""
    coincide = re.search(r"(\d+(?:[.,]\d+)?)\s*%", texto or "")
    if coincide is None:
        return None
    return round(float(coincide[1].replace(",", ".")) / 100, 4)


def _estado_lesionado(e, equipo: str) -> EstadoExterno:
    enlace = e.select_one(SEL_JUGADOR)
    icono = e.select_one(SEL_ICONO)
    estado = ESTADO_POR_ICONO.get(icono["src"].rsplit("/", 1)[-1]) if icono else None
    if enlace is None or estado is None:
        raise ValueError("jugador sin nombre o con un icono desconocido")
    return EstadoExterno(
        fuente=FUENTE,
        id_externo=RE_SLUG_JUGADOR.search(enlace["href"])[1],
        nombre=_texto(enlace),
        equipo_externo=equipo,
        estado=estado,
        probabilidad=_probabilidad(_texto(e.select_one(SEL_PROBABILIDAD))),
        detalle=_texto(e.select_one(SEL_LESION)),
        desde=_texto(e.select_one(SEL_DESDE)),
        vuelta=_texto(e.select_one(SEL_HASTA)),
    )


def parsear_partidos_jornada(html: str) -> list[str]:
    """URLs de los partidos de la jornada en curso (columna 'Posibles onces')."""
    for titulo in _sopa(html).find_all("h3"):
        if not (_texto(titulo) or "").startswith(TITULO_PARTIDOS):
            continue
        lista = titulo.find_next_sibling("ul")
        if lista is not None:
            return [a["href"] for a in lista.find_all("a", href=RE_PARTIDO)]
    return []


def parsear_jornada(html: str) -> int | None:
    """Número de la jornada que anuncia el pie ('Posibles alineaciones Jornada 11')."""
    coincide = RE_JORNADA.search(_sopa(html).get_text(" "))
    return int(coincide[1]) if coincide else None


def parsear_lesionados(html: str) -> tuple[list[EstadoExterno], list[str]]:
    """(estados, URLs de los partidos de la jornada). 0 jugadores = HTML cambiado."""
    estados: dict[str, EstadoExterno] = {}
    try:
        for seccion in _sopa(html).select(SEL_SECCION_LESIONADOS):
            equipo = _slug_equipo(seccion)
            if equipo is None:
                raise ValueError("sección sin enlace de equipo")
            for e in seccion.select(SEL_ELEMENTO_LESIONADO):
                estado = _estado_lesionado(e, equipo)
                estados.setdefault(estado.id_externo, estado)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise FuenteNoDisponible(FUENTE, f"lesionados: HTML cambiado ({e})") from e
    if not estados:
        raise FuenteNoDisponible(FUENTE, "lesionados: no hay ningún jugador")
    return list(estados.values()), parsear_partidos_jornada(html)


def parsear_sancionados(html: str) -> list[EstadoExterno]:
    """Sancionados; una lista vacía es legítima si el contenedor existe."""
    sopa = _sopa(html)
    if sopa.select_one(SEL_CONTENEDOR_SANCIONADOS) is None:
        raise FuenteNoDisponible(FUENTE, "sancionados: falta el contenedor")
    estados: dict[str, EstadoExterno] = {}
    try:
        for seccion in sopa.select(SEL_SECCION_SANCIONADOS):
            equipo = _slug_equipo(seccion)
            if equipo is None:
                raise ValueError("sección sin enlace de equipo")
            for e in seccion.select(SEL_ELEMENTO_SANCIONADO):
                if _es_entrenador(e):
                    continue
                enlace = e.select_one(SEL_JUGADOR)
                id_externo = RE_SLUG_JUGADOR.search(enlace["href"])[1]
                estados.setdefault(
                    id_externo,
                    EstadoExterno(
                        fuente=FUENTE,
                        id_externo=id_externo,
                        nombre=_texto(enlace),
                        equipo_externo=equipo,
                        estado="sancion",
                        detalle=_texto(e.select_one(SEL_SANCION)),
                    ),
                )
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise FuenteNoDisponible(FUENTE, f"sancionados: HTML cambiado ({e})") from e
    return list(estados.values())


def id_partido(url: str) -> str:
    """'https://.../partidos/22532-villarreal-espanyol' → '22532-villarreal-espanyol'"""
    coincide = RE_PARTIDO.search(urlsplit(url).path)
    if coincide is None:
        raise ValueError(f"URL de partido no reconocida: {url}")
    return coincide[1]


def _equipo_de_columna(nodo, equipos: dict[str, str]) -> str:
    """Local o visitante según el antepasado más cercano con esa clase.

    Vale igual para el campo (`campo-wrapper local`) y para los suplentes
    (`alineacion_superwrapper visitante`).
    """
    for padre in nodo.parents:
        for lado in ("local", "visitante"):
            if lado in padre.get("class", []):
                return equipos[lado]
    raise ValueError("jugador fuera de las columnas local y visitante")


def parsear_partido(html: str, url: str) -> list[AlineacionExterna]:
    """Titulares y suplentes probables de un partido. 0 jugadores = HTML cambiado."""
    try:
        partido = id_partido(url)
    except ValueError as e:
        raise FuenteNoDisponible(FUENTE, str(e)) from e
    bloque = _sopa(html).select_one(SEL_ALINEACIONES)
    if bloque is None:
        raise FuenteNoDisponible(FUENTE, f"{partido}: faltan las alineaciones")
    try:
        # Los equipos salen de los enlaces de cada columna, no de la URL (que
        # une dos slugs que pueden llevar guiones).
        equipos: dict[str, str] = {}
        for lado in ("local", "visitante"):
            columna = bloque.select_one(f"{SEL_COLUMNA_EQUIPO}.{lado}")
            slug = _slug_equipo(columna) if columna else None
            if slug is None:
                raise ValueError(f"no se encuentra el equipo {lado}")
            equipos[lado] = slug
        jugadores: dict[str, AlineacionExterna] = {}
        for w in bloque.select(SEL_JUGADOR_PARTIDO):
            rol = w["data-onceff"]
            if rol not in ROLES:
                raise ValueError(f"rol desconocido {rol!r}")
            # Con dos candidatos para un hueco, el principal es el primer enlace.
            enlace = w.select_one(SEL_ENLACE_JUGADOR)
            id_externo = RE_SLUG_JUGADOR.search(enlace["href"])[1]
            camiseta = w.select_one(SEL_CAMISETA)
            jugadores.setdefault(
                id_externo,
                AlineacionExterna(
                    fuente=FUENTE,
                    partido_externo=partido,
                    id_externo=id_externo,
                    equipo_externo=_equipo_de_columna(w, equipos),
                    rol=rol,
                    probabilidad=_probabilidad(camiseta.get("data-probabilidad")),
                ),
            )
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise FuenteNoDisponible(FUENTE, f"{partido}: HTML cambiado ({e})") from e
    if not jugadores:
        raise FuenteNoDisponible(FUENTE, f"{partido}: no hay ningún jugador")
    return list(jugadores.values())


# --- Red (finas) --------------------------------------------------------------


def _descargar(sesion: requests.Session, url: str) -> str:
    try:
        r = sesion.get(url, timeout=TIMEOUT_S, allow_redirects=True)
    except requests.RequestException as e:
        raise FuenteNoDisponible(FUENTE, f"{url}: {type(e).__name__}") from e
    if r.status_code != 200:
        raise FuenteNoDisponible(FUENTE, f"{url}: HTTP {r.status_code}")
    r.encoding = "utf-8"  # sin charset en la cabecera, requests supone latin-1
    return r.text


def obtener_estados(
    sesion: requests.Session, pausa_s: float
) -> tuple[list[EstadoExterno], list[str]]:
    """Lesiones, dudas y sanciones (2 peticiones) y los partidos de la jornada."""
    estados, partidos = parsear_lesionados(_descargar(sesion, URL_LESIONADOS))
    time.sleep(pausa_s)
    sancionados = parsear_sancionados(_descargar(sesion, URL_SANCIONADOS))
    return [*estados, *sancionados], partidos


def obtener_alineaciones(
    sesion: requests.Session, urls: list[str], pausa_s: float
) -> list[AlineacionExterna]:
    """Una petición por partido; un partido que falla no impide los demás."""
    alineaciones: list[AlineacionExterna] = []
    ultimo_fallo: FuenteNoDisponible | None = None
    for url in urls:
        time.sleep(pausa_s)  # también antes de la primera: viene de otra petición
        try:
            alineaciones.extend(parsear_partido(_descargar(sesion, url), url))
        except FuenteNoDisponible as e:
            log.warning("partido saltado: %s", e.motivo)
            ultimo_fallo = e
    if ultimo_fallo is not None and not alineaciones:
        motivo = f"ningún partido legible ({ultimo_fallo.motivo})"
        raise FuenteNoDisponible(FUENTE, motivo)
    return alineaciones
