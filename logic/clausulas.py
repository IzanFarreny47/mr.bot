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

Limitaciones: el valor de un jugador para un rival cualquiera es una aproximación
(valor de mercado más sus puntos esperados × `dinero_por_punto`); cada jugador a
clausular se valora contra mi plantilla actual, no con los demás ya fichados.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import combinations

from core.tiempo import MADRID, dia_madrid
from logic.features import Features, Situacion
from logic.rivals import ModeloRivales
from logic.rules import plazas_libres
from logic.saldo import saldo_proyectado_jornada
from logic.tipos import Factor, Recomendacion, principales
from logic.valuation import PerfilJugador, PrecioPunto, millones, valor_para_mi

HOY_CLAUSULADO = "Hoy ya te han clausulado: nadie más puede hasta mañana"


@dataclass(frozen=True, slots=True)
class ContextoClausulas:
    """Lo que se sabe del día y de la liga a `fecha_corte`."""

    tasa: float  # clausulazos por manager y día en los últimos `dias_historial`
    managers_rivales: int  # rivales activos
    recibidos_hoy: int  # clausulazos que me han hecho hoy (día de Madrid)
    hechos_hoy: int  # los que he hecho yo hoy
    rivales_con_clausulazo_hoy: frozenset[int]  # los que ya no pueden recibir más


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
    )


# --- Atractivo y riesgo de robo -------------------------------------------------------


def _ep_horizonte(perfil: PerfilJugador, config: dict) -> float:
    """Σ γ^k × EP_k del horizonte, sin valores negativos."""
    gamma = config["descuento_jornadas"]
    eps = perfil.eps[: config["horizonte_jornadas"]]
    return max(0.0, sum(gamma**k * ep for k, ep in enumerate(eps)))


def valor_para_rival(perfil: PerfilJugador, config: dict) -> float:
    """Aproximación de lo que vale el jugador para un rival cualquiera: su valor de
    mercado más lo que aportan sus puntos esperados en el horizonte (a
    `dinero_por_punto`, escalado por `factor_valor_rival`). No conocemos las
    plantillas ni las necesidades de cada rival, así que se usa su EP genérico."""
    cfg = config["clausulas"]
    puntos = _ep_horizonte(perfil, config)
    return (
        perfil.valor
        + puntos * config["liga"]["dinero_por_punto"] * cfg["factor_valor_rival"]
    )


def _p_robo_dia(
    valor_rival: float, cl: int, ctx: ContextoClausulas, config: dict
) -> float:
    """Probabilidad diaria de que me lo clausulen, sin contar el límite diario:
    `tasa × 2 · sigmoide(pendiente × atractivo)`. `tasa` ya es por manager que recibe
    (clausulazos / (días × managers)), así que no se multiplica por los rivales; el
    `2 ·` deja un jugador de atractivo 0 (cláusula = lo que vale) en la tasa media."""
    atractivo = (valor_rival - cl) / cl
    x = config["clausulas"]["pendiente_atractivo"] * atractivo
    sigmoide = 1 / (1 + math.exp(-x)) if x > -700 else 0.0
    return min(1.0, ctx.tasa * 2 * sigmoide)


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


def _dias_expuesto(
    escudo: bool,
    protegido_hasta: datetime | None,
    clausulado_hoy: bool,
    situacion: Situacion,
    config: dict,
) -> int:
    """Días enteros del horizonte en que pueden clausularle: el horizonte menos lo que
    dura la protección temporal (o el día de hoy si ya me han clausulado). El escudo
    cuenta como protección de todo el horizonte."""
    horizonte = config["clausulas"]["dias_horizonte"]
    if escudo:
        return 0
    perdidos = 1.0 if clausulado_hoy else 0.0
    if protegido_hasta is not None:
        protegido = (protegido_hasta - situacion.fecha_corte) / timedelta(days=1)
        perdidos = max(perdidos, protegido)
    return max(0, math.floor(horizonte - perdidos))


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
) -> Defensa:
    """Mis jugadores con lo necesario para su riesgo de robo (`perfiles`: los míos)."""
    ctx = contexto_liga(situacion, config)
    clausulado_hoy = (
        ctx.recibidos_hoy >= config["liga"]["clausulazos_recibidos_max_dia"]
    )
    mi_plantilla = list(perfiles.values())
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
                    perfil, mi_plantilla, precio, config
                ).valor_justo,
                valor_rival=valor_para_rival(perfil, config),
                protegido=escudo or hasta is not None,
                dias_expuesto=_dias_expuesto(
                    escudo, hasta, clausulado_hoy, situacion, config
                ),
                protegido_hasta=None if escudo else hasta,
            )
        )
    return Defensa(ctx, tuple(jugadores))


