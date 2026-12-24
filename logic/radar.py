"""El radar de la liga: el once que se espera de cada manager y qué me falta. Pura.

Ir por detrás no se arregla mirando solo mi plantilla: si el líder tiene mejor
delantera, ahí está la diferencia que hay que cerrar; y si no puede formar un once, esta
jornada es cuando se le recorta. Solo con ids: los nombres de los managers no se guardan
con las recomendaciones (`ResultadoMotor.managers` los da para mostrarlos)."""

from __future__ import annotations

from core.models import ORDEN_POSICIONES
from logic.features import Situacion
from logic.valuation import PerfilJugador, ep_mejor_once, mejor_once

_DIFERENCIA_MINIMA = 0.3  # puntos por jugador: menos no dice nada


def _manager(
    m: dict, plantilla: list[PerfilJugador], config: dict
) -> tuple[dict, dict[str, float]]:
    once = mejor_once(plantilla, 0, config)
    medias: dict[str, float] = {}
    if once is not None:
        eps = {p.jugador_id: p.eps[0] if p.eps else 0.0 for p in plantilla}
        for linea in ORDEN_POSICIONES:
            suyos = [
                eps[j]
                for j, pos in zip(once.titulares, once.posiciones, strict=True)
                if pos == linea
            ]
            if suyos:
                medias[linea] = sum(suyos) / len(suyos)
    fila = {
        "manager_id": m["id"],
        "es_yo": bool(m["es_yo"]),
        # Con huecos si le falta gente: con 12 jugadores no se queda en 0.
        "ep": round(ep_mejor_once(plantilla, 0, config), 1) if plantilla else None,
        "huecos": once is None,
        "jugadores": len(plantilla),
        "completo": once is not None and once.completo,
    }
    return fila, medias


def radar(
    situacion: Situacion,
    mios: list[PerfilJugador],
    rivales: dict[int, PerfilJugador],
    config: dict,
) -> dict | None:
    """Cada manager con sus puntos y lo que se espera de su mejor once en la próxima
    jornada (`ep`, con `huecos` si no puede formarlo), y mi línea más floja: la que más
    puntos
    por jugador pierde contra la media de los rivales. None sin rivales."""
    managers, mias, suyas = [], {}, []
    puntos = situacion.liga.puntos
    for m in situacion.liga.managers:
        if m["es_yo"]:
            plantilla = mios
        else:
            suyos = situacion.liga.jugadores_rivales.get(m["id"], ())
            ids = (j["jugador_id"] for j in suyos)
            plantilla = [rivales[j] for j in ids if j in rivales]
        fila, medias = _manager(m, plantilla, config)
        fila["puntos"] = puntos.get(m["id"])
        managers.append(fila)
        if m["es_yo"]:
            mias = medias
        elif medias:
            suyas.append(medias)
    if len(managers) < 2 or all(m["es_yo"] for m in managers):
        return None
    managers.sort(key=lambda m: (-(m["puntos"] or 0), m["manager_id"]))
    diferencias = {}
    for linea, mia in mias.items():
        otras = [s[linea] for s in suyas if linea in s]
        if otras:
            diferencias[linea] = mia - sum(otras) / len(otras)
    floja = min(diferencias, key=lambda k: diferencias[k], default=None)
    if floja is not None and diferencias[floja] > -_DIFERENCIA_MINIMA:
        floja = None
    return {
        "managers": managers,
        "linea_floja": floja,
        "diferencia_linea": round(diferencias[floja], 1) if floja else None,
    }
