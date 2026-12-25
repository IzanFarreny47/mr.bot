"""Variables del motor (plan C.1): de la BD a números por jugador.

`cargar_datos` es la única función que lee la BD; `calcular_features` es pura.
Regla de oro: solo se usa lo conocido a `fecha_corte` (sin mirar al futuro), para
que el backtesting no mienta. Unidades: puntos de Mister (SofaScore), dinero en euros
enteros, fracciones (0,05 = 5 %), probabilidades entre 0 y 1 y momentos en UTC.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import pairwise

from core.database import BaseDatos
from core.tiempo import dia_madrid
from logic.vueltas import jornada_de_sancion, partidos_de_sancion

_MINUTOS_PARTIDO = 90  # un partido completo; los "por 90" y el % de minutos lo usan
DIAS_HISTORIAL = 365  # historial de valor que se mira (el nombre de valor_max_365)
DIAS_JORNADA = 7  # una jornada a la semana: sitúa las que siguen a la próxima


@dataclass
class DatosMotor:
    """Lo que lee `cargar_datos`: listas de diccionarios (fáciles de montar a mano).

    - jugadores: jugador_id, nombre, posicion, equipo_id
    - jornadas: jornada_id, numero, inicio, fin (datetime UTC o None)
    - calendario: jornada_id, equipo_id, rival_id, inicio, local (bool o None)
    - puntos: jugador_id, jornada_id, numero, puntos, jugo, titular, lesionado,
      rival_id (una fila por jornada en que su equipo jugó)
    - estadisticas: jugador_id, jornada_id, rival_id, local, puntos, valor_inicio,
      minutos, nota, estadisticas (dict de SofaScore)
    - valores: jugador_id, fecha (date), valor
    - estados: jugador_id, fuente, fecha (date), estado, probabilidad, vuelta
    - alineaciones: jugador_id, fuente, fecha (date), rol, probabilidad
    - adelantados: (jornada_id, equipo_id) que ya han jugado su partido de una jornada
      sin acabar
    """

    jugadores: list[dict] = field(default_factory=list)
    jornadas: list[dict] = field(default_factory=list)
    calendario: list[dict] = field(default_factory=list)
    puntos: list[dict] = field(default_factory=list)
    estadisticas: list[dict] = field(default_factory=list)
    valores: list[dict] = field(default_factory=list)
    estados: list[dict] = field(default_factory=list)
    alineaciones: list[dict] = field(default_factory=list)
    adelantados: set[tuple[int, int]] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class PartidoFuturo:
    jornada_id: int
    numero: int | None
    rival_id: int
    local: bool | None  # None si aún no se sabe quién juega en casa
    inicio: datetime | None
    jugado: bool = False  # se adelantó y ya se jugó: no puede dar más puntos


@dataclass(frozen=True, slots=True)
class MediaPosicion:
    """Puntos por partido jugado de una posición (todos los partidos juntos)."""

    media: float
    desviacion: float | None  # None con menos de 2 partidos
    jugadores: int
    partidos: int


@dataclass(frozen=True, slots=True)
class FeaturesJugador:
    """Variables de un jugador. `None` (o dict vacío) = no hay datos para calcularla.

    Rendimiento: solo jornadas terminadas en que su EQUIPO jugó; si él no jugó cuenta
    0 puntos en las medias "por jornada". Puntos en puntos de Mister.
    """

    jugador_id: int
    nombre: str
    posicion: str
    equipo_id: int | None

    # Rendimiento
    jornadas_equipo: int = 0
    partidos: int = 0
    titularidades: int = 0
    media_jornada: float | None = None  # puntos por jornada del equipo
    media_partido: float | None = None  # puntos por partido jugado
    media_ult_n: dict[int, float] = field(default_factory=dict)  # n → media por jornada
    ewma: float | None = None  # sobre la secuencia por jornada, α = ewma_alpha
    desviacion: float | None = None  # por partido jugado (muestral); None con < 2
    tendencia: float | None = None  # puntos/jornada (mínimos cuadrados); None con < 3
    puntos_ultima: float | None = None  # 0 si no jugó la última jornada de su equipo
    jornada_ultima: int | None = None  # jornada_id de esa última jornada

    # Rol y minutos (ventana = max(features.ventanas) últimas jornadas del equipo)
    pct_jugo_ult: float | None = None  # fracción 0-1
    pct_titular_ult: float | None = None  # fracción 0-1
    minutos_media_ult: float | None = None  # no jugar = 0; sin estadística = se omite
    pct_minutos_ult: float | None = None  # minutos / 90, fracción
    puntos_por_90: float | None = None  # None con < 90 minutos
    nota_media: float | None = None  # SofaScore
    nota_ult: float | None = None  # media de las últimas notas (jornadas jugadas)
    media_local: float | None = None  # puntos por partido jugado en casa
    media_visitante: float | None = None
    estadisticas_por_90: dict[str, float] = field(default_factory=dict)
    jornadas_desde_lesion: int | None = None  # jornadas terminadas; None si nunca
    jornadas_lesionado: int = 0  # jornadas del equipo en que estuvo lesionado

    # Disponibilidad externa (futbolfantasy, etc.)
    estado_externo: str | None = None  # lesion | duda | disponible | sancion
    prob_disponible_externa: float | None = None  # tal cual la da la fuente, 0-1
    vuelta_externa: str | None = None
    desde_externa: str | None = None  # «Desde 21/12 (3 días)»
    # Sancionado: partidos que se pierde además del próximo de `proximos`.
    sancion_despues: int = 0
    rol_alineacion: str | None = None  # titular | suplente
    prob_titular_externa: float | None = None  # 0-1

    # Calendario
    proximos: tuple[PartidoFuturo, ...] = ()

    # Valor (euros; deltas absolutos en euros y relativos en fracción)
    valor: int | None = None
    delta_1d: int | None = None
    delta_3d: int | None = None
    delta_7d: int | None = None
    delta_pct_1d: float | None = None
    delta_pct_3d: float | None = None
    delta_pct_7d: float | None = None
    racha: int | None = None  # días seguidos subiendo (+) o bajando (-); 0 si estable
    volatilidad: float | None = None  # desv. típica de la variación diaria (fracción)
    valor_max_365: int | None = None
    valor_min_365: int | None = None
    dist_max: float | None = None  # fracción por debajo del máximo
    puntos_por_millon: float | None = None  # media_jornada / millones de valor
    valor_inicio_ultima: int | None = None  # valor al empezar su última jornada jugada


@dataclass(frozen=True, slots=True)
class Features:
    fecha_corte: datetime
    jugadores: dict[int, FeaturesJugador]
    medias_posicion: dict[str, MediaPosicion]
    # (rival_id, posición) → factor sobre la media de la posición (1 = rival medio,
    # > 1 concede más). Solo hay clave si hay partidos contra ese rival.
    fuerza_rival: dict[tuple[int, str], float]
    factor_local: dict[str, float]  # por posición; 1 = igual en casa que fuera
    # Día de los datos externos más recientes; None = no hay ninguno (fuente caída).
    fecha_datos_externos: date | None
    # Fin (efectivo: sin contar un partido aplazado) de la última jornada terminada a
    # `fecha_corte`, la de número más alto, y su jornada_id; None si no hay ninguna.
    ultima_jornada_fin: datetime | None = None
    ultima_jornada_id: int | None = None
    # Número de la jornada para la que se decide (`proxima_jornada`): con él se corta
    # el horizonte en el fin del ciclo, igual para todos los jugadores.
    proxima_numero: int | None = None
    # La jornada para la que se decide ya ha empezado (con su inicio efectivo): quien
    # cambia de dueño ahora no suma ni pierde sus puntos de esta jornada.
    jornada_en_curso: bool = False
    siguiente_inicio: datetime | None = None  # el de la primera sin empezar


# --- Carga ---------------------------------------------------------------------


# Con la fuente de lesiones caída más días que estos, vale más lo que diga Mister.
_DIAS_FUENTE_VIEJA = 2
# La lista de sancionados de hasta estos días antes de una jornada es la de esa jornada.
_DIAS_LISTA_VIGENTE = 3


def _estados(bd: BaseDatos, fecha_corte: datetime) -> list[dict]:
    externos = bd.estados_externos_en(fecha_corte)
    ultimo = max((e["fecha"] for e in externos), default=None)
    if ultimo is not None and (
        (dia_madrid(fecha_corte) - ultimo).days <= _DIAS_FUENTE_VIEJA
    ):
        return externos
    return bd.estados_catalogo_en(fecha_corte) or externos


def cargar_datos(
    bd: BaseDatos, fecha_corte: datetime, valores: list[dict] | None = None
) -> DatosMotor:
    """Lee de la BD lo conocido a `fecha_corte`. Única función con acceso a datos.
    `valores`: los de `BaseDatos.valores_hasta` ya leídos para otro corte cercano o
    posterior (son 190.000 filas): quien los usa solo mira los de hasta el suyo."""
    jornadas = bd.jornadas_todas()
    proxima = proxima_jornada(jornadas, fecha_corte)
    efectivas = fechas_efectivas(jornadas)
    return DatosMotor(
        jugadores=bd.jugadores_activos(),
        jornadas=jornadas,
        calendario=bd.calendario_todo(),
        puntos=bd.puntos_hasta(fecha_corte),
        estadisticas=bd.estadisticas_hasta(fecha_corte),
        valores=bd.valores_hasta(dia_madrid(fecha_corte), DIAS_HISTORIAL)
        if valores is None
        else valores,
        estados=_estados(bd, fecha_corte),
        # Solo las de la jornada para la que se decide (auditoría 2026-11-19, M1-7).
        alineaciones=bd.alineaciones_externas_en(
            fecha_corte, proxima["numero"] if proxima is not None else None
        ),
        # Los de la jornada en curso no: solo lo que se jugó antes de que empezara (la
        # 23, adelantada a diciembre para cuatro equipos, es del 7 de febrero).
        adelantados={
            (jornada_id, equipo_id)
            for (jornada_id, equipo_id), visto in bd.partidos_jugados_antes(
                fecha_corte
            ).items()
            if (inicio := efectivas[jornada_id][0]) is not None and visto < inicio
        },
    )


@dataclass(frozen=True, slots=True)
class JornadaProxima:
    jornada_id: int
    numero: int
    inicio: datetime | None


@dataclass(frozen=True, slots=True)
class DatosLiga:
    """Lo que se sabe de la liga y los rivales a `fecha_corte` (plan C.1.6, M5).

    - managers: id, nombre, es_yo (solo los activos, yo incluido)
    - eventos: evento_id, jugador_id, fecha (datetime UTC), tipo, comprador_id,
      vendedor_id, precio
    - resultados: jornada_id, manager_id, puntos, cobro, fin (datetime UTC)
    - plantillas_rivales: manager_id → posiciones de los jugadores de su última
      plantilla leída (sin clave = plantilla desconocida)
    - puntos: manager_id → puntos totales en la última clasificación (activos)
    - jugadores_rivales: manager_id → jugadores de su última plantilla leída, cada uno
      con jugador_id, posicion, protegido_hasta (datetime UTC), valor, clausula,
      clausula_floor, clausula_multiplicador, clausula_paso y escudo (None = lectura
      anterior a la migración 6)
    """

    managers: tuple[dict, ...] = ()
    eventos: tuple[dict, ...] = ()
    resultados: tuple[dict, ...] = ()
    plantillas_rivales: dict[int, tuple[str, ...]] = field(default_factory=dict)
    puntos: dict[int, int] = field(default_factory=dict)
    jugadores_rivales: dict[int, tuple[dict, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Situacion:
    """Mi situación en la liga a `fecha_corte` (plan C.1.7). `None` / vacío = no hay
    datos. Dinero en euros; `mercado` son ofertas abiertas con jugador_id,
    precio_salida, valor, vendedor_id y fecha_cierre."""

    fecha_corte: datetime
    mi_id: int | None = None
    mis_jugadores: tuple[int, ...] = ()
    saldo: int | None = None
    saldo_futuro: int | None = None  # tras resolverse las pujas y ventas pendientes
    mercado: tuple[dict, ...] = ()
    mis_puntos: int | None = None
    puntos_lider: int | None = None  # el líder entre los managers activos
    # Lo que me saca el líder o, en negativo, lo que saco yo al segundo. Con una jornada
    # a medias, antes de ella: los puntos provisionales dependen de qué equipos han
    # jugado ya, no de cómo va la liga.
    distancia_cabeza: int | None = None
    proxima_jornada: JornadaProxima | None = None
    # Inicio de la próxima jornada (o la que está en curso) y de las siguientes, los
    # conocidos y en orden: el calendario real, con jornadas entre semana y parones.
    inicios_jornadas: tuple[datetime, ...] = ()
    datos_leidos_en: datetime | None = None  # la más antigua de plantilla y mercado
    liga: DatosLiga = field(default_factory=DatosLiga)
    # Ofertas directas pendientes por jugadores míos: oferta_id, jugador_id,
    # ofertante_id, importe, tipo, dias_cesion, trueque (ids), publica, caduca,
    # vista_en.
    ofertas_recibidas: tuple[dict, ...] = ()
    # Mi plantilla con sus cláusulas: jugador_id, valor, clausula, clausula_floor,
    # clausula_multiplicador, clausula_paso, escudo (None = lectura antigua) y
    # protegido_hasta (datetime UTC).
    mis_clausulas: tuple[dict, ...] = ()


def _distancia_cabeza(activos: list[dict]) -> int | None:
    mios = next((m["puntos_totales"] for m in activos if m["es_yo"]), None)
    mejor = max((m["puntos_totales"] for m in activos if not m["es_yo"]), default=None)
    return mejor - mios if mejor is not None and mios is not None else None


def cargar_situacion(bd: BaseDatos, fecha_corte: datetime) -> Situacion:
    """Lee de la BD mi situación conocida a `fecha_corte`."""
    mi_id = bd.mi_id()
    plantilla = bd.plantilla_hasta(mi_id, fecha_corte) if mi_id is not None else None
    saldo = bd.saldo_hasta(mi_id, fecha_corte) if mi_id is not None else None
    mercado = bd.mercado_hasta(fecha_corte)

    activos = [m for m in bd.clasificacion_hasta(fecha_corte) if m["activo"]]
    mis_puntos = next((m["puntos_totales"] for m in activos if m["es_yo"]), None)
    jornadas = bd.jornadas_todas()
    proxima = proxima_jornada(jornadas, fecha_corte)
    efectivas = fechas_efectivas(jornadas)
    empieza = efectivas[proxima["jornada_id"]][0] if proxima else None
    antes_de_empezar = (
        [m for m in bd.clasificacion_hasta(empieza) if m["activo"]]
        if empieza is not None and empieza <= fecha_corte
        else []
    )
    lecturas = [m["leido_en"] for m in mercado]
    if plantilla is not None:
        lecturas.append(plantilla["leido_en"])
    rivales = bd.plantillas_rivales_hasta(fecha_corte)
    return Situacion(
        fecha_corte=fecha_corte,
        mi_id=mi_id,
        mis_jugadores=tuple(plantilla["jugadores"]) if plantilla else (),
        saldo=saldo["saldo"] if saldo else None,
        saldo_futuro=saldo["saldo_futuro"] if saldo else None,
        mercado=tuple(mercado),
        mis_puntos=mis_puntos,
        puntos_lider=max((m["puntos_totales"] for m in activos), default=None),
        distancia_cabeza=_distancia_cabeza(antes_de_empezar or activos),
        # Con el inicio efectivo: un partido adelantado no hace "empezada" a la
        # jornada semanas antes (bloqueo de cláusulas, mercados que quedan...).
        proxima_jornada=JornadaProxima(
            proxima["jornada_id"],
            proxima["numero"],
            efectivas[proxima["jornada_id"]][0] or proxima["inicio"],
        )
        if proxima
        else None,
        # Solo las que aún no han empezado: un aplazado no cuela un inicio pasado.
        inicios_jornadas=tuple(
            sorted(
                efectivas[j["jornada_id"]][0]
                for j in jornadas
                if j["numero"] is not None
                and efectivas[j["jornada_id"]][0] is not None
                and efectivas[j["jornada_id"]][0] > fecha_corte
            )
        ),
        # La más antigua: un mercado reciente no debe tapar una plantilla vieja.
        datos_leidos_en=min(lecturas, default=None),
        liga=DatosLiga(
            managers=tuple(bd.managers_activos()),
            eventos=tuple(bd.eventos_hasta(fecha_corte)),
            resultados=tuple(bd.resultados_jornada_hasta(fecha_corte)),
            plantillas_rivales={
                manager: tuple(j["posicion"] for j in jugadores if j["posicion"])
                for manager, jugadores in rivales.items()
            },
            puntos={m["manager_id"]: m["puntos_totales"] for m in activos},
            jugadores_rivales={
                manager: tuple(jugadores) for manager, jugadores in rivales.items()
            },
        ),
        ofertas_recibidas=tuple(bd.ofertas_pendientes_hasta(fecha_corte)),
        mis_clausulas=tuple(plantilla["detalle"]) if plantilla else (),
    )


# --- Utilidades ----------------------------------------------------------------


def _media(xs: list[float]) -> float | None:
    return statistics.fmean(xs) if xs else None


def _desviacion(xs: list[float]) -> float | None:
    return statistics.stdev(xs) if len(xs) >= 2 else None


def _pendiente(ys: list[float]) -> float | None:
    """Pendiente de la recta de mínimos cuadrados de `ys` contra 0, 1, 2..."""
    n = len(ys)
    if n < 3:
        return None
    mx = (n - 1) / 2
    my = sum(ys) / n
    sxx = sum((i - mx) ** 2 for i in range(n))
    return sum((i - mx) * (y - my) for i, y in enumerate(ys)) / sxx


def _por_jugador(filas: Iterable[dict]) -> dict[int, list[dict]]:
    grupos: dict[int, list[dict]] = defaultdict(list)
    for fila in filas:
        grupos[fila["jugador_id"]].append(fila)
    return grupos


def _series_de_valor(
    valores: list[dict], dia: date
) -> dict[int, list[tuple[date, int]]]:
    """(día, valor) de cada jugador en el último año hasta `dia`, por orden."""
    desde = dia - timedelta(days=DIAS_HISTORIAL)
    series: dict[int, list[tuple[date, int]]] = defaultdict(list)
    for v in valores:
        if desde < v["fecha"] <= dia:
            series[v["jugador_id"]].append((v["fecha"], v["valor"]))
    for serie in series.values():
        serie.sort()  # ya vienen en orden de la BD: no cuesta nada
    return series


def _ultimo_dia_por_fuente(filas: list[dict], dia: date) -> list[dict]:
    """Filas del último día <= `dia` de cada fuente."""
    ultimo: dict[str, date] = {}
    for f in filas:
        if f["fecha"] <= dia and f["fecha"] > ultimo.get(f["fuente"], date.min):
            ultimo[f["fuente"]] = f["fecha"]
    return [f for f in filas if ultimo.get(f["fuente"]) == f["fecha"]]


# --- Contexto: posiciones, rivales y campo --------------------------------------


def medias_por_posicion(
    puntos: list[dict], jugadores: list[dict], min_partidos: int
) -> dict[str, MediaPosicion]:
    """Media y desviación de puntos por partido de cada posición, con los jugadores
    que tienen al menos `min_partidos` partidos jugados."""
    posicion = {j["jugador_id"]: j["posicion"] for j in jugadores}
    partidos = defaultdict(list)
    for jid, filas in _por_jugador(puntos).items():
        if jid in posicion:
            partidos[jid] = [f["puntos"] for f in filas if f["jugo"]]
    por_posicion: dict[str, list[float]] = defaultdict(list)
    jugadores_por_posicion: dict[str, int] = defaultdict(int)
    for jid, pts in partidos.items():
        if len(pts) >= min_partidos and pts:
            por_posicion[posicion[jid]].extend(pts)
            jugadores_por_posicion[posicion[jid]] += 1
    return {
        pos: MediaPosicion(
            media=statistics.fmean(pts),
            desviacion=_desviacion(pts),
            jugadores=jugadores_por_posicion[pos],
            partidos=len(pts),
        )
        for pos, pts in por_posicion.items()
    }


def fuerza_rivales(
    puntos: list[dict],
    jugadores: list[dict],
    medias: dict[str, MediaPosicion],
    suavizado: int,
) -> dict[tuple[int, str], float]:
    """Cuánto puntúa una posición contra cada rival, relativo a su media.

    `(suma + k·media_pos) / (n + k)` con k partidos ficticios (`suavizado`) con la
    media de la posición, dividido por esa media: con pocos partidos el factor se
    queda cerca de 1. Posiciones sin media (o con media 0) no se incluyen.
    """
    posicion = {j["jugador_id"]: j["posicion"] for j in jugadores}
    suma: dict[tuple[int, str], float] = defaultdict(float)
    cuenta: dict[tuple[int, str], int] = defaultdict(int)
    for f in puntos:
        pos = posicion.get(f["jugador_id"])
        if f["jugo"] and f["rival_id"] is not None and pos in medias:
            suma[(f["rival_id"], pos)] += f["puntos"]
            cuenta[(f["rival_id"], pos)] += 1
    factores = {}
    for (rival, pos), n in cuenta.items():
        media = medias[pos].media
        if media == 0:
            continue
        factores[(rival, pos)] = (
            (suma[(rival, pos)] + suavizado * media) / (n + suavizado) / media
        )
    return factores


def factor_local(
    estadisticas: list[dict], jugadores: list[dict], suavizado: float = 0
) -> dict[str, float]:
    """Por posición: media por partido en casa / media global. 1,0 sin datos.
    `suavizado`: partidos en casa "ficticios" con la media; quien no baja las
    estadísticas tiene un puñado, y con dos delanteros el factor salía 1,7."""
    posicion = {j["jugador_id"]: j["posicion"] for j in jugadores}
    todos: dict[str, list[float]] = defaultdict(list)
    en_casa: dict[str, list[float]] = defaultdict(list)
    for f in estadisticas:
        pos = posicion.get(f["jugador_id"])
        if pos is None or f["puntos"] is None:
            continue
        todos[pos].append(f["puntos"])
        if f["local"]:
            en_casa[pos].append(f["puntos"])
    factores = {}
    for pos, pts in todos.items():
        media = statistics.fmean(pts)
        casa = en_casa[pos]
        if not casa or not media:
            factores[pos] = 1.0
            continue
        suavizada = (sum(casa) + suavizado * media) / (len(casa) + suavizado)
        factores[pos] = suavizada / media
    return factores


# --- Variables por jugador -------------------------------------------------------


def _rendimiento(
    filas: list[dict], alpha: float, ventanas: tuple[int, ...]
) -> dict[str, object]:
    if not filas:
        return {}
    secuencia = [(f["puntos"] or 0) if f["jugo"] else 0 for f in filas]
    jugados = [f["puntos"] or 0 for f in filas if f["jugo"]]
    ewma = float(secuencia[0])
    for x in secuencia[1:]:
        ewma = alpha * x + (1 - alpha) * ewma
    ultimas = filas[-max(ventanas) :]
    return {
        "jornadas_equipo": len(filas),
        "partidos": len(jugados),
        "titularidades": sum(f["titular"] and f["jugo"] for f in filas),
        "media_jornada": statistics.fmean(secuencia),
        "media_partido": _media(jugados),
        "media_ult_n": {n: statistics.fmean(secuencia[-n:]) for n in ventanas},
        "ewma": ewma,
        "desviacion": _desviacion(jugados),
        "tendencia": _pendiente(secuencia[-max(ventanas) :]),
        "puntos_ultima": secuencia[-1],
        "jornada_ultima": filas[-1]["jornada_id"],
        "pct_jugo_ult": statistics.fmean(f["jugo"] for f in ultimas),
        "pct_titular_ult": statistics.fmean(
            f["titular"] and f["jugo"] for f in ultimas
        ),
    }


def _minutos(
    filas: list[dict], stats: list[dict], ventana: int, cfg: dict
) -> dict[str, object]:
    """Minutos medios de las últimas jornadas del equipo: no jugar = 0; si jugó pero
    no hay estadística (sin bajar), los típicos de un titular o de un suplente. Antes
    esa jornada se omitía y quien jugaba siempre parecía jugar poco: solo quedaban los
    ceros (2026-12-24). Sin ninguna estadística no se dice nada:
    sería repetir las titularidades."""
    por_jornada = {e["jornada_id"]: e["minutos"] for e in stats}
    ultimas = filas[-ventana:]
    if not any(f["jornada_id"] in por_jornada for f in ultimas):
        return {}
    minutos = []
    for f in ultimas:
        if not f["jugo"]:
            minutos.append(0)
        elif f["jornada_id"] in por_jornada:
            minutos.append(por_jornada[f["jornada_id"]] or 0)
        else:
            minutos.append(
                cfg["minutos_titular"] if f["titular"] else cfg["minutos_suplente"]
            )
    media = statistics.fmean(minutos)
    return {"minutos_media_ult": media, "pct_minutos_ult": media / _MINUTOS_PARTIDO}


def _estadisticas(
    stats: list[dict], claves: list[str], ventana: int
) -> dict[str, object]:
    if not stats:
        return {}
    con_nota = [e["nota"] for e in stats if e["nota"] is not None]
    local = [e["puntos"] for e in stats if e["puntos"] is not None and e["local"]]
    fuera = [
        e["puntos"] for e in stats if e["puntos"] is not None and e["local"] is False
    ]
    minutos = sum(e["minutos"] or 0 for e in stats)
    resultado: dict[str, object] = {
        "nota_media": _media(con_nota),
        "nota_ult": _media(con_nota[-ventana:]),
        "media_local": _media(local),
        "media_visitante": _media(fuera),
        "valor_inicio_ultima": stats[-1]["valor_inicio"],
    }
    if minutos >= _MINUTOS_PARTIDO:
        puntos = sum(e["puntos"] for e in stats if e["puntos"] is not None)
        resultado["puntos_por_90"] = puntos / minutos * _MINUTOS_PARTIDO
        resultado["estadisticas_por_90"] = {
            clave: sum(e["estadisticas"].get(clave, 0) for e in stats)
            / minutos
            * _MINUTOS_PARTIDO
            for clave in claves
        }
    return resultado


DIAS_HUECO_MAX = 7  # con un hueco más largo no se estiman los cambios de 1 y 3 días


def _ritmo_diario(por_dia: dict[date, int], ultima: date, valor: int) -> float | None:
    """Cambio medio por día desde el último día con dato de la semana anterior."""
    for hueco in range(1, DIAS_HUECO_MAX + 1):
        base = por_dia.get(ultima - timedelta(days=hueco))
        if base is not None:
            return (valor / base) ** (1 / hueco) - 1 if base > 0 else None
    return None


def _valor(serie: list[tuple[date, int]], dias_volatilidad: int) -> dict[str, object]:
    """Variables de valor de una serie (fecha, valor) ordenada y ya acotada. Los
    deltas comparan con el valor de exactamente k días antes de la última fecha. Si
    falta ese día (el equipo estaba apagado), los de 1 y 3 días se estiman con el
    último día con dato de la semana: su cambio medio por día, escalado a k días
    (antes quedaban en None y el modelo los tomaba como 0: con un hueco, a 1 día
    acertaba la dirección como "no cambia", auditoría 2026-11-19, M3-2). El de 7
    días, sin estimar (sin él no hay inercia que medir)."""
    if not serie:
        return {}
    ultima, valor = serie[-1]
    por_dia = dict(serie)
    resultado: dict[str, object] = {"valor": valor}
    for k in (1, 3, 7):
        base = por_dia.get(ultima - timedelta(days=k))
        if base is not None:
            resultado[f"delta_{k}d"] = valor - base
            if base > 0:
                resultado[f"delta_pct_{k}d"] = (valor - base) / base
        elif k in (1, 3):
            ritmo = _ritmo_diario(por_dia, ultima, valor)
            if ritmo is not None:
                resultado[f"delta_pct_{k}d"] = (1 + ritmo) ** k - 1
                resultado[f"delta_{k}d"] = round(valor * resultado[f"delta_pct_{k}d"])

    # De la última hacia atrás: la racha se corta si falta un día, no cambia o cambia de
    # signo, y la volatilidad solo mira los últimos días (no el año entero).
    racha = 0
    for (b_fecha, b), (a_fecha, a) in pairwise(reversed(serie)):
        signo = (b > a) - (b < a)
        if b_fecha - a_fecha != timedelta(days=1) or signo == 0 or racha * signo < 0:
            break
        racha += signo
    resultado["racha"] = racha
    desde = ultima - timedelta(days=dias_volatilidad)
    recientes = [
        b / a - 1 if a else 0.0
        for (a_fecha, a), (b_fecha, b) in pairwise(serie[-(dias_volatilidad + 1) :])
        if b_fecha > desde and b_fecha - a_fecha == timedelta(days=1)
    ]
    resultado["volatilidad"] = _desviacion(recientes)

    valores = [v for _, v in serie]
    maximo, minimo = max(valores), min(valores)
    resultado["valor_max_365"] = maximo
    resultado["valor_min_365"] = minimo
    if maximo > 0:
        resultado["dist_max"] = (maximo - valor) / maximo
    return resultado


def _externos(estado: dict | None, alineacion: dict | None) -> dict[str, object]:
    resultado: dict[str, object] = {}
    if estado:
        resultado["estado_externo"] = estado["estado"]
        resultado["prob_disponible_externa"] = estado["probabilidad"]
        resultado["vuelta_externa"] = estado["vuelta"]
        resultado["desde_externa"] = estado.get("desde")
    if alineacion:
        resultado["rol_alineacion"] = alineacion["rol"]
        resultado["prob_titular_externa"] = alineacion["probabilidad"]
    return resultado


def _sancion_despues(
    estado: dict, empezada_el: date | None, proxima: int | None = None
) -> int:
    """Los partidos que se pierde después del próximo (`proxima`, su número). Con la
    jornada en curso (`empezada_el`), la fuente ya da las sanciones de la siguiente: por
    tarjetas lo dice ella; en las demás, si no salía en la lista de justo antes de
    empezar."""
    jornada = jornada_de_sancion(estado.get("detalle"))
    if jornada is not None and proxima is not None:
        return int(jornada > proxima)
    partidos = partidos_de_sancion(estado.get("detalle"))
    visto, sin_ella = estado.get("visto_desde"), estado.get("sin_ella")
    if empezada_el is None or visto is None or sin_ella is None:
        return partidos
    justo_antes = empezada_el - timedelta(days=_DIAS_LISTA_VIGENTE)
    return partidos + (visto > empezada_el and sin_ella >= justo_antes)


def _primero_por_jugador(filas: list[dict]) -> dict[int, dict]:
    """Si hay varias fuentes para un jugador, gana la primera (por orden de fuente)."""
    elegidas: dict[int, dict] = {}
    for f in sorted(filas, key=lambda f: f["fuente"]):
        elegidas.setdefault(f["jugador_id"], f)
    return elegidas


def completar_locales(calendario: list[dict], estadisticas: list[dict]) -> list[dict]:
    """El calendario con quién juega en casa en la segunda vuelta, que Mister aún no
    dice: al revés que en la ida, si se sabe por el calendario o por las estadísticas de
    alguien que la jugó."""
    equipos = {(c["jornada_id"], c["rival_id"]): c["equipo_id"] for c in calendario}
    en_casa: dict[tuple[int, int], tuple[int, bool]] = {}
    for c in calendario:
        if c["local"] is not None:
            clave = (c["equipo_id"], c["rival_id"])
            en_casa[clave] = (c["jornada_id"], bool(c["local"]))
    for e in estadisticas:
        equipo = equipos.get((e["jornada_id"], e["rival_id"]))
        if equipo is not None and e.get("local") is not None:
            clave = (equipo, e["rival_id"])
            en_casa.setdefault(clave, (e["jornada_id"], bool(e["local"])))
            contraria = (e["rival_id"], equipo)
            en_casa.setdefault(contraria, (e["jornada_id"], not e["local"]))
    completo = []
    for c in calendario:
        ida = en_casa.get((c["equipo_id"], c["rival_id"]))
        if c["local"] is None and ida is not None:
            # La misma jornada (la ida ya jugada, sin local en el calendario) o la otra.
            local = ida[1] if ida[0] == c["jornada_id"] else not ida[1]
            c = {**c, "local": local}
        completo.append(c)
    return completo


def _proximos(
    calendario: list[dict],
    futuras: dict[int, dict],
    horizonte: int,
    adelantados: set[tuple[int, int]],
    efectivas: dict[int, tuple[datetime | None, datetime | None]],
) -> dict[int, tuple[PartidoFuturo, ...]]:
    """Los próximos partidos de cada equipo, uno por jornada. El que ya se jugó se
    deja en su sitio, marcado: si se quitara, los siguientes pasarían a la jornada
    anterior y se compararían con los de otra. El calendario da a todos la fecha del
    primero: en la 23, adelantada para cuatro equipos, la buena es la efectiva."""
    por_equipo: dict[int, list[PartidoFuturo]] = defaultdict(list)
    # Por número de jornada (el orden en que se juegan), no por id.
    ordenado = sorted(
        (c for c in calendario if c["jornada_id"] in futuras),
        key=lambda c: (
            futuras[c["jornada_id"]]["numero"] is None,
            futuras[c["jornada_id"]]["numero"] or 0,
            c["jornada_id"],
        ),
    )
    for c in ordenado:
        jornada = futuras.get(c["jornada_id"])
        if jornada is not None:
            jugado = (c["jornada_id"], c["equipo_id"]) in adelantados
            inicio, efectivo = c["inicio"], efectivas.get(c["jornada_id"])
            if not jugado and inicio and efectivo and efectivo[0]:
                inicio = max(inicio, efectivo[0])
            por_equipo[c["equipo_id"]].append(
                PartidoFuturo(
                    jornada_id=c["jornada_id"],
                    numero=jornada["numero"],
                    rival_id=c["rival_id"],
                    local=c["local"],
                    inicio=inicio,
                    jugado=jugado,
                )
            )
    return {e: tuple(p[:horizonte]) for e, p in por_equipo.items()}


# --- Cálculo ---------------------------------------------------------------------


def calcular_features(
    datos: DatosMotor, config: dict, fecha_corte: datetime
) -> Features:
    """Variables de todos los jugadores a `fecha_corte`. Pura: ignora lo posterior
    al corte aunque `datos` lo traiga (así un backtest puede cargar una vez)."""
    cfg = config["features"]
    ventanas = tuple(sorted(cfg["ventanas"]))
    ventana = max(ventanas)
    dia = dia_madrid(fecha_corte)

    terminadas = {
        j["jornada_id"]
        for j in datos.jornadas
        if j["fin"] is not None and j["fin"] <= fecha_corte
    }
    futuras = {
        j["jornada_id"]: j
        for j in datos.jornadas
        if j["fin"] is not None and j["fin"] > fecha_corte
    }
    puntos = sorted(
        (p for p in datos.puntos if p["jornada_id"] in terminadas),
        key=lambda p: p["jornada_id"],
    )
    estadisticas = sorted(
        (e for e in datos.estadisticas if e["jornada_id"] in terminadas),
        key=lambda e: e["jornada_id"],
    )
    series = _series_de_valor(datos.valores, dia)
    estados = _ultimo_dia_por_fuente(datos.estados, dia)
    alineaciones = _ultimo_dia_por_fuente(datos.alineaciones, dia)

    puntos_de = _por_jugador(puntos)
    stats_de = _por_jugador(estadisticas)
    estado_de = _primero_por_jugador(estados)
    alineacion_de = _primero_por_jugador(alineaciones)
    # Los próximos partidos empiezan en la jornada para la que se decide: una jornada
    # vieja con un partido aplazado (la 8 hasta el 9-dic) se colaba como la primera
    # y el once y el capitán se calculaban con su rival (auditoría 2026-11-19, U1).
    proxima = proxima_jornada(datos.jornadas, fecha_corte)
    efectivas = fechas_efectivas(datos.jornadas)
    if proxima is not None:
        futuras = {
            jid: j
            for jid, j in futuras.items()
            if j["numero"] is None or j["numero"] >= proxima["numero"]
        }
    proximos = _proximos(
        completar_locales(datos.calendario, estadisticas),
        futuras,
        horizonte_maximo(config),
        datos.adelantados,
        efectivas,
    )
    inicio = efectivas[proxima["jornada_id"]][0] if proxima is not None else None
    en_curso = inicio is not None and inicio < fecha_corte
    empezada_el = dia_madrid(inicio) if en_curso else None

    ultima_terminada = sorted(terminadas)

    medias = medias_por_posicion(
        puntos, datos.jugadores, cfg["min_partidos_media_posicion"]
    )
    jugadores: dict[int, FeaturesJugador] = {}
    for j in datos.jugadores:
        jid = j["jugador_id"]
        filas = puntos_de.get(jid, [])
        stats = stats_de.get(jid, [])
        variables: dict[str, object] = {}
        variables |= _rendimiento(filas, config["ewma_alpha"], ventanas)
        variables |= _minutos(filas, stats, ventana, config["disponibilidad"])
        variables |= _estadisticas(stats, cfg["estadisticas"], ventana)
        variables |= _valor(series.get(jid, []), cfg["dias_volatilidad"])
        variables |= _externos(estado_de.get(jid), alineacion_de.get(jid))
        if variables.get("estado_externo") == "sancion":
            variables["sancion_despues"] = _sancion_despues(
                estado_de[jid], empezada_el, proxima["numero"] if proxima else None
            )
        lesiones = [f["jornada_id"] for f in filas if f["lesionado"]]
        if lesiones:
            variables["jornadas_lesionado"] = len(lesiones)
            variables["jornadas_desde_lesion"] = sum(
                1 for i in ultima_terminada if i > lesiones[-1]
            )
        media = variables.get("media_jornada")
        valor = variables.get("valor")
        if media is not None and valor:
            variables["puntos_por_millon"] = media / (valor / 1_000_000)
        jugadores[jid] = FeaturesJugador(
            jugador_id=jid,
            nombre=j["nombre"],
            posicion=j["posicion"],
            equipo_id=j["equipo_id"],
            proximos=proximos.get(j["equipo_id"], ()),
            **variables,
        )

    # El estado de Mister es una reserva: no tapa que la fuente lleve días sin datos.
    fechas_externas = [
        f["fecha"] for f in estados + alineaciones if f["fuente"] != "mister"
    ]
    # Por la fecha efectiva: el partido aplazado de la 8 se jugó dos días después de
    # acabar la 15. No por el número: la 1 de una temporada va después de la 38.
    ultima = max(
        (j for j in datos.jornadas if j["jornada_id"] in terminadas),
        key=lambda j: (efectivas[j["jornada_id"]][1] or j["fin"], j["jornada_id"]),
        default=None,
    )
    return Features(
        fecha_corte=fecha_corte,
        jugadores=jugadores,
        medias_posicion=medias,
        fuerza_rival=fuerza_rivales(
            puntos, datos.jugadores, medias, cfg["suavizado_rival"]
        ),
        factor_local=factor_local(
            estadisticas, datos.jugadores, cfg["suavizado_local"]
        ),
        fecha_datos_externos=max(fechas_externas, default=None),
        proxima_numero=proxima["numero"] if proxima is not None else None,
        jornada_en_curso=en_curso,
        siguiente_inicio=min(
            (i for i, _ in efectivas.values() if i is not None and i > fecha_corte),
            default=None,
        ),
        ultima_jornada_fin=min(
            ultima["fin"],
            efectivas[ultima["jornada_id"]][1] or ultima["fin"],
        )
        if ultima is not None
        else None,
        ultima_jornada_id=ultima["jornada_id"] if ultima is not None else None,
    )


def horizonte_maximo(config: dict) -> int:
    """Hasta qué jornada se predicen los puntos: la más lejana que mira alguna decisión
    (la prima de una cláusula se amortiza en más jornadas que una puja)."""
    ataque = config.get("clausulas", {}).get("horizonte_ataque", 0)
    return max(config["horizonte_jornadas"], ataque)


def fin_de_ciclo(config: dict, jornada_proxima: int) -> int:
    """Última jornada del ciclo en curso: `liga.fin_ciclo` mientras no se haya pasado
    (null o pasado: la última de la temporada). El ciclo lo deciden los managers de
    cada liga (p. ej. reiniciar a mitad de temporada), no Mister."""
    liga = config["liga"]
    fin = liga.get("fin_ciclo")
    if fin is not None and jornada_proxima is not None and jornada_proxima <= fin:
        return fin
    return liga["jornadas_temporada"]


# Una jornada de LaLiga se juega en un fin de semana largo. Si sus fechas abarcan más,
# es porque tiene un partido suelto (aplazado semanas después o adelantado semanas
# antes); si empieza y acaba a la vez, son fechas provisionales de Mister.
_DURACION_MAXIMA = timedelta(days=6)
_DURACION_TIPICA = timedelta(days=3)


def fechas_efectivas(
    jornadas: list[dict],
) -> dict[int, tuple[datetime | None, datetime | None]]:
    """(inicio, fin) de cada jornada (`jornada_id`) en que se juega la mayoría de sus
    partidos. Un partido aplazado (la 8 acababa el 9-dic) o adelantado (la 23 empezaba
    el 2-dic y acababa el 7-feb) no estira la jornada: se mira con las vecinas si el
    partido suelto es el del principio o el del final. Con inicio = fin (fechas
    provisionales), un fin de semana normal desde el inicio."""

    def estirada(j: dict) -> bool:
        return (
            j["inicio"] is not None
            and j["fin"] is not None
            and j["fin"] - j["inicio"] > _DURACION_MAXIMA
        )

    # Primero las normales (y las provisionales): sus fechas son de fiar y sirven de
    # referencia a las estiradas, que se miran contra ellas (no contra las fechas en
    # bruto de una vecina que también puede estar estirada).
    efectivas: dict[int, tuple[datetime | None, datetime | None]] = {}
    for j in jornadas:
        inicio, fin = j["inicio"], j["fin"]
        if not estirada(j):
            if inicio is not None and fin is not None and fin <= inicio:
                fin = inicio + _DURACION_TIPICA
            efectivas[j["jornada_id"]] = (inicio, fin)
    inicio_de = {
        j["numero"]: efectivas[j["jornada_id"]][0]
        for j in jornadas
        if j["numero"] is not None
        and j["jornada_id"] in efectivas
        and efectivas[j["jornada_id"]][0] is not None
    }
    # Por orden de número: cada una resuelta sirve de referencia a la siguiente (una
    # jornada con un aplazado seguida de otra con un adelantado).
    for j in sorted(
        (j for j in jornadas if estirada(j)),
        key=lambda j: (j["numero"] is None, j["numero"] or 0),
    ):
        inicio, fin = j["inicio"], j["fin"]
        antes = inicio_de.get(j["numero"] - 1) if j["numero"] is not None else None
        despues = inicio_de.get(j["numero"] + 1) if j["numero"] is not None else None
        en_su_sitio = (antes is None or antes < inicio) and (
            despues is None or inicio < despues
        )
        if en_su_sitio:  # el suelto es el del final (aplazado)
            efectivas[j["jornada_id"]] = (inicio, inicio + _DURACION_TIPICA)
        else:  # el suelto es el del principio (adelantado)
            # El primer partido de verdad, si ya se sabe; si no, un fin de semana.
            suyos = [
                p for p in j.get("partidos", ()) if fin - _DURACION_MAXIMA <= p <= fin
            ]
            efectivas[j["jornada_id"]] = (
                min(suyos, default=fin - _DURACION_TIPICA),
                fin,
            )
        if j["numero"] is not None:
            inicio_de[j["numero"]] = efectivas[j["jornada_id"]][0]
    return efectivas


def proxima_jornada(jornadas: list[dict], fecha_corte: datetime) -> dict | None:
    """La jornada para la que se decide: la que se está jugando (con sus fechas
    efectivas: un partido aplazado o adelantado no cuenta) o, si no, la siguiente en
    empezar. Antes, con las fechas de Mister, la 23 (un partido adelantado al 2-dic)
    pasaba por delante de la 15 y la 15 no llegaba a ser nunca la próxima (auditoría
    2026-11-19, U2). Si la siguiente aún no tiene fecha de inicio, la de número más
    bajo tras la última empezada."""
    efectivas = fechas_efectivas(jornadas)
    con_fechas = [
        (j, *efectivas[j["jornada_id"]])
        for j in jornadas
        if j["numero"] is not None and j["inicio"] is not None
    ]
    en_curso = [
        j
        for j, inicio, fin in con_fechas
        if inicio <= fecha_corte and (fin is None or fin > fecha_corte)
    ]
    if en_curso:
        return max(en_curso, key=lambda j: j["numero"])
    siguientes = [(inicio, j) for j, inicio, _ in con_fechas if inicio > fecha_corte]
    if siguientes:
        return min(siguientes, key=lambda par: (par[0], par[1]["numero"]))[1]
    empezadas = [j["numero"] for j, inicio, _ in con_fechas if inicio <= fecha_corte]
    desde = max(empezadas, default=0)
    sin_fecha = [
        j
        for j in jornadas
        if j["numero"] is not None
        and j["inicio"] is None
        and j["numero"] > desde
        and (j["fin"] is None or j["fin"] > fecha_corte)
    ]
    return min(sin_fecha, key=lambda j: j["numero"], default=None)
