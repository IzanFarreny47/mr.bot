"""Orquestación del backfill y de la recogida diaria (sin red propia).

Cada paso se guarda en cuanto termina: si algo falla después, lo anterior queda.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from core.api_client import ContratoRoto, LimitePeticiones, MisterNoDisponible
from core.database import BaseDatos
from core.epocas import comprobar_reinicio
from core.liga import comprobar_liga
from core.models import JugadorCatalogo
from core.paths import RAIZ
from core.sources import futbolfantasy
from core.sources.base import FuenteNoDisponible, crear_sesion
from core.sources.mapeo import (
    cargar_mapeo_manual,
    emparejar_equipos,
    emparejar_jugadores,
    nombre_de_slug,
)
from core.tiempo import dia_madrid

log = logging.getLogger(__name__)

RUTA_MAPEO_MANUAL = RAIZ / "config" / "mapeo_manual.yaml"
UMBRAL_SIMILITUD = 0.85
MAX_EN_LOG = 10
FICHAS_POR_EQUIPO = 3  # candidatos que se prueban si la ficha de uno es ilegible


def _ahora() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ResumenBackfill:
    descargados: int
    pendientes: int
    estadisticas: int = 0
    estadisticas_pendientes: int = 0

    @property
    def completo(self) -> bool:
        return self.pendientes == 0 and self.estadisticas_pendientes == 0


@dataclass(frozen=True, slots=True)
class ResumenRecogida:
    jugadores: int
    mercado: int
    managers: int
    plantillas: int
    eventos: int
    fichas: int
    fichas_pendientes: int
    completo: bool
    estados_externos: int = 0
    alineaciones_externas: int = 0
    estadisticas: int = 0
    estadisticas_pendientes: int = 0
    sin_emparejar: int = 0  # equipos y jugadores externos sin pareja en Mister
    fuentes_caidas: tuple[str, ...] = ()
    ofertas: int = 0  # ofertas recibidas leídas
    rivales_ilegibles: int = 0  # plantillas de rivales que no se han podido leer
    reinicio: bool = False  # los puntos de todos han bajado: época nueva (core/epocas)


def _guardar_catalogo(
    cliente, bd: BaseDatos, ahora: Callable[[], datetime]
) -> list[JugadorCatalogo]:
    catalogo = cliente.get_todos_los_jugadores()
    momento = ahora()
    bd.guardar_jugadores(catalogo, momento)
    bd.guardar_valores_catalogo(catalogo, momento)
    bd.guardar_cambios_catalogo(catalogo, momento)
    return catalogo


def recoger_valores(
    cliente, bd: BaseDatos, *, ahora: Callable[[], datetime] = _ahora
) -> int:
    """Solo el catálogo (una petición): guarda los valores de hoy y devuelve cuántos
    han cambiado desde ayer. 0 = Mister aún no ha hecho la actualización diaria."""
    momento = ahora()
    comprobar_liga(cliente, bd, momento)
    _guardar_catalogo(cliente, bd, lambda: momento)
    return bd.valores_cambiados(dia_madrid(momento))


def backfill(
    cliente,
    bd: BaseDatos,
    *,
    con_estadisticas: bool = True,
    ahora: Callable[[], datetime] = _ahora,
) -> ResumenBackfill:
    """El histórico de los jugadores (fichas) y, si se pide, las estadísticas de cada
    partido, que son casi todas las peticiones. No baja nada de la liga: eso es
    `recoger`."""
    comprobar_liga(cliente, bd, ahora())
    catalogo = _guardar_catalogo(cliente, bd, ahora)
    pendientes = bd.fichas_pendientes(catalogo)
    descargados, _ = _descargar_fichas(cliente, bd, pendientes, ahora)
    _asegurar_jornadas(cliente, bd, ahora)
    pares = bd.estadisticas_pendientes() if con_estadisticas else []
    estadisticas, _ = _descargar_estadisticas(cliente, bd, pares, ahora)
    return ResumenBackfill(
        descargados,
        len(pendientes) - descargados,
        estadisticas,
        len(pares) - estadisticas,
    )


def _asegurar_jornadas(cliente, bd: BaseDatos, ahora: Callable[[], datetime]) -> None:
    """Si falta la tabla `jornadas`, una ficha cualquiera la rellena."""
    if not bd.faltan_jornadas():
        return
    jugador_id = bd.jugador_activo()
    if jugador_id is not None:
        _descargar_fichas(cliente, bd, [jugador_id], ahora)


def _descargar_estadisticas(
    cliente, bd: BaseDatos, pares: list[tuple[int, int]], ahora: Callable[[], datetime]
) -> tuple[int, bool]:
    """Baja y guarda estadísticas por jornada. Devuelve (descargadas, sin incidencias).

    Mister responde 400 si no jugó: se anota para no volver a pedirlo.
    """
    descargadas, sin_incidencias = 0, True
    for jugador_id, jornada_id in pares:
        try:
            est = cliente.get_estadisticas_jornada(jugador_id, jornada_id)
        except ContratoRoto as e:
            log.warning(
                "estadísticas de %d en %d ilegibles, se saltan: %s",
                jugador_id,
                jornada_id,
                e,
            )
            sin_incidencias = False
            continue
        except (LimitePeticiones, MisterNoDisponible) as e:
            log.warning(
                "estadísticas interrumpidas (%s): se reanudarán", type(e).__name__
            )
            return descargadas, False
        if est is None:
            bd.marcar_sin_estadisticas(jugador_id, jornada_id, ahora())
        else:
            bd.guardar_estadisticas(est, ahora())
        descargadas += 1
    return descargadas, sin_incidencias


def _descargar_fichas(
    cliente, bd: BaseDatos, ids: list[int], ahora: Callable[[], datetime]
) -> tuple[int, bool]:
    """Baja y guarda fichas. Devuelve (descargadas, sin incidencias).

    Una ficha ilegible se salta (no bloquea a las demás) y se reintenta en la
    siguiente ejecución; sin peticiones o sin Mister, se para y se reanuda luego.
    """
    descargadas, sin_incidencias = 0, True
    for jugador_id in ids:
        try:
            ficha = cliente.get_jugador(jugador_id)
        except ContratoRoto as e:
            log.warning("ficha de %d ilegible, se salta: %s", jugador_id, e)
            sin_incidencias = False
            continue
        except (LimitePeticiones, MisterNoDisponible) as e:
            log.warning("fichas interrumpidas (%s): se reanudará", type(e).__name__)
            return descargadas, False
        bd.guardar_ficha(ficha, ahora())
        descargadas += 1
    return descargadas, sin_incidencias


def _descargar_calendario(
    cliente, bd: BaseDatos, ahora: Callable[[], datetime], limite: int
) -> tuple[int, bool]:
    """Un equipo con el calendario incompleto se completa con la ficha de uno de
    sus jugadores (la ficha trae todas las jornadas de su equipo). Como mucho
    `limite` fichas; el resto, en la siguiente ejecución."""
    desde = (bd.ultima_jornada_jugada() or 0) + 1
    por_equipo = bd.jugadores_por_equipo()
    descargadas, sin_incidencias = 0, True
    for equipo_id in bd.equipos_sin_calendario(desde):
        if descargadas >= limite:
            return descargadas, False
        if equipo_id not in bd.equipos_sin_calendario(desde):
            continue  # la ficha de otro equipo ya trajo su partido (el rival)
        for jugador_id, _ in por_equipo.get(equipo_id, [])[:FICHAS_POR_EQUIPO]:
            try:
                ficha = cliente.get_jugador(jugador_id)
            except ContratoRoto as e:
                log.warning("ficha de %d ilegible, se prueba otra: %s", jugador_id, e)
                sin_incidencias = False
                continue
            except (LimitePeticiones, MisterNoDisponible) as e:
                log.warning("calendario interrumpido (%s)", type(e).__name__)
                return descargadas, False
            bd.guardar_ficha(ficha, ahora())
            descargadas += 1
            break
    return descargadas, sin_incidencias


def recoger(
    cliente,
    bd: BaseDatos,
    config: dict,
    *,
    ahora: Callable[[], datetime] = _ahora,
    ruta_mapeo_manual: Path = RUTA_MAPEO_MANUAL,
    ligero: bool = False,
) -> ResumenRecogida:
    """La pasada diaria. `ligero` (vigilar y prejornada, varias veces al día) se salta
    el calendario, las fichas y las estadísticas por jornada: lo que cambia poco y
    cuesta muchas peticiones. Antes de guardar nada, comprueba que la sesión sigue en
    la liga de la BD (`core.liga`)."""
    comprobar_liga(cliente, bd, ahora())
    bd.guardar_equipos(cliente.get_equipos(), ahora())
    catalogo = _guardar_catalogo(cliente, bd, ahora)

    ofertas = cliente.get_mercado()
    bd.guardar_mercado(ofertas, ahora())

    mi_id = cliente.manager_id
    managers = cliente.get_clasificacion()
    puntos_antes = bd.puntos_clasificacion()
    bd.guardar_clasificacion(managers, mi_id, ahora())
    reinicio = comprobar_reinicio(bd, puntos_antes, ahora(), config)

    proteccion = config["liga"]["proteccion_clausula_dias"]
    plantillas = ilegibles = 0
    # Los que pueden entrar en mis decisiones: sus fichas se releen tras cada jornada.
    mios: set[int] = set()
    de_rivales: set[int] = set()
    for m in managers:
        if not m.activo:
            continue
        if m.manager_id == mi_id:
            plantilla = cliente.get_mi_equipo()  # trae también el saldo
        else:
            try:
                plantilla = cliente.get_equipo_manager(m.manager_id)
            except ContratoRoto as e:
                # Vale la última que se leyó: sin él hay informe, sin el mío no.
                log.warning("plantilla de un rival ilegible, se salta: %s", e)
                ilegibles += 1
                continue
        bd.guardar_plantilla(plantilla, ahora(), proteccion)
        suyos = mios if m.manager_id == mi_id else de_rivales
        suyos |= {j.jugador_id for j in plantilla.jugadores}
        plantillas += 1

    if ilegibles > 1 and plantillas <= 1:  # todas: ha cambiado la respuesta
        raise ContratoRoto("perfil de manager", "ninguna plantilla rival se lee")

    ofertas_recibidas = _recoger_ofertas_recibidas(cliente, bd, ahora)

    # Sin eventos guardados (None) se baja todo el histórico que conserve Mister.
    eventos = cliente.get_feed(bd.ultima_fecha_evento())
    bd.guardar_eventos(eventos)

    de_calendario = fichas = estadisticas = 0
    completo = limpio = True
    por_actualizar: list[int] = []
    pares: list = []
    if not ligero:
        # El calendario y las fichas comparten el tope de fichas por ejecución.
        max_fichas = config["recogida"]["max_fichas"]
        de_calendario, completo = _descargar_calendario(cliente, bd, ahora, max_fichas)
        momento = ahora()
        acabadas = [
            j["fin"] for j in bd.jornadas_todas() if j["fin"] and j["fin"] <= momento
        ]
        por_actualizar = bd.fichas_pendientes(
            catalogo,
            (mios, {o.jugador_id for o in ofertas}, de_rivales),
            max(acabadas, default=None),
        )
        lote = por_actualizar[: max(0, max_fichas - de_calendario)]
        fichas, limpio = _descargar_fichas(cliente, bd, lote, ahora)
        inferidas = bd.inferir_no_jugaron(catalogo, ahora())
        if inferidas:
            log.info("%d «no jugó» deducidos de puntos sin cambios", inferidas)

    _asegurar_jornadas(cliente, bd, ahora)
    if not ligero:
        pares = bd.estadisticas_pendientes()
        lote_estadisticas = pares[: config["recogida"]["max_estadisticas"]]
        estadisticas, _ = _descargar_estadisticas(cliente, bd, lote_estadisticas, ahora)

    externo = _recoger_fuentes_externas(bd, config, ahora, ruta_mapeo_manual)
    return ResumenRecogida(
        jugadores=len(catalogo),
        mercado=len(ofertas),
        managers=len(managers),
        plantillas=plantillas,
        eventos=len(eventos),
        fichas=de_calendario + fichas,
        fichas_pendientes=len(por_actualizar) - fichas,
        completo=completo and limpio and not ilegibles,
        estadisticas=estadisticas,
        estadisticas_pendientes=len(pares) - estadisticas,
        ofertas=ofertas_recibidas,
        reinicio=reinicio,
        rivales_ilegibles=ilegibles,
        **externo,
    )


def _recoger_ofertas_recibidas(
    cliente, bd: BaseDatos, ahora: Callable[[], datetime]
) -> int:
    """Un contrato roto aquí no tira la recogida: se pierden las ofertas de hoy, no
    el resto. La BD no se toca, así que las pendientes de antes no se dan por idas."""
    try:
        ofertas = cliente.get_ofertas_recibidas()
    except ContratoRoto as e:
        log.warning("ofertas recibidas ilegibles, se sigue sin ellas: %s", e)
        return 0
    bd.guardar_ofertas_recibidas(ofertas, ahora())
    return len(ofertas)


# --- Fuentes externas ---------------------------------------------------------


def _recoger_fuentes_externas(
    bd: BaseDatos,
    config: dict,
    ahora: Callable[[], datetime],
    ruta_mapeo_manual: Path,
) -> dict:
    """Nunca lanza: una fuente caída solo deja la recogida de Mister sin sus datos."""
    ajustes = config.get("fuentes", {})
    ff = ajustes.get("futbolfantasy", {})
    resultado = {
        "estados_externos": 0,
        "alineaciones_externas": 0,
        "sin_emparejar": 0,
        "fuentes_caidas": (),
    }
    if not ff.get("activa", False):
        return resultado

    pausa = ff["pausa_s"]
    sesion = crear_sesion(ff["user_agent"])
    estados, alineaciones = [], []
    try:
        estados, partidos = futbolfantasy.obtener_estados(sesion, pausa)
        bd.guardar_estados_externos(estados, ahora())
        if ff.get("alineaciones", False) and partidos:
            alineaciones = futbolfantasy.obtener_alineaciones(sesion, partidos, pausa)
            bd.guardar_alineaciones_externas(alineaciones, ahora())
    except FuenteNoDisponible as e:
        log.warning("fuente no disponible, se sigue sin esos datos: %s", e)
        resultado["fuentes_caidas"] = (futbolfantasy.FUENTE,)

    umbral = ajustes.get("mapeo", {}).get("umbral_similitud", UMBRAL_SIMILITUD)
    resultado["estados_externos"] = len(estados)
    resultado["alineaciones_externas"] = len(alineaciones)
    resultado["sin_emparejar"] = _emparejar(
        bd, estados, alineaciones, umbral, ruta_mapeo_manual, ahora
    )
    bd.completar_jornada_alineaciones()  # necesita los equipos ya emparejados
    return resultado


def _listar(nombres: list[str]) -> str:
    resto = len(nombres) - MAX_EN_LOG
    texto = ", ".join(nombres[:MAX_EN_LOG])
    return f"{texto} (y {resto} más)" if resto > 0 else texto


def _emparejar(bd, estados, alineaciones, umbral, ruta_manual, ahora) -> int:
    """Empareja los equipos y jugadores externos nuevos y devuelve cuántos faltan."""
    fuente = futbolfantasy.FUENTE
    manual = cargar_mapeo_manual(ruta_manual)
    manual_equipos = manual["equipos"].get(fuente) or {}
    manual_jugadores = manual["jugadores"].get(fuente) or {}

    # Los manuales se reaplican siempre: mandan sobre lo automático ya guardado.
    equipos_guardados = bd.mapeo_equipos(fuente)
    externos = sorted({x.equipo_externo for x in [*estados, *alineaciones]})
    nuevos = [e for e in externos if e not in equipos_guardados or e in manual_equipos]
    pareados = emparejar_equipos(nuevos, bd.equipos(), manual_equipos, umbral)
    bd.guardar_mapeo_equipos(
        fuente,
        {
            e: (equipo, "manual" if e in manual_equipos else "automatico")
            for e, equipo in pareados.items()
        },
        ahora(),
    )
    equipos_guardados.update(pareados)
    equipos_sin = [e for e in nuevos if e not in pareados]
    if equipos_sin:
        log.warning(
            "%d equipos de %s sin emparejar (añádelos a mapeo_manual.yaml): %s",
            len(equipos_sin),
            fuente,
            _listar(equipos_sin),
        )

    jugadores_guardados = bd.mapeo_jugadores(fuente)
    nombres = {e.id_externo: e.nombre for e in estados}
    equipo_de = {x.id_externo: x.equipo_externo for x in [*estados, *alineaciones]}
    candidatos = [
        (i, nombres.get(i) or nombre_de_slug(i), equipos_guardados.get(equipo))
        for i, equipo in sorted(equipo_de.items())
        if i not in jugadores_guardados or i in manual_jugadores
    ]
    pareados_j = emparejar_jugadores(
        candidatos, bd.jugadores_por_equipo(), manual_jugadores, umbral
    )
    bd.guardar_mapeo_jugadores(fuente, pareados_j, ahora())
    # Sin equipo emparejado no se puede ni intentar: ya se avisó por el equipo.
    jugadores_sin = [i for i, _, eq in candidatos if i not in pareados_j and eq]
    if jugadores_sin:
        log.warning(
            "%d jugadores de %s sin emparejar (añádelos a mapeo_manual.yaml): %s",
            len(jugadores_sin),
            fuente,
            _listar(jugadores_sin),
        )
    return len(equipos_sin) + len(jugadores_sin)
