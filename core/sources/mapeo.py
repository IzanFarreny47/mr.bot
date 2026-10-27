"""Emparejamiento de equipos y jugadores de una fuente externa con los de Mister.

Un emparejamiento malo es peor que ninguno (daría por lesionado a quien no lo
está): ante la duda no se empareja y se devuelve lo que falta para que el
usuario lo añada a `config/mapeo_manual.yaml`.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import yaml

from core.models import EquipoLaLiga

SUFIJOS = {"jr", "junior"}
# Confianza del emparejamiento por palabras contenidas (apodo / nombre completo).
CONFIANZA_CONTENIDO = 0.9


def normalizar(texto: str) -> str:
    """Minúsculas, sin acentos ni puntuación y sin sufijos como 'Jr.'."""
    sin_acentos = unicodedata.normalize("NFKD", texto)
    sin_acentos = "".join(c for c in sin_acentos if not unicodedata.combining(c))
    palabras = re.sub(r"[\W_]+", " ", sin_acentos.lower()).split()
    return " ".join(p for p in palabras if p not in SUFIJOS)


def nombre_de_slug(slug: str) -> str:
    """'vini-jr' → 'vini jr'; el '-1' final que desempata homónimos se quita."""
    return normalizar(re.sub(r"-\d+$", "", slug).replace("-", " "))


def _parecido(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def cargar_mapeo_manual(ruta: Path) -> dict:
    """`{"equipos": {fuente: {slug: equipo_id}}, "jugadores": {fuente: {...}}}`."""
    datos = {}
    if ruta.is_file():
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}
    return {
        "equipos": datos.get("equipos") or {},
        "jugadores": datos.get("jugadores") or {},
    }


def _palabras_contenidas(a: str, b: str) -> bool:
    """Las palabras de uno están todas en el otro, y no son solo partículas."""
    pa, pb = set(a.split()), set(b.split())
    menor = pa if len(pa) <= len(pb) else pb
    return len("".join(menor)) >= 4 and (pa <= pb or pb <= pa)


def _unico(candidatos: list[tuple[int, float]]) -> tuple[int, float] | None:
    return candidatos[0] if len(candidatos) == 1 else None


def emparejar_equipos(
    externos: list[str],
    equipos: list[EquipoLaLiga],
    manual: dict[str, int],
    umbral: float,
) -> dict[str, int]:
    """Slug o nombre externo → `equipo_id`. Los que no se pueden emparejar faltan.

    Por rondas, de más a menos segura (manual y exacto, palabras contenidas,
    parecido): un equipo de Mister asignado ya no se ofrece en las siguientes, y
    si dos externos se lo disputan en la misma ronda no se asigna a ninguno. Así
    "athletic" no acaba en "Atlético" cuando "atletico" ya lo ha cogido.
    """
    activos = {e.equipo_id: normalizar(e.nombre) for e in equipos if e.activo}
    resultado = {x: int(manual[x]) for x in externos if x in manual}
    rondas = (
        lambda a, b: 1.0 if a == b else 0.0,
        lambda a, b: 1.0 if _contiene(a, b) else 0.0,
        lambda a, b: r if (r := _parecido(a, b)) >= umbral else 0.0,
    )
    for puntuar in rondas:
        libres = {i: n for i, n in activos.items() if i not in resultado.values()}
        propuestas: dict[str, int] = {}
        for externo in externos:
            if externo in resultado:
                continue
            nombre = nombre_de_slug(externo)
            elegido = _unico(
                [(i, p) for i, n in libres.items() if (p := puntuar(nombre, n)) > 0]
            )
            if elegido is not None:
                propuestas[externo] = elegido[0]
        disputados = {
            i for i in propuestas.values() if list(propuestas.values()).count(i) > 1
        }
        resultado.update({x: i for x, i in propuestas.items() if i not in disputados})
    return resultado


def _contiene(externo: str, mister: str) -> bool:
    """El externo es un alias corto del de Mister ('racing' ⊂ 'racing de santander').

    Solo en ese sentido: al revés, 'real madrid castilla' acabaría en el Real Madrid.
    """
    palabras = set(externo.split())
    return bool(palabras) and palabras <= set(mister.split())


def _emparejar_uno(
    variantes: set[str], candidatos: list[tuple[int, str]], umbral: float
) -> tuple[int, str, float] | None:
    exactos = [(i, 1.0) for i, n in candidatos if n in variantes]
    if exactos:
        unico = _unico(exactos)
        return (unico[0], "exacto", 1.0) if unico else None
    # Nombre completo frente a apodo ("pedri gonzalez" / "Pedri", "terrats" /
    # "Ramón Terrats"); con un único candidato, que el equipo ya acota.
    contenidos = [
        (i, CONFIANZA_CONTENIDO)
        for i, n in candidatos
        if any(_palabras_contenidas(v, n) for v in variantes)
    ]
    if contenidos:
        unico = _unico(contenidos)
        if unico is None:
            return None
        # Si otro del equipo alarga ese nombre ("Pablo García" / "Pablo García B"),
        # el externo puede ser cualquiera de los dos.
        elegido = set(dict(candidatos)[unico[0]].split())
        if any(elegido < set(n.split()) for i, n in candidatos if i != unico[0]):
            return None
        return unico[0], "contenido", CONFIANZA_CONTENIDO
    parecidos = [(i, max(_parecido(v, n) for v in variantes)) for i, n in candidatos]
    unico = _unico([(i, r) for i, r in parecidos if r >= umbral])
    return (unico[0], "aproximado", round(unico[1], 4)) if unico else None


def emparejar_jugadores(
    externos: list[tuple[str, str, int | None]],
    jugadores_por_equipo: dict[int, list[tuple[int, str]]],
    manual: dict[str, int],
    umbral: float,
) -> dict[str, tuple[int, str, float]]:
    """`id_externo` → (`jugador_id`, método, confianza).

    `externos` son (id_externo, nombre, equipo_id de Mister o None). Solo se
    busca dentro del mismo equipo. Los que no aparezcan en el resultado quedan
    sin emparejar (ambiguos, sin candidato o con equipo desconocido).
    """
    normalizados = {
        equipo: [(jid, normalizar(nombre)) for jid, nombre in jugadores]
        for equipo, jugadores in jugadores_por_equipo.items()
    }
    resultado: dict[str, tuple[int, str, float]] = {}
    for id_externo, nombre, equipo_id in externos:
        if id_externo in manual:
            resultado[id_externo] = (int(manual[id_externo]), "manual", 1.0)
            continue
        candidatos = normalizados.get(equipo_id) if equipo_id is not None else None
        if not candidatos:
            continue
        variantes = {normalizar(nombre), nombre_de_slug(id_externo)} - {""}
        encontrado = _emparejar_uno(variantes, candidatos, umbral)
        if encontrado is not None:
            resultado[id_externo] = encontrado
    return _quitar_repetidos(resultado)


def _quitar_repetidos(
    resultado: dict[str, tuple[int, str, float]],
) -> dict[str, tuple[int, str, float]]:
    """Un jugador de Mister reclamado por dos externos distintos: gana el manual
    o el exacto; si empatan, no se empareja ninguno (ambiguo)."""
    por_jugador = defaultdict(list)
    for id_externo, (jugador_id, metodo, _) in resultado.items():
        por_jugador[jugador_id].append((id_externo, metodo))
    descartados = set()
    for reclamos in por_jugador.values():
        if len(reclamos) < 2:
            continue
        for prioridad in ("manual", "exacto", "aproximado"):
            mejores = [i for i, m in reclamos if m == prioridad]
            if mejores:
                descartados.update(i for i, _ in reclamos if i not in mejores)
                if len(mejores) > 1 and prioridad != "manual":
                    descartados.update(mejores)
                break
    return {i: v for i, v in resultado.items() if i not in descartados}