def _p_inicial(defensa: Defensa, config: dict) -> dict[int, float]:
    return {
        v.jugador_id: 0.0
        if v.dias_expuesto == 0
        else _p_robo_dia(v.valor_rival, v.clausula, defensa.contexto, config)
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
    en `presupuesto` y la ganancia sea positiva."""
    ctx = defensa.contexto
    if ctx.recibidos_hoy >= config["liga"]["clausulazos_recibidos_max_dia"]:
        return []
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
                    jid: _p_robo_dia(v.valor_rival, nueva, ctx, config),
                }
                evitada = base - _perdida_total(
                    defensa, p_nueva, {**clausulas, jid: nueva}, config
                )
                if evitada - coste > 0 and (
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


def _fecha_madrid(momento) -> str:
    return momento.astimezone(MADRID).strftime("%d/%m a las %H:%M")


def candidatos_ataque(
    situacion: Situacion,
    ctx: ContextoClausulas,
    perfiles: dict[int, PerfilJugador],
    perfiles_rivales: dict[int, PerfilJugador],
    confianzas_rivales: dict[int, float],
    features: Features,
    precio: PrecioPunto,
    modelo: ModeloRivales,
    config: dict,
) -> tuple[list[Ataque], list[dict]]:
    """`(candidatos, protegidos)`: los clausulables cuyo beneficio supera el umbral y,
    aparte, los que lo superarían pero siguen protegidos (con su fecha)."""
    cfg = config["clausulas"]
    mi_plantilla = list(perfiles.values())
    candidatos: list[Ataque] = []
    protegidos: list[dict] = []
    for manager_id, jugadores in situacion.liga.jugadores_rivales.items():
        if manager_id in ctx.rivales_con_clausulazo_hoy:
            continue
        rival = modelo.perfiles.get(manager_id)
        distancia = rival.distancia_puntos if rival else None
        directo = (
            distancia is not None
            and abs(distancia) <= config["rivales"]["distancia_rival_directo"]
        )
        for j in jugadores:
            jid, cl = j["jugador_id"], j.get("clausula")
            perfil = perfiles_rivales.get(jid)
            if not cl or cl <= 0 or perfil is None or jid not in features.jugadores:
                continue
            valor_justo = valor_para_mi(
                perfil, mi_plantilla, precio, config
            ).valor_justo
            blindaje = coste_subir(cl, cfg["pasos_blindaje_tras_robo"], config)
            beneficio = (
                valor_justo
                - cl
                - blindaje
                + (cfg["bonus_rival_directo"] if directo else 0)
            )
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
                        + _fecha_madrid(j["protegido_hasta"]),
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
                    confianza=confianzas_rivales.get(jid, 0.0),
                    rival=modelo.nombres.get(manager_id, f"manager {manager_id}"),
                    protegido_hasta=j["protegido_hasta"],
                )
            )
    return candidatos, protegidos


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


def _coma(x: float, decimales: int = 1) -> str:
    return f"{x:.{decimales}f}".replace(".", ",")


def _pasos(n: int) -> str:
    return f"{n} paso" + ("s" if n != 1 else "")


def _recomendacion_blindar(
    b: Blindaje, v: Vulnerable, confianza: float
) -> Recomendacion:
    factores = [
        Factor(
            f"Subir {_pasos(b.pasos)}: cláusula de "
            f"{millones(b.clausula_antes)} a {millones(b.clausula_despues)} "
            f"por {millones(b.coste)}",
            -float(b.coste),
        ),
        Factor(
            f"Riesgo de clausulazo: {_coma(b.riesgo_antes * 100)} % en "
            f"{v.dias_expuesto} días ({_coma(b.riesgo_despues * 100)} % tras subirla)",
            b.perdida_evitada,
        ),
        Factor(
            f"Para ti vale {millones(v.valor_justo)}: evitas una pérdida "
            f"esperada de {millones(b.perdida_evitada)}",
            b.perdida_evitada,
        ),
    ]
    if v.protegido_hasta is not None:
        factores.append(
            Factor(f"Su protección acaba el {_fecha_madrid(v.protegido_hasta)}", 0.0)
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


def _recomendacion_clausular(a: Ataque, bonus: int) -> Recomendacion:
    factores = [
        Factor(
            f"Para ti vale {millones(a.valor_justo)} y su cláusula es "
            f"{millones(a.clausula)}: {millones(a.valor_justo - a.clausula)} de margen",
            float(a.valor_justo - a.clausula),
        ),
        Factor(
            f"Habría que blindarlo después (~{millones(a.blindaje)}) para no perderlo",
            -float(a.blindaje),
        ),
    ]
    if a.directo:
        factores.append(
            Factor(
                f"Es rival directo (a {abs(a.distancia)} pts): le quitas puntos",
                float(bonus),
            )
        )
    return Recomendacion(
        tipo="clausula",
        accion="clausular",
        jugador_id=a.jugador_id,
        importe=a.clausula,
        score=a.beneficio,
        confianza=a.confianza,
        factores=principales(factores),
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
    confianzas: dict[int, float],
    perfiles_rivales: dict[int, PerfilJugador],
    confianzas_rivales: dict[int, float],
    features: Features,
    precio: PrecioPunto,
    modelo: ModeloRivales,
    pujas: list[Recomendacion],
    ingresos: int,
    config: dict,
    ofertas_rivales: Iterable[Recomendacion] = (),
    excluir_defensa: Collection[int] = (),
) -> ResultadoClausulas:
    """Blindajes y clausulazos recomendados hoy. Las cláusulas se pagan hoy, así que el
    presupuesto es lo menor entre el saldo actual sin las `pujas` recomendadas (D1) y el
    saldo al empezar la jornada (con los `ingresos` de las ofertas que se recomienda
    aceptar, D5): los ingresos futuros no pagan una cláusula de hoy, pero sí cuentan
    para no acabar en negativo. De ahí se descuentan las `ofertas_rivales` sugeridas
    (D5), que compiten por el mismo dinero y las mismas plazas libres. Los blindajes
    van primero y el ataque con lo que sobre. `excluir_defensa`: jugadores que ya se
    van (oferta aceptada o venta), a los que no se blinda."""
    cfg = config["clausulas"]
    ctx = defensa.contexto
    pujas_reales = [r for r in pujas if r.tipo == "puja"]
    ofertas = [r for r in ofertas_rivales if r.tipo == "oferta_rival"]
    if excluir_defensa:
        quedan = tuple(
            v for v in defensa.jugadores if v.jugador_id not in excluir_defensa
        )
        defensa = replace(defensa, jugadores=quedan)
    saldo_hoy = situacion.saldo
    proyectado = saldo_proyectado_jornada(situacion, pujas_reales, config, ingresos)
    if saldo_hoy is not None:
        saldo_hoy -= sum(r.importe or 0 for r in pujas_reales)
        proyectado = min(proyectado, saldo_hoy)
    comprometido_ofertas = sum(r.importe or 0 for r in ofertas)
    presupuesto = max(0, proyectado - comprometido_ofertas)

    blindajes = elegir_blindajes(defensa, presupuesto, config)
    por_jugador = {v.jugador_id: v for v in defensa.jugadores}
    recomendaciones = [
        _recomendacion_blindar(
            b, por_jugador[b.jugador_id], confianzas.get(b.jugador_id, 1.0)
        )
        for b in blindajes
    ]
    gasto_defensa = sum(b.coste for b in blindajes)

    candidatos, protegidos = candidatos_ataque(
        situacion, ctx, perfiles, perfiles_rivales, confianzas_rivales, features,
        precio, modelo, config,
    )  # fmt: skip
    # Si D5 ya sugiere ofrecerle al rival por él (más barato si acepta), no se propone
    # además clausularlo: serían dos caminos para el mismo jugador.
    con_oferta = {r.jugador_id for r in ofertas}
    candidatos = [c for c in candidatos if c.jugador_id not in con_oferta]
    maximo = max(0, config["liga"]["clausulazos_hechos_max_dia"] - ctx.hechos_hoy)
    plazas = plazas_libres(situacion, config) - len(pujas_reales) - len(ofertas)
    # Blindar puede tirar de la reserva (es para defenderse); atacar no.
    presupuesto_ataque = (
        presupuesto - gasto_defensa - config["mercado"]["reserva_minima"]
    )
    elegidos = mejor_combinacion(
        candidatos, min(maximo, max(0, plazas)), max(0, presupuesto_ataque)
    )
    recomendaciones += [
        _recomendacion_clausular(a, cfg["bonus_rival_directo"]) for a in elegidos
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
            "ofertas_rivales": len(ofertas),
            "importe_ofertas_rivales": comprometido_ofertas,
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
            "maximo": min(maximo, max(0, plazas)),
        },
        "gasto": gasto_defensa + sum(a.clausula for a in elegidos),
        "gasto_blindajes": gasto_defensa,
    }
    return ResultadoClausulas(tuple(recomendaciones), inputs)
