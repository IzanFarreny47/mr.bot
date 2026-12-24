"""D4: cláusulas (plan C.4). Pura.

Fórmula exacta (confirmada en la Fase 1): `cláusula = floor × mult[paso]`; cada paso
cuesta `liga.clausula_coste_paso` × floor. El bot solo recomienda: clausular y subir
cláusulas las hace el usuario.

Defensa: probabilidad diaria de que me roben a cada jugador (tasa de clausulazos de la
liga × sigmoide del atractivo de su cláusula). Como a un manager solo le pueden hacer
`liga.clausulazos_recibidos_max_dia` clausulazos al día, la probabilidad total se
reparte entre mis jugadores vulnerables. Blindar compensa si el ahorro de pérdida
esperada en `clausulas.dias_horizonte` días supera el coste de los pasos.

Ataque: jugadores de rivales sin protección ni escudo cuyo valor para mí supera la
cláusula más el blindaje que habría que pagar después para no perderlos.

Bloqueo: en las `liga.clausulas_bloqueo_horas` horas antes del primer partido de una
jornada nadie puede clausular (ni a mí ni yo). Esas horas no cuentan como riesgo; dentro
de ellas no se recomienda clausular, y si empiezan antes de un día, el clausulazo
recomendado lleva la hora límite. Con la jornada ya empezada sí se puede, pero el
jugador no puntúa para mí hasta la siguiente.

Limitaciones: el valor de un jugador para un rival cualquiera es una aproximación
(valor de mercado más sus puntos esperados × `dinero_por_punto`); cada jugador a
clausular se valora contra mi plantilla actual, no con los demás ya fichados.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import combinations
from typing import TYPE_CHECKING

from core.tiempo import dia_madrid
from logic.features import DIAS_JORNADA, Features, Situacion, horizonte_maximo
from logic.formato import coma, hora_madrid, millones, pct
from logic.optimizer import multiplicador_capitan
from logic.rivals import ModeloRivales, es_rival_directo
from logic.tipos import Factor, Recomendacion, principales
from logic.valuation import (
    PerfilJugador,
    PrecioPunto,
    cambio_esperado,
    ep_horizonte,
    valor_para_mi,
)

if TYPE_CHECKING:
    from logic.plan import PlanDia

HOY_CLAUSULADO = "Hoy ya te han clausulado: nadie más puede hasta mañana"


@dataclass(frozen=True, slots=True)
class ContextoClausulas:
    """Lo que se sabe del día y de la liga a `fecha_corte`."""

    tasa: float  # clausulazos por manager y día en los últimos `dias_historial`
    managers_rivales: int  # rivales activos
    recibidos_hoy: int  # clausulazos que me han hecho hoy (día de Madrid)
    hechos_hoy: int  # los que he hecho yo hoy
    rivales_con_clausulazo_hoy: frozenset[int]  # los que ya no pueden recibir más
    # Clausulazos hechos por cada manager en la ventana, y los días que mide la ventana
    # (menos de `dias_historial` si el feed conocido es más corto).
    hechos_por_manager: dict[int, int] = field(default_factory=dict)
    dias_ventana: float = 0.0


@dataclass(frozen=True, slots=True)
class Amenaza:
    """Un rival como posible ladrón de mis jugadores. `tasa` son los clausulazos que se
    espera que me haga al día a un jugador "normal" (atractivo 0); `pesos` la reparte
    por posiciones según lo que le falta y si es rival directo (media 1 entre todos)."""

    manager_id: int
    nombre: str
    tasa: float
    clausulazos: int  # hechos en la ventana (a cualquiera)
    pesos: dict[str, float]


@dataclass(frozen=True, slots=True)
class Vulnerable:
    """Un jugador mío con lo necesario para estimar el riesgo de que me lo roben."""

    jugador_id: int
    nombre: str
    floor: int
    paso: int
    clausula: int
    valor_justo: int  # para mí
    valor_rival: float  # aproximación de lo que vale para un rival cualquiera
    posicion: str
    protegido: bool  # protegido ahora por la compra reciente o con escudo
    # Días del horizonte en que se le puede clausular: todos si no hay protección, los
    # que quedan tras acabar la protección temporal, ninguno con escudo (o si ya me han
    # clausulado hoy, el horizonte cuenta desde mañana).
    dias_expuesto: int
    protegido_hasta: datetime | None = None  # solo si la protección temporal sigue


@dataclass(frozen=True, slots=True)
class Defensa:
    contexto: ContextoClausulas
    jugadores: tuple[Vulnerable, ...]
    # Sin modelo de rivales, vacío: un rival genérico con la tasa media de la liga.
    amenazas: tuple[Amenaza, ...] = ()
    # Σ_r tasa_r × peso_r[posición], calculada una vez (se usa en cada paso de D4).
    tasa_por_posicion: dict[str, float] = field(init=False)
    # Entre cuántos de mis jugadores se reparte esa tasa: los que se pueden clausular.
    expuestos: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "expuestos",
            max(1, sum(1 for v in self.jugadores if v.dias_expuesto > 0)),
        )
        posiciones = {pos for a in self.amenazas for pos in a.pesos}
        object.__setattr__(
            self,
            "tasa_por_posicion",
            {
                pos: sum(a.tasa * a.pesos.get(pos, 1.0) for a in self.amenazas)
                for pos in posiciones
            },
        )


@dataclass(frozen=True, slots=True)
class Blindaje:
    jugador_id: int
    pasos: int
    coste: int
    clausula_antes: int
    clausula_despues: int
    riesgo_antes: float  # probabilidad de que me lo roben en el horizonte
    riesgo_despues: float
    perdida_evitada: float  # euros esperados en el horizonte, contando el reparto


@dataclass(frozen=True, slots=True)
class Ataque:
    jugador_id: int
    manager_id: int
    nombre: str
    clausula: int
    valor_justo: int
    blindaje: int  # coste previsto de blindarlo tras clausularlo
    directo: bool
    distancia: int | None
    beneficio: float
    confianza: float
    rival: str
    protegido_hasta: datetime  # ya pasada: si no, no es candidato
    en_curso: bool = False  # la jornada ya ha empezado: no puntúa para mí en ella


@dataclass(frozen=True, slots=True)
class ResultadoClausulas:
    recomendaciones: tuple[Recomendacion, ...]  # tipo "clausula": blindar | clausular
    inputs: dict


# --- Fórmula exacta -------------------------------------------------------------------


def _multiplicadores(config: dict) -> list[float]:
    return config["liga"]["clausula_multiplicadores"]


def _floor(floor: float, config: dict) -> float:
    """`floor` con el mínimo de la liga: la cláusula nunca baja de `clausula_minima`."""
    liga = config["liga"]
    return max(floor, liga["clausula_minima"] / _multiplicadores(config)[0])


def clausula(floor: float, paso: int, config: dict) -> int:
    """Cláusula de un jugador con ese `floor` en el `paso` (0 = sin subir)."""
    return round(_floor(floor, config) * _multiplicadores(config)[paso])


def coste_subir(floor: float, pasos: int, config: dict) -> int:
    """Euros de subir `pasos` pasos la cláusula (cada uno, `coste_paso` × floor),
    truncados a euros como hace Mister (el `round(…, 6)` quita el error de coma
    flotante, que podría dejar 1.199.999,9999 donde son 1.200.000)."""
    coste = config["liga"]["clausula_coste_paso"] * _floor(floor, config) * pasos
    return math.floor(round(coste, 6))


def _pasos_maximos(config: dict) -> int:
    return len(_multiplicadores(config)) - 1


# --- Contexto de la liga --------------------------------------------------------------


def contexto_liga(situacion: Situacion, config: dict) -> ContextoClausulas:
    cfg = config["clausulas"]
    corte = situacion.fecha_corte
    dias = cfg["dias_historial"]
    conocidos = [e for e in situacion.liga.eventos if e["fecha"] <= corte]
    clausulazos = [e for e in conocidos if e["tipo"] == "clausulazo"]
    managers = len(situacion.liga.managers)
    recientes = [e for e in clausulazos if (corte - e["fecha"]).days < dias]
    # Si el feed conocido es más corto que la ventana, se divide por lo que dura: si no,
    # una liga recién empezada parecería mucho más tranquila de lo que es.
    if conocidos:
        visto = (corte - min(e["fecha"] for e in conocidos)) / timedelta(days=1)
        dias = min(dias, max(1.0, visto))
    tasa = len(recientes) / (dias * managers) if managers else 0.0
    hechos_por_manager = Counter(e["comprador_id"] for e in recientes)
    de_hoy = [e for e in clausulazos if dia_madrid(e["fecha"]) == dia_madrid(corte)]
    recibidos = Counter(e["vendedor_id"] for e in de_hoy)
    maximo = config["liga"]["clausulazos_recibidos_max_dia"]
    return ContextoClausulas(
        tasa=tasa,
        managers_rivales=sum(1 for m in situacion.liga.managers if not m["es_yo"]),
        recibidos_hoy=recibidos.get(situacion.mi_id, 0),
        hechos_hoy=sum(1 for e in de_hoy if e["comprador_id"] == situacion.mi_id),
        rivales_con_clausulazo_hoy=frozenset(
            m for m, n in recibidos.items() if n >= maximo and m != situacion.mi_id
        ),
        hechos_por_manager=dict(hechos_por_manager),
        dias_ventana=float(dias),
    )


# --- Atractivo y riesgo de robo -------------------------------------------------------


def valor_para_rival(perfil: PerfilJugador, config: dict) -> float:
    """Aproximación de lo que vale el jugador para un rival cualquiera: su valor de
    mercado más lo que aportan sus puntos esperados en el horizonte (a
    `dinero_por_punto`, escalado por `factor_valor_rival`). No conocemos las
    plantillas ni las necesidades de cada rival, así que se usa su EP genérico."""
    cfg = config["clausulas"]
    puntos = max(0.0, ep_horizonte(perfil, config))
    return (
        perfil.valor
        + puntos * config["liga"]["dinero_por_punto"] * cfg["factor_valor_rival"]
    )


def _p_robo_dia(v: Vulnerable, cl: int, defensa: Defensa, config: dict) -> float:
    """Probabilidad diaria de que me clausulen a `v` con cláusula `cl`, sin contar el
    límite diario: `Σ_rivales tasa_r × peso_r[posición] × 2 · sigmoide(pendiente ×
    atractivo) / expuestos`. La tasa es la de clausulazos contra mí, en toda la
    plantilla: se reparte entre mis jugadores que se pueden clausular (antes se daba
    entera a cada uno y el total salía unas 4 veces más alto que lo que pasa en la
    liga). El `2 ·` deja a un jugador de atractivo 0 (cláusula = lo que vale) con su
    parte justa: una plantilla con cláusulas baratas recibe más que la media, una
    blindada, menos. Sin amenazas (sin modelo de rivales), un rival genérico: la tasa
    media por manager que recibe."""
    atractivo = (v.valor_rival - cl) / cl
    x = config["clausulas"]["pendiente_atractivo"] * atractivo
    sigmoide = 1 / (1 + math.exp(-x)) if x > -700 else 0.0
    tasa = _tasa_contra(v.posicion, defensa) / defensa.expuestos
    return min(1.0, tasa * 2 * sigmoide)


def _tasa_contra(posicion: str, defensa: Defensa) -> float:
    if not defensa.amenazas:
        return defensa.contexto.tasa
    if posicion in defensa.tasa_por_posicion:
        return defensa.tasa_por_posicion[posicion]
    return sum(a.tasa for a in defensa.amenazas)  # posición sin pesos: peso 1


def amenazas(
    ctx: ContextoClausulas, modelo: ModeloRivales, config: dict
) -> tuple[Amenaza, ...]:
    """Cada rival activo como posible ladrón. Su ritmo de clausulazos sale del feed,
    suavizado hacia la media de la liga con `clausulas.prior_dias` días ficticios (un
    rival sin historial no es inofensivo, es "normal"): `λ_r = (n_r + m · tasa) /
    (días + m)`.

    Nada de esto infla el riesgo, solo lo reparte:
    - **A quién roba:** elige entre sus `R` posibles víctimas (yo y los demás rivales);
      si soy rival directo suyo (`es_rival_directo`) pesa `f =
      clausulas.multiplicador_rival_directo` y el resto 1: contra mí, `λ_r × f /
      (f + R − 1)` (`λ_r / R` si no lo soy).
    - **Qué posición:** su ritmo se reparte por posiciones con `1 − peso + peso ×
      necesidad_r[pos]` (`rivales.peso_necesidad`, necesidades de M5), normalizado para
      que su media entre posiciones sea 1."""
    cfg = config["clausulas"]
    peso = config["rivales"]["peso_necesidad"]
    perfiles = modelo.perfiles
    if not perfiles:
        return ()
    m = cfg["prior_dias"]
    dias = ctx.dias_ventana + m
    victimas = len(perfiles)  # para un rival: los demás rivales y yo
    resultado = []
    for rid in sorted(perfiles):
        p = perfiles[rid]
        n = ctx.hechos_por_manager.get(rid, 0)
        lam = (n + m * ctx.tasa) / dias if dias else 0.0
        f = (
            cfg["multiplicador_rival_directo"]
            if es_rival_directo(p.distancia_puntos, config)
            else 1.0
        )
        brutos = {pos: 1 - peso + peso * nec for pos, nec in p.necesidades.items()}
        media = sum(brutos.values()) / len(brutos) if brutos else 1.0
        resultado.append(
            Amenaza(
                manager_id=rid,
                nombre=modelo.nombres.get(rid, f"manager {rid}"),
                tasa=lam * f / (f + victimas - 1),
                clausulazos=n,
                pesos={pos: x / media for pos, x in brutos.items()} if media else {},
            )
        )
    return tuple(resultado)


def amenaza_principal(v: Vulnerable, defensa: Defensa) -> tuple[Amenaza, float] | None:
    """El rival que más aporta al riesgo de `v` y su parte (0-1) del total. None si
    ninguno destaca (empate en cabeza, p. ej. liga sin clausulazos ni plantillas
    conocidas): nombrar a uno sería inventárselo."""
    aportes = sorted(
        ((a, a.tasa * a.pesos.get(v.posicion, 1.0)) for a in defensa.amenazas),
        key=lambda t: t[1],
        reverse=True,
    )
    total = sum(x for _, x in aportes)
    if total <= 0:
        return None
    a, x = aportes[0]
    if len(aportes) > 1 and math.isclose(x, aportes[1][1], rel_tol=1e-9):
        return None
    return a, x / total


def _riesgos_dia(p: dict[int, float]) -> dict[int, float]:
    """Reparte la probabilidad de que me hagan un clausulazo (1 − Π(1 − p_j), porque
    solo cabe uno al día) entre los jugadores, en proporción a su p_i."""
    suma = sum(p.values())
    if suma <= 0:
        return dict.fromkeys(p, 0.0)
    total = 1.0 - math.prod(1.0 - v for v in p.values())
    return {jid: total * v / suma for jid, v in p.items()}


def _perdida(riesgo_dia: float, valor_justo: int, cl: int, dias: int) -> float:
    """Pérdida esperada en `dias` días: P(robo) × lo que vale para mí menos lo que
    me pagarían de cláusula."""
    return _en_horizonte(riesgo_dia, dias) * max(0, valor_justo - cl)


def _en_horizonte(riesgo_dia: float, dias: int) -> float:
    """P(robo en `dias` días) = 1 − (1 − p_día)^días (no p × días)."""
    return 1.0 - (1.0 - riesgo_dia) ** dias


def bloqueos(
    situacion: Situacion, hasta: datetime, config: dict
) -> list[tuple[datetime, datetime]]:
    """Ventanas `(desde, inicio)` en que nadie puede clausular: las
    `liga.clausulas_bloqueo_horas` horas antes del primer partido de cada jornada que
    empieza después de `fecha_corte` y cuyo bloqueo empieza antes de `hasta`. Con el
    calendario (`inicios_jornadas`); sin él, el inicio de la próxima y, las
    siguientes, una por semana. Sin ningún inicio conocido, ninguna: se cuenta todo el
    riesgo."""
    horas = timedelta(hours=config["liga"]["clausulas_bloqueo_horas"])
    if not horas:
        return []
    inicios = list(situacion.inicios_jornadas)
    jornada = situacion.proxima_jornada
    if not inicios and jornada is not None and jornada.inicio is not None:
        inicios = [jornada.inicio]
    if not inicios:
        return []
    while inicios[-1] - horas < hasta:  # más allá del calendario: una por semana
        inicios.append(inicios[-1] + timedelta(days=DIAS_JORNADA))
    return [
        (inicio - horas, inicio)
        for inicio in inicios
        if inicio > situacion.fecha_corte and inicio - horas < hasta
    ]


def jornada_en_curso(situacion: Situacion) -> bool:
    """La próxima jornada ya ha empezado: quien ficha ahora a un jugador no tiene sus
    puntos de esta jornada (ni quien lo pierde los pierde)."""
    jornada = situacion.proxima_jornada
    return (
        jornada is not None
        and jornada.inicio is not None
        and jornada.inicio <= situacion.fecha_corte
    )


def clausulas_cerradas(situacion: Situacion, config: dict) -> bool:
    """Si ahora mismo no se puede clausular (`liga.clausulas_bloqueo_horas`)."""
    corte = situacion.fecha_corte
    return any(a <= corte for a, _ in bloqueos(situacion, corte, config))


def jornadas_tras_la_actual(situacion: Situacion, config: dict) -> range | None:
    """Las jornadas del horizonte que cuentan para un jugador que cambia de dueño
    ahora: todas (None) o, con la jornada en curso, desde la siguiente."""
    horizonte = config["horizonte_jornadas"]
    if jornada_en_curso(situacion) and horizonte > 1:
        return range(1, horizonte)
    return None


def jornadas_de_ataque(situacion: Situacion, config: dict) -> range:
    """Las que cuentan al pagar una cláusula: más que en una puja
    (`clausulas.horizonte_ataque`), porque la prima se paga una vez y el jugador se
    queda."""
    horizonte = horizonte_maximo(config)
    return range(int(jornada_en_curso(situacion) and horizonte > 1), horizonte)


def _dias_expuesto(
    escudo: bool,
    protegido_hasta: datetime | None,
    clausulado_hoy: bool,
    situacion: Situacion,
    config: dict,
) -> int:
    """Días enteros del horizonte en que pueden clausularle: el horizonte menos lo que
    dura la protección temporal (o el día de hoy si ya me han clausulado) y las horas
    de bloqueo antes de cada jornada. El escudo cuenta como protección de todo el
    horizonte."""
    if escudo:
        return 0
    corte = situacion.fecha_corte
    fin = corte + timedelta(days=config["clausulas"]["dias_horizonte"])
    desde = corte + timedelta(days=1) if clausulado_hoy else corte
    if protegido_hasta is not None:
        desde = max(desde, protegido_hasta)
    if desde >= fin:
        return 0
    bloqueado = sum(
        (
            min(b, fin) - max(a, desde)
            for a, b in bloqueos(situacion, fin, config)
            if min(b, fin) > max(a, desde)
        ),
        timedelta(0),
    )
    return max(0, math.floor((fin - desde - bloqueado) / timedelta(days=1)))


def _datos_clausula(d: dict, config: dict) -> tuple[int, int, int]:
    """(floor, paso, cláusula) de un jugador. En lecturas anteriores a la migración 6
    no hay floor ni paso: se supone paso 0."""
    floor, paso = d.get("clausula_floor"), d.get("clausula_paso")
    if floor is None or paso is None:
        return round(d["clausula"] / _multiplicadores(config)[0]), 0, d["clausula"]
    return floor, paso, d["clausula"]


def preparar_defensa(
    situacion: Situacion,
    perfiles: dict[int, PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    config: dict,
    modelo: ModeloRivales | None = None,
) -> Defensa:
    """Mis jugadores con lo necesario para su riesgo de robo (`perfiles`: los míos) y,
    con el modelo de rivales (M5), quién podría robármelos."""
    ctx = contexto_liga(situacion, config)
    clausulado_hoy = (
        ctx.recibidos_hoy >= config["liga"]["clausulazos_recibidos_max_dia"]
    )
    mi_plantilla = list(perfiles.values())
    ks = jornadas_tras_la_actual(situacion, config)
    jugadores = []
    for d in situacion.mis_clausulas:
        jid = d["jugador_id"]
        perfil = perfiles.get(jid)
        if perfil is None or jid not in features.jugadores or d["clausula"] <= 0:
            continue
        floor, paso, cl = _datos_clausula(d, config)
        escudo = bool(d.get("escudo"))
        hasta = (
            d["protegido_hasta"]
            if d["protegido_hasta"] > situacion.fecha_corte
            else None
        )
        jugadores.append(
            Vulnerable(
                jugador_id=jid,
                nombre=features.jugadores[jid].nombre,
                floor=floor,
                paso=paso,
                clausula=cl,
                valor_justo=valor_para_mi(
                    perfil, mi_plantilla, precio, config, ks
                ).valor_justo,
                valor_rival=valor_para_rival(perfil, config),
                posicion=perfil.posicion,
                protegido=escudo or hasta is not None,
                dias_expuesto=_dias_expuesto(
                    escudo, hasta, clausulado_hoy, situacion, config
                ),
                protegido_hasta=None if escudo else hasta,
            )
        )
    return Defensa(
        ctx, tuple(jugadores), amenazas(ctx, modelo, config) if modelo else ()
    )


def _p_inicial(defensa: Defensa, config: dict) -> dict[int, float]:
    return {
        v.jugador_id: 0.0
        if v.dias_expuesto == 0
        else _p_robo_dia(v, v.clausula, defensa, config)
        for v in defensa.jugadores
    }


def riesgos_clausula(defensa: Defensa, config: dict) -> dict[int, float]:
    """Probabilidad de que me roben a cada jugador mío en `dias_horizonte` días
    (la que usa M4 como componente `clausula`). Solo cuentan los días en que puede
    ser clausulado (`dias_expuesto`); el reparto diario entre jugadores supone a todos
    clausulables, una aproximación para quien tiene una protección que acaba pronto."""
    riesgos = _riesgos_dia(_p_inicial(defensa, config))
    por_jugador = {v.jugador_id: v for v in defensa.jugadores}
    return {
        jid: _en_horizonte(r, por_jugador[jid].dias_expuesto)
        for jid, r in riesgos.items()
    }


# --- Defensa: qué blindar -------------------------------------------------------------


def _perdida_total(
    defensa: Defensa, p: dict[int, float], clausulas: dict[int, int], config: dict
) -> float:
    riesgos = _riesgos_dia(p)
    return sum(
        _perdida(
            riesgos[v.jugador_id],
            v.valor_justo,
            clausulas[v.jugador_id],
            v.dias_expuesto,
        )
        for v in defensa.jugadores
    )


def elegir_blindajes(
    defensa: Defensa, presupuesto: int, config: dict
) -> list[Blindaje]:
    """Blindajes que compensan, de uno en uno: en cada ronda, el jugador y el número de
    pasos que más reducen la pérdida esperada de TODA mi plantilla (el riesgo que
    quito a uno se reparte entre los demás) una vez pagado el coste, mientras quepa
    en `presupuesto` y la ganancia supere `clausulas.umbral_beneficio_defensa`."""
    ctx = defensa.contexto
    if ctx.recibidos_hoy >= config["liga"]["clausulazos_recibidos_max_dia"]:
        return []
    umbral = config["clausulas"]["umbral_beneficio_defensa"]
    p = _p_inicial(defensa, config)
    clausulas = {v.jugador_id: v.clausula for v in defensa.jugadores}
    pasos = {v.jugador_id: v.paso for v in defensa.jugadores}
    pendientes = {v.jugador_id: v for v in defensa.jugadores if v.dias_expuesto > 0}
    hechos: list[Blindaje] = []
    while pendientes:
        base = _perdida_total(defensa, p, clausulas, config)
        riesgo_antes = _riesgos_dia(p)
        mejor: tuple[float, Blindaje, float] | None = None
        for jid, v in pendientes.items():
            for k in range(1, _pasos_maximos(config) - pasos[jid] + 1):
                coste = coste_subir(v.floor, k, config)
                if coste > presupuesto:
                    break
                nueva = clausula(v.floor, pasos[jid] + k, config)
                p_nueva = {
                    **p,
                    jid: _p_robo_dia(v, nueva, defensa, config),
                }
                evitada = base - _perdida_total(
                    defensa, p_nueva, {**clausulas, jid: nueva}, config
                )
                if evitada - coste > umbral and (
                    mejor is None or evitada - coste > mejor[0]
                ):
                    blindaje = Blindaje(
                        jugador_id=jid,
                        pasos=k,
                        coste=coste,
                        clausula_antes=clausulas[jid],
                        clausula_despues=nueva,
                        riesgo_antes=_en_horizonte(riesgo_antes[jid], v.dias_expuesto),
                        riesgo_despues=_en_horizonte(
                            _riesgos_dia(p_nueva)[jid], v.dias_expuesto
                        ),
                        perdida_evitada=evitada,
                    )
                    mejor = (evitada - coste, blindaje, p_nueva[jid])
        if mejor is None:
            break
        _, blindaje, p_jugador = mejor
        hechos.append(blindaje)
        p[blindaje.jugador_id] = p_jugador
        clausulas[blindaje.jugador_id] = blindaje.clausula_despues
        pasos[blindaje.jugador_id] += blindaje.pasos
        presupuesto -= blindaje.coste
        del pendientes[blindaje.jugador_id]
    return hechos


# --- Ataque: a quién clausular --------------------------------------------------------


def _valor_maximo(
    p: PerfilJugador,
    mi_plantilla: list[PerfilJugador],
    precio: PrecioPunto,
    config: dict,
    ks: range,
) -> float:
    """Más no puede valer para mí: titular y capitán en todas las jornadas, y en el
    puesto del peor de los míos si resta puntos."""
    puntos = 0.0
    for k in ks:
        if k < len(p.eps):
            peor = min((m.eps[k] for m in mi_plantilla if k < len(m.eps)), default=0.0)
            multiplicador = multiplicador_capitan(p.valor_en(k), config)
            suyos = multiplicador * max(0.0, p.eps[k]) - min(0.0, peor)
            puntos += config["descuento_jornadas"] ** k * suyos
    subida = max(0, cambio_esperado(p.delta_7d, config))
    return p.valor + subida + puntos * precio.euros_por_punto


def candidatos_ataque(
    situacion: Situacion,
    ctx: ContextoClausulas,
    perfiles: dict[int, PerfilJugador],
    perfiles_rivales: dict[int, PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    modelo: ModeloRivales,
    config: dict,
) -> tuple[list[Ataque], list[dict]]:
    """`(candidatos, protegidos)`: los clausulables cuyo beneficio supera el umbral y,
    aparte, los que lo superarían pero siguen protegidos (con su fecha). Ninguno en las
    horas de bloqueo antes de la jornada."""
    if clausulas_cerradas(situacion, config):
        return [], []
    cfg = config["clausulas"]
    mi_plantilla = list(perfiles.values())
    en_curso = jornada_en_curso(situacion)
    ks = jornadas_de_ataque(situacion, config)
    candidatos: list[Ataque] = []
    protegidos: list[dict] = []
    for manager_id, jugadores in situacion.liga.jugadores_rivales.items():
        if manager_id in ctx.rivales_con_clausulazo_hoy:
            continue
        rival = modelo.perfiles.get(manager_id)
        distancia = rival.distancia_puntos if rival else None
        directo = es_rival_directo(distancia, config)
        for j in jugadores:
            jid, cl = j["jugador_id"], j.get("clausula")
            perfil = perfiles_rivales.get(jid)
            if not cl or cl <= 0 or perfil is None or jid not in features.jugadores:
                continue
            bonus = cfg["bonus_rival_directo"] if directo else 0
            # Casi ninguno llega: se descartan sin calcular mis onces con cada uno (era
            # la cuarta parte de lo que tarda el motor). El 1, por los redondeos.
            techo = _valor_maximo(perfil, mi_plantilla, precio, config, ks) + bonus + 1
            if techo - cl <= cfg["umbral_beneficio_ataque"]:
                continue
            valor_justo = valor_para_mi(
                perfil, mi_plantilla, precio, config, ks
            ).valor_justo
            blindaje = coste_subir(cl, cfg["pasos_blindaje_tras_robo"], config)
            beneficio = valor_justo - cl - blindaje + bonus
            if beneficio <= cfg["umbral_beneficio_ataque"]:
                continue
            escudo = bool(j.get("escudo"))
            if escudo or j["protegido_hasta"] > situacion.fecha_corte:
                protegidos.append(
                    {
                        "jugador_id": jid,
                        "manager_id": manager_id,
                        "nombre": features.jugadores[jid].nombre,
                        "clausula": cl,
                        "beneficio": round(beneficio),
                        "escudo": escudo,
                        "disponible_desde": None
                        if escudo
                        else j["protegido_hasta"].isoformat(timespec="seconds"),
                        "disponible_texto": "con escudo"
                        if escudo
                        else "disponible a partir del "
                        + hora_madrid(j["protegido_hasta"]),
                    }
                )
                continue
            candidatos.append(
                Ataque(
                    jugador_id=jid,
                    manager_id=manager_id,
                    nombre=features.jugadores[jid].nombre,
                    clausula=cl,
                    valor_justo=valor_justo,
                    blindaje=blindaje,
                    directo=directo,
                    distancia=distancia,
                    beneficio=beneficio,
                    confianza=perfil.confianza,
                    rival=modelo.nombres.get(manager_id, f"manager {manager_id}"),
                    protegido_hasta=j["protegido_hasta"],
                    en_curso=en_curso,
                )
            )
    return candidatos, protegidos


def elegir_ataques(candidatos: list[Ataque], plan: PlanDia) -> list[Ataque]:
    """Los clausulazos que más compensan con el dinero, las plazas y los clausulazos que
    le quedan al `plan`. Atacar no puede tirar de la reserva."""
    return mejor_combinacion(
        [c for c in candidatos if c.jugador_id not in plan.entran],
        min(plan.clausulazos_restantes, plan.plazas_libres),
        plan.presupuesto("clausula", "clausular"),
    )


def mejor_combinacion(
    candidatos: list[Ataque], maximo: int, presupuesto: int
) -> list[Ataque]:
    """El subconjunto de hasta `maximo` candidatos, de rivales distintos y con Σ
    cláusula ≤ `presupuesto`, que más beneficio suma. Fuerza bruta: son pocos."""
    mejor: tuple[float, tuple[Ataque, ...]] = (0.0, ())
    for n in range(1, min(maximo, len(candidatos)) + 1):
        for combo in combinations(candidatos, n):
            if len({c.manager_id for c in combo}) < n:
                continue
            if sum(c.clausula for c in combo) > presupuesto:
                continue
            beneficio = sum(c.beneficio for c in combo)
            if beneficio > mejor[0]:
                mejor = (beneficio, combo)
    return sorted(mejor[1], key=lambda c: -c.beneficio)


# --- Recomendaciones ------------------------------------------------------------------


def _pasos(n: int) -> str:
    return f"{n} paso" + ("s" if n != 1 else "")


def _recomendacion_blindar(
    b: Blindaje,
    v: Vulnerable,
    confianza: float,
    defensa: Defensa,
    bloqueo: datetime | None = None,
) -> Recomendacion:
    factores = [
        Factor(
            f"Subir {_pasos(b.pasos)}: cláusula de "
            f"{millones(b.clausula_antes)} a {millones(b.clausula_despues)} "
            f"por {millones(b.coste)}",
            -float(b.coste),
        ),
        Factor(
            f"Riesgo de clausulazo: {coma(b.riesgo_antes * 100)} % en "
            f"{v.dias_expuesto} días ({coma(b.riesgo_despues * 100)} % tras subirla)",
            b.perdida_evitada,
        ),
        Factor(
            f"Para ti vale {millones(v.valor_justo)}: evitas una pérdida "
            f"esperada de {millones(b.perdida_evitada)}",
            b.perdida_evitada,
        ),
    ]
    principal = amenaza_principal(v, defensa)
    if principal is not None:
        a, parte = principal
        factores.append(
            Factor(
                f"Quien más lo querría: {a.nombre} ({a.clausulazos} "
                f"{'clausulazo' if a.clausulazos == 1 else 'clausulazos'} "
                f"en {round(defensa.contexto.dias_ventana)} días; "
                f"{pct(parte)} del riesgo)",
                0.0,
            )
        )
    if v.protegido_hasta is not None:
        factores.append(
            Factor(f"Su protección acaba el {hora_madrid(v.protegido_hasta)}", 0.0)
        )
    if bloqueo is not None:
        factores.append(
            Factor(
                f"Nadie puede clausular hasta el {hora_madrid(bloqueo)} (empieza la "
                "jornada): puedes esperar a entonces",
                0.0,
            )
        )
    return Recomendacion(
        tipo="clausula",
        accion="blindar",
        jugador_id=b.jugador_id,
        importe=b.coste,
        score=b.perdida_evitada - b.coste,
        confianza=confianza,
        factores=principales(factores, n=len(factores)),
        detalle={
            "nombre": v.nombre,
            "pasos": b.pasos,
            "paso_actual": v.paso,
            "clausula_antes": b.clausula_antes,
            "clausula_despues": b.clausula_despues,
            "coste": b.coste,
            "riesgo": b.riesgo_antes,
            "riesgo_despues": b.riesgo_despues,
            "perdida_evitada": b.perdida_evitada,
            "valor_justo": v.valor_justo,
        },
    )


def _recomendacion_clausular(
    a: Ataque, bonus: int, cierre: datetime | None = None
) -> Recomendacion:
    factores = [
        Factor(
            f"Para ti vale {millones(a.valor_justo)} y su cláusula es "
            f"{millones(a.clausula)}: {millones(a.valor_justo - a.clausula)} de margen",
            float(a.valor_justo - a.clausula),
        ),
    ]
    if a.blindaje:
        factores.append(
            Factor(
                f"Habría que blindarlo después (~{millones(a.blindaje)}) para no "
                "perderlo",
                -float(a.blindaje),
            )
        )
    if a.directo:
        factores.append(
            Factor(
                f"Es rival directo (a {abs(a.distancia)} pts): le quitas puntos",
                float(bonus),
            )
        )
    if a.en_curso:
        factores.append(
            Factor(
                "La jornada ya ha empezado: no puntúa para ti hasta la siguiente", 0.0
            )
        )
    if cierre is not None:
        factores.append(
            Factor(
                f"Hazlo antes del {hora_madrid(cierre)}: luego no se puede clausular "
                "hasta que empiece la jornada",
                0.0,
            )
        )
    return Recomendacion(
        tipo="clausula",
        accion="clausular",
        jugador_id=a.jugador_id,
        importe=a.clausula,
        score=a.beneficio,
        confianza=a.confianza,
        factores=principales(factores, n=len(factores)),
        detalle={
            "nombre": a.nombre,
            "dueno_id": a.manager_id,
            "rival": a.rival,
            "clausula": a.clausula,
            "valor_justo": a.valor_justo,
            "blindaje_previsto": a.blindaje,
            "rival_directo": a.directo,
            "beneficio": a.beneficio,
            "protegido_hasta": a.protegido_hasta.isoformat(timespec="seconds"),
        },
    )


def recomendar_clausulas(
    situacion: Situacion,
    defensa: Defensa,
    perfiles: dict[int, PerfilJugador],
    perfiles_rivales: dict[int, PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    modelo: ModeloRivales,
    plan: PlanDia,
    config: dict,
) -> ResultadoClausulas:
    """Blindajes y clausulazos recomendados hoy. Las cláusulas se pagan hoy, así que el
    presupuesto es lo menor entre el saldo de hoy y el del `plan` al empezar la jornada
    (que cuenta las pujas de D1 y las ofertas que se aceptan, D5): los ingresos futuros
    no pagan una cláusula de hoy, pero sí cuentan para no acabar en negativo. Del
    presupuesto se descuentan las ofertas a rivales sugeridas (D5), que compiten por el
    mismo dinero y las mismas plazas. Los blindajes van primero y el ataque con lo que
    sobre. A los jugadores que ya se van (`plan.salen`: oferta aceptada o venta) no se
    les blinda; a los que ya entran por otro camino (`plan.entran`: puja u oferta a un
    rival) no se les clausula. En las horas de bloqueo antes de la jornada no se
    clausula."""
    cfg = config["clausulas"]
    ctx = defensa.contexto
    corte = situacion.fecha_corte
    ventanas = bloqueos(situacion, corte + timedelta(days=1), config)
    bloqueo = next((b for a, b in ventanas if a <= corte), None)
    # El bloqueo empieza antes del próximo informe: el clausulazo tiene hora límite.
    cierre = next((a for a, _ in ventanas if a > corte), None)
    if plan.salen:
        quedan = tuple(v for v in defensa.jugadores if v.jugador_id not in plan.salen)
        defensa = replace(defensa, jugadores=quedan)
    presupuesto = plan.presupuesto("clausula", "blindar")

    blindajes = elegir_blindajes(defensa, presupuesto, config)
    por_jugador = {v.jugador_id: v for v in defensa.jugadores}
    recomendaciones = [
        _recomendacion_blindar(
            b,
            por_jugador[b.jugador_id],
            perfiles[b.jugador_id].confianza,
            defensa,
            bloqueo,
        )
        for b in blindajes
    ]
    gasto_defensa = sum(b.coste for b in blindajes)
    plan_defensa = plan.con(recomendaciones)

    candidatos, protegidos = candidatos_ataque(
        situacion, ctx, perfiles, perfiles_rivales, features, precio, modelo, config
    )
    candidatos = [c for c in candidatos if c.jugador_id not in plan.entran]
    maximo = min(plan.clausulazos_restantes, plan_defensa.plazas_libres)
    elegidos = elegir_ataques(candidatos, plan_defensa)
    recomendaciones += [
        _recomendacion_clausular(a, cfg["bonus_rival_directo"], cierre)
        for a in elegidos
    ]

    motivo_defensa = (
        HOY_CLAUSULADO
        if ctx.recibidos_hoy >= config["liga"]["clausulazos_recibidos_max_dia"]
        else None
    )
    riesgos = riesgos_clausula(defensa, config)
    inputs = {
        "contexto": {
            "tasa_clausulazos": ctx.tasa,
            "managers_rivales": ctx.managers_rivales,
            "recibidos_hoy": ctx.recibidos_hoy,
            "hechos_hoy": ctx.hechos_hoy,
            "rivales_con_clausulazo_hoy": sorted(ctx.rivales_con_clausulazo_hoy),
            "presupuesto": presupuesto,
            "ofertas_rivales": plan.n_ofertas_rivales,
            "importe_ofertas_rivales": plan.ofertas_rivales,
        },
        "defensa": {
            "motivo": motivo_defensa,
            "jugadores": [
                {
                    "jugador_id": v.jugador_id,
                    "clausula": v.clausula,
                    "paso": v.paso,
                    "valor_justo": v.valor_justo,
                    "protegido": v.protegido,
                    "dias_expuesto": v.dias_expuesto,
                    "riesgo": riesgos[v.jugador_id],
                }
                for v in defensa.jugadores
            ],
            "blindajes": [
                {"jugador_id": b.jugador_id, "pasos": b.pasos, "coste": b.coste}
                for b in blindajes
            ],
        },
        "ataque": {
            "candidatos": [
                {
                    "jugador_id": a.jugador_id,
                    "manager_id": a.manager_id,
                    "clausula": a.clausula,
                    "beneficio": round(a.beneficio),
                }
                for a in candidatos
            ],
            "elegidos": [a.jugador_id for a in elegidos],
            "protegidos": protegidos,
            "bloqueado_hasta": bloqueo.isoformat(timespec="seconds")
            if bloqueo
            else None,
            "maximo": maximo,
        },
        "gasto": gasto_defensa + sum(a.clausula for a in elegidos),
        "gasto_blindajes": gasto_defensa,
    }
    return ResultadoClausulas(tuple(recomendaciones), inputs)
