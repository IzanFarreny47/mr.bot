"""D2: ventas (plan C.4). Pura.

Cada jugador mío se compara por lo que el juego pagaría por él (≈ su valor) y lo que
vale para mí (`valor_para_mi` con mi plantilla sin él). Si la diferencia es grande y hay
alguna señal (bajada o techo, lesión o pérdida de rol, dinero parado, calendario malo),
se recomienda venderlo. `vender_para` resuelve "necesito X millones" (HU-05).
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass, replace
from itertools import combinations

from logic.features import Features, FeaturesJugador, Situacion
from logic.formato import coma, millones, pct
from logic.rules import (
    problemas_plantilla,
    saldo_proyectado,
    validar_ventas,
)
from logic.tipos import Factor, Recomendacion
from logic.valuation import (
    PerfilJugador,
    PrecioPunto,
    cambio_esperado,
    ep_marginal,
    jornadas_que_cuentan,
    mejor_once,
    perdida_ep,
    valor_para_mi,
)

VENDER = "vender"
EN_MERCADO = "en_mercado"
MANTENER = "mantener"

ANTES_ACTUALIZACION = "Véndelo antes de la próxima actualización de valores"
PUEDES_ESPERAR = "Puedes esperar a mañana"


@dataclass(frozen=True, slots=True)
class Senales:
    """Lo que D2 necesita de M1 y M3 para un jugador mío."""

    p_disponible: float
    p_titular: float
    pct_1d: float
    pct_7d: float
    techo_probable: bool


@dataclass(frozen=True, slots=True)
class Venta:
    """Un jugador mío evaluado."""

    jugador_id: int
    nombre: str
    posicion: str
    valor: int
    precio_venta_esperado: int
    valor_justo: int
    ganancia: int  # precio_venta_esperado − valor_justo
    ep_marginal_h: float
    clasificacion: str  # vender | en_mercado | mantener
    senales: tuple[str, ...]  # bajada | perdida_rol | prescindible | calendario
    ya_en_mercado: bool
    cuando: str | None
    confianza: float
    factores: tuple[Factor, ...]
    motivo: str  # el porqué, sobre todo para las "mantener"
    cambio_7d: float = 0.0  # fracción prevista (M3)


@dataclass(frozen=True, slots=True)
class ResultadoVentas:
    ventas: tuple[Venta, ...]  # todos mis jugadores evaluados
    recomendaciones: tuple[Recomendacion, ...]  # solo vender y poner en mercado
    alertas: tuple[str, ...]
    inputs: dict


@dataclass(frozen=True, slots=True)
class PlanVenta:
    jugadores: tuple[int, ...]
    ingreso: int
    perdida_ep_h: float  # pts del once en el horizonte (γ aplicado)
    valor_futuro_perdido: int  # Σ delta_7d esperado de los vendidos
    factores: tuple[Factor, ...]
    suficiente: bool = True  # False: ningún plan llega al objetivo


def precio_venta_esperado(
    perfil: PerfilJugador, precio: PrecioPunto, config: dict
) -> int:
    """Lo que se cobra por él, en euros de hoy: el juego puja ≈ su valor (el fin de
    ciclo no lo descuenta: el dinero cobrado se pierde igual que el jugador)."""
    factor = config["venta"]["factor_precio_juego"]
    return round(perfil.valor * factor)


def fuerza_calendario(
    j: FeaturesJugador, features: Features, config: dict
) -> tuple[float, int] | None:
    """(fuerza media de los rivales del horizonte, cuántos) o None sin partidos.
    Fuerza > 1 = rival que concede más a su posición = fácil."""
    rivales = [
        features.fuerza_rival.get((p.rival_id, j.posicion), 1.0)
        for p in j.proximos[: config["horizonte_jornadas"]]
        if not p.jugado
    ]
    if not rivales:
        return None
    return sum(rivales) / len(rivales), len(rivales)


def _detectar(
    perfil: PerfilJugador,
    marginal: float,
    precio_venta: int,
    sen: Senales,
    j: FeaturesJugador,
    features: Features,
    precio: PrecioPunto,
    config: dict,
) -> list[tuple[str, Factor]]:
    cfg = config["venta"]
    señales: list[tuple[str, Factor]] = []

    baja = sen.pct_7d <= -cfg["umbral_bajada"]
    if baja or sen.techo_probable:
        if baja and sen.techo_probable:
            texto = (
                "Está en su techo de valor y se espera que baje un "
                f"{pct(-sen.pct_7d, 1)} esta semana"
            )
        elif baja:
            texto = f"Se espera que baje un {pct(-sen.pct_7d, 1)} esta semana"
        else:
            texto = "Está en su techo de valor: es probable que deje de subir"
        evitado = max(0, -cambio_esperado(perfil.delta_7d, config))
        señales.append(("bajada", Factor(texto, evitado)))

    if sen.p_disponible <= 0:
        señales.append(
            ("perdida_rol", Factor("No puede jugar (lesión o sanción)", 0.0))
        )
    elif sen.p_titular < cfg["umbral_titularidad"]:
        señales.append(
            (
                "perdida_rol",
                Factor(
                    "Pierde la titularidad: solo un "
                    f"{sen.p_titular * 100:.0f} % de ser titular",
                    0.0,
                ),
            )
        )

    if marginal <= cfg["umbral_ep_prescindible"]:
        señales.append(
            (
                "prescindible",
                Factor(
                    f"No entra en tu once: aporta {coma(max(marginal, 0.0))} pts en "
                    f"las próximas {config['horizonte_jornadas']} jornadas "
                    "(dinero parado)",
                    float(precio_venta),
                ),
            )
        )

    calendario = fuerza_calendario(j, features, config)
    margen = config["mercado"]["margen_calendario"]
    if calendario is not None and calendario[0] <= 1 - margen:
        fuerza, n = calendario
        señales.append(
            (
                "calendario",
                Factor(
                    f"Calendario difícil: sus próximos {n} rivales conceden un "
                    f"{(1 - fuerza) * 100:.0f} % menos que la media",
                    0.0,
                ),
            )
        )
    return señales


def _por_importancia(
    señales: list[tuple[str, Factor]], clasificacion: str
) -> list[tuple[str, Factor]]:
    """Delante, la señal que decide: el informe solo enseña la primera. A quien solo se
    pone en el mercado lo pone ahí ser prescindible, no que baje un poco."""
    primera = "prescindible" if clasificacion == EN_MERCADO else None
    return sorted(señales, key=lambda s: s[0] != primera)


def _evaluar(
    perfil: PerfilJugador,
    mi_plantilla: list[PerfilJugador],
    sen: Senales,
    j: FeaturesJugador,
    features: Features,
    precio: PrecioPunto,
    ya_en_mercado: bool,
    config: dict,
) -> Venta:
    cfg = config["venta"]
    val = valor_para_mi(
        perfil, mi_plantilla, precio, config, jornadas_que_cuentan(features, config)
    )
    venta = precio_venta_esperado(perfil, precio, config)
    # Quien baja sigue bajando: en las jornadas en que se cuentan sus puntos pierde más
    # que en los 7 días de la predicción (`venta.factor_bajada`), sin pasar del mínimo.
    baja_7d = min(0, val.valor_financiero - perfil.valor)
    suelo = config["tendencia_valor"].get("valor_minimo", 0) - perfil.valor
    resto = max(round(cfg["factor_bajada"] * baja_7d), min(suelo, baja_7d)) - baja_7d
    valor_justo = val.valor_justo + resto
    ganancia = venta - valor_justo
    señales = _detectar(
        perfil, val.ep_marginal_h, venta, sen, j, features, precio, config
    )
    prescindible = any(k == "prescindible" for k, _ in señales)
    if ganancia >= cfg["umbral_venta"] and señales:
        clasificacion = VENDER
    elif cfg["liquidez_permanente"] and prescindible:
        clasificacion = EN_MERCADO
    else:
        clasificacion = MANTENER

    if clasificacion == VENDER:
        motivo = f"Cobrarías {millones(ganancia)} más de lo que vale para ti"
    elif clasificacion == EN_MERCADO:
        motivo = "Prescindible: tenerlo en el mercado da liquidez sin coste"
    elif señales and ganancia < 0:
        motivo = (
            f"Hay señales, pero vale {millones(-ganancia)} más para ti de lo que "
            "te darían"
        )
    elif señales:
        motivo = (
            f"Hay señales, pero la ganancia ({millones(ganancia)}) no llega al "
            f"umbral ({millones(cfg['umbral_venta'])})"
        )
    else:
        motivo = f"Sin señales de venta; aporta {coma(val.ep_marginal_h)} pts a tu once"
    if ya_en_mercado:
        motivo += " (ya en el mercado)"

    cuando = None
    if clasificacion != MANTENER:
        cuando = ANTES_ACTUALIZACION if sen.pct_1d < 0 else PUEDES_ESPERAR
    return Venta(
        jugador_id=perfil.jugador_id,
        nombre=j.nombre,
        posicion=perfil.posicion,
        valor=perfil.valor,
        precio_venta_esperado=venta,
        valor_justo=valor_justo,
        ganancia=ganancia,
        ep_marginal_h=val.ep_marginal_h,
        clasificacion=clasificacion,
        senales=tuple(k for k, _ in señales),
        ya_en_mercado=ya_en_mercado,
        cuando=cuando,
        confianza=perfil.confianza,
        factores=tuple(f for _, f in _por_importancia(señales, clasificacion)),
        motivo=motivo,
        cambio_7d=sen.pct_7d,
    )


def _ajustar_a_restricciones(
    ventas: list[Venta], mi_plantilla: list[PerfilJugador], config: dict
) -> list[Venta]:
    """Rebaja a "mantener" las ventas que dejarían la plantilla sin once válido o bajo
    los mínimos por posición. Primero se quitan las de menor ganancia. Después, los
    "en mercado" solo se quedan si, vendidos junto con el resto, tampoco rompen nada."""
    sin_cambios = {v.jugador_id: v for v in ventas}
    vender = sorted(
        (v for v in ventas if v.clasificacion == VENDER), key=lambda v: v.ganancia
    )
    while vender and validar_ventas(
        [v.jugador_id for v in vender], mi_plantilla, config
    ):
        quitada = vender.pop(0)
        sin_cambios[quitada.jugador_id] = replace(
            quitada,
            clasificacion=MANTENER,
            cuando=None,
            motivo="Venderlo dejaría tu plantilla sin once válido o bajo los "
            "mínimos por posición",
        )
    ids = [v.jugador_id for v in vender]
    candidatos = sorted(
        (v for v in ventas if v.clasificacion == EN_MERCADO),
        key=lambda v: (v.ep_marginal_h, v.jugador_id),
    )
    for v in candidatos:
        if validar_ventas([*ids, v.jugador_id], mi_plantilla, config):
            sin_cambios[v.jugador_id] = replace(
                v,
                clasificacion=MANTENER,
                cuando=None,
                motivo="Ponerlo a la venta arriesgaría tus mínimos por posición",
            )
        else:
            ids.append(v.jugador_id)
    return [sin_cambios[v.jugador_id] for v in ventas]


def _avisos_minimos_recomendados(
    ventas: list[Venta], mi_plantilla: list[PerfilJugador], config: dict
) -> list[str]:
    vendidas = {v.jugador_id for v in ventas if v.clasificacion == VENDER}
    avisos = []
    for posicion, recomendado in config["liga"]["minimos_recomendados"].items():
        salen = sum(
            1
            for p in mi_plantilla
            if p.jugador_id in vendidas and p.posicion == posicion
        )
        quedan = sum(1 for p in mi_plantilla if p.posicion == posicion) - salen
        if salen and quedan < recomendado:
            avisos.append(
                f"Si vendes, te quedarían {quedan} {posicion} (recomendado "
                f"{recomendado}): cuidado con las lesiones"
            )
    return avisos


def _recomendacion(v: Venta) -> Recomendacion:
    return Recomendacion(
        tipo="venta",
        accion="vender" if v.clasificacion == VENDER else "poner_en_mercado",
        jugador_id=v.jugador_id,
        importe=v.precio_venta_esperado,
        score=float(v.ganancia),
        confianza=v.confianza,
        factores=v.factores,
        detalle={
            "nombre": v.nombre,
            "posicion": v.posicion,
            "clasificacion": v.clasificacion,
            "valor": v.valor,
            "valor_justo": v.valor_justo,
            "ep_marginal_h": v.ep_marginal_h,
            "senales": list(v.senales),
            "ya_en_mercado": v.ya_en_mercado,
            "cuando": v.cuando,
            "cambio_7d": v.cambio_7d,
        },
    )


def evaluar_ventas(
    situacion: Situacion,
    perfiles: dict[int, PerfilJugador],
    senales: dict[int, Senales],
    features: Features,
    precio: PrecioPunto,
    config: dict,
) -> ResultadoVentas:
    """Evalúa a cada jugador mío (`perfiles`, con sus `senales` y features) y devuelve
    las ventas recomendadas y las puestas en mercado; las "mantener" quedan en
    `inputs` con su porqué."""
    mi_plantilla = list(perfiles.values())
    en_mercado = {
        o["jugador_id"]
        for o in situacion.mercado
        if situacion.mi_id is not None and o.get("vendedor_id") == situacion.mi_id
    }
    ventas = [
        _evaluar(
            perfil,
            mi_plantilla,
            senales[jid],
            features.jugadores[jid],
            features,
            precio,
            jid in en_mercado,
            config,
        )
        for jid, perfil in perfiles.items()
        if jid in senales and jid in features.jugadores
    ]
    ventas = _ajustar_a_restricciones(ventas, mi_plantilla, config)
    alertas = _avisos_minimos_recomendados(ventas, mi_plantilla, config)
    emitidas = sorted(
        (v for v in ventas if v.clasificacion != MANTENER),
        key=lambda v: (v.clasificacion != VENDER, -v.ganancia, v.jugador_id),
    )
    inputs = {
        "umbral_venta": config["venta"]["umbral_venta"],
        "jugadores": [
            {
                "jugador_id": v.jugador_id,
                "nombre": v.nombre,
                "clasificacion": v.clasificacion,
                "precio_venta_esperado": v.precio_venta_esperado,
                "valor_justo": v.valor_justo,
                "ganancia": v.ganancia,
                "ep_marginal_h": v.ep_marginal_h,
                "senales": list(v.senales),
                "ya_en_mercado": v.ya_en_mercado,
                "motivo": v.motivo,
            }
            for v in ventas
        ],
    }
    return ResultadoVentas(
        tuple(ventas),
        tuple(_recomendacion(v) for v in emitidas),
        tuple(alertas),
        inputs,
    )


def vender_para(
    objetivo: int,
    situacion: Situacion,
    perfiles: dict[int, PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    config: dict,
    excluir: Collection[int] = (),
) -> list[PlanVenta]:
    """HU-05: planes de venta para llegar a `objetivo` € de saldo (el saldo cuenta
    como `rules.saldo_proyectado`; sin saldo conocido, 0). El mejor primero, seguido de
    `alineacion.alternativas` alternativos. Los jugadores en `excluir` ya se van (otra
    recomendación los vende): ni se proponen ni cuentan en la plantilla de partida.

    Un plan es un conjunto de jugadores míos cuyo `precio_venta_esperado` suma al menos
    lo que falta, que deja un once válido y los `liga.minimos_posicion`. Se elige el de
    menor pérdida de EP del once (mi mejor once con la plantilla completa menos sin
    ellos, Σ γ^k en el horizonte) y, a igualdad, el de menor valor futuro perdido
    (Σ delta_7d, así se prefiere vender a quien va a bajar).

    Búsqueda exacta entre las combinaciones de 1 a `venta.max_ventas_plan` jugadores de
    los `venta.candidatos_plan` de menor aporte a mi once (EP marginal) entre los que se
    pueden vender solos sin romper mínimos ni once (si uno solo ya lo rompe, cualquier
    combinación con él también, así que no se pierde ninguna solución). Limitar a los de
    menor aporte es suficiente en la práctica, porque la pérdida de EP crece con el
    aporte; dentro del subconjunto es exacta: se recorren todas las combinaciones,
    descartando solo las que contienen otra ya suficiente (quitar a un jugador sobrante
    nunca aumenta la pérdida: es monótona).
    """
    cfg = config["venta"]
    falta = objetivo - (saldo_proyectado(situacion) or 0)
    if falta <= 0:
        return [
            PlanVenta(
                (),
                0,
                0.0,
                0,
                (
                    Factor(
                        "Tu saldo ya llega a esa cantidad: no hace falta vender", 0.0
                    ),
                ),
            )
        ]

    mis = [
        perfiles[j]
        for j in situacion.mis_jugadores
        if j in perfiles and j not in excluir
    ]
    once = mejor_once(mis, 0, config)
    exigir_completo = once is not None and once.completo
    vendibles = [
        p
        for p in mis
        if not problemas_plantilla(
            [q for q in mis if q is not p], config, exigir_completo, antes=mis
        )
    ]
    marginales = {p.jugador_id: ep_marginal(p, mis, config) for p in vendibles}
    candidatos = sorted(
        vendibles, key=lambda p: (marginales[p.jugador_id], p.jugador_id)
    )[: cfg["candidatos_plan"]]
    ingresos = {p.jugador_id: precio_venta_esperado(p, precio, config) for p in mis}

    planes: list[tuple[tuple[float, int, tuple[int, ...]], PlanVenta]] = []
    suficientes: list[frozenset[int]] = []
    for tamaño in range(1, cfg["max_ventas_plan"] + 1):
        for combo in combinations(candidatos, tamaño):
            ids = frozenset(p.jugador_id for p in combo)
            if any(previa <= ids for previa in suficientes):
                continue
            ingreso = sum(ingresos[i] for i in ids)
            if ingreso < falta:
                continue
            suficientes.append(ids)
            resto = [p for p in mis if p.jugador_id not in ids]
            if problemas_plantilla(resto, config, exigir_completo, antes=mis):
                continue
            perdida = perdida_ep(
                mis, ids, config, jornadas_que_cuentan(features, config)
            )
            futuro = round(sum(cambio_esperado(p.delta_7d, config) for p in combo))
            orden = tuple(sorted(ids))
            plan = PlanVenta(
                orden,
                ingreso,
                perdida,
                futuro,
                _factores_plan(orden, ingreso, falta, perdida, futuro, situacion,
                               features, config),
            )  # fmt: skip
            planes.append(((round(perdida, 9), futuro, orden), plan))

    if not planes:
        return [
            PlanVenta(
                (),
                0,
                0.0,
                0,
                (
                    Factor(
                        f"No se llega a {millones(objetivo)} vendiendo hasta "
                        f"{cfg['max_ventas_plan']} jugadores sin dejar tu plantilla "
                        "sin once válido o bajo los mínimos",
                        0.0,
                    ),
                ),
                suficiente=False,
            )
        ]
    planes.sort(key=lambda t: t[0])
    return [plan for _, plan in planes[: 1 + config["alineacion"]["alternativas"]]]


def plan_financiacion(
    falta: int,
    situacion: Situacion,
    perfiles: dict[int, PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    config: dict,
    excluir: Collection[int] = (),
) -> PlanVenta:
    """El mejor plan de venta para reunir `falta` € con los que se pagan pujas, si
    solo se cuenta el precio esperado menos `mercado.financiar.margen_venta` (por si
    se venden algo más baratos)."""
    margen = config["mercado"]["financiar"]["margen_venta"]
    bruto = math.ceil(falta / (1 - margen))
    sin_saldo = replace(situacion, saldo=0, saldo_futuro=0)
    return vender_para(bruto, sin_saldo, perfiles, features, precio, config, excluir)[0]


def coste_plan_venta(
    plan: PlanVenta,
    perfiles: dict[int, PerfilJugador],
    precio: PrecioPunto,
    config: dict,
) -> int:
    """Lo que se pierde al vender (€): sus puntos en el once en el horizonte, lo que
    se espera que suban (si se espera que bajen, venderlos es ganancia) y lo que se
    cobra por debajo de su valor. Las ventas se hacen se gane o no la puja: es un
    coste seguro frente a un beneficio esperado."""
    por_debajo = sum(
        perfiles[j].valor - precio_venta_esperado(perfiles[j], precio, config)
        for j in plan.jugadores
    )
    return (
        round(plan.perdida_ep_h * precio.euros_por_punto)
        + plan.valor_futuro_perdido
        + por_debajo
    )


def _factores_plan(
    ids: tuple[int, ...],
    ingreso: int,
    falta: int,
    perdida: float,
    futuro: int,
    situacion: Situacion,
    features: Features,
    config: dict,
) -> tuple[Factor, ...]:
    factores = [
        Factor(
            f"Ingresas {millones(ingreso)} (te faltaban {millones(falta)})",
            float(ingreso),
        ),
        Factor(
            f"Pierdes {coma(perdida)} pts esperados en tu once en las próximas "
            f"{config['horizonte_jornadas']} jornadas",
            -perdida,
        ),
    ]
    if futuro:
        factores.append(
            Factor(
                f"Su valor esperado a 7 días: {'+' if futuro > 0 else '-'}"
                f"{millones(futuro)}",
                float(futuro),
            )
        )
    puestos = {
        o["jugador_id"]
        for o in situacion.mercado
        if situacion.mi_id is not None and o.get("vendedor_id") == situacion.mi_id
    }

    def nombre(jid: int) -> str:
        j = features.jugadores.get(jid)
        return j.nombre if j else str(jid)

    ya = [nombre(i) for i in ids if i in puestos]
    poner = [nombre(i) for i in ids if i not in puestos]
    if ya:
        factores.append(Factor(f"Ya en el mercado: {', '.join(ya)}", 0.0))
    if poner:
        factores.append(Factor(f"Hay que ponerlos a la venta: {', '.join(poner)}", 0.0))
    return tuple(factores)
