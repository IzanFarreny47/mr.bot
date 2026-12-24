"""Valoración (plan C.3): cuánto vale un punto para mí y cuánto vale un jugador para mí.

Pura (sin BD ni red). Al acabar cada ciclo (`liga.fin_ciclo`: un reinicio que decidan
los managers, o el final de la temporada) se pierde todo (dinero, valor del equipo,
plantilla) y se reparte el premio, así que en las últimas jornadas del ciclo el dinero
sobrante vale menos que los puntos.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from logic.availability import PrediccionDisponibilidad
from logic.expected_points import PrediccionPuntos
from logic.features import FeaturesJugador
from logic.formato import coma, millones
from logic.market_trend import PrediccionValor
from logic.optimizer import CandidatoOnce, Once, mejores_onces
from logic.tipos import Factor, principales


@dataclass(frozen=True, slots=True)
class PrecioPunto:
    euros_por_punto: int
    valor_dinero: float  # 1 = el dinero vale lo normal; 0,1 = casi nada
    jornadas_restantes_mitad: int  # 0 = la próxima es la última de la mitad
    factores: tuple[Factor, ...]  # aportes en € por punto


@dataclass(frozen=True, slots=True)
class PerfilJugador:
    """Lo que la valoración necesita de un jugador (sale de M1, M2 y M3)."""

    jugador_id: int
    posicion: str
    valor: int  # euros
    delta_7d: int  # euros: cambio de valor esperado (M3)
    p_juega: float
    p20: float
    eps: tuple[float, ...]  # EP de cada jornada del horizonte (vacío = sin partidos)
    valor_inicio: int  # valor estimado al empezar la próxima jornada
    confianza: float = 1.0  # la menor de M1 y M2 (0-1)


@dataclass(frozen=True, slots=True)
class Valoracion:
    jugador_id: int
    valor_justo: int  # euros
    valor_financiero: int
    ep_marginal_h: float  # puntos que añade a mi mejor once en el horizonte
    valor_puntos: int
    factores: tuple[Factor, ...]  # aportes en euros


def fin_de_ciclo(config: dict, jornada_proxima: int) -> int:
    """Última jornada del ciclo en curso: `liga.fin_ciclo` mientras no se haya pasado
    (null o pasado: la última de la temporada). El ciclo lo deciden los managers de
    cada liga (p. ej. reiniciar a mitad de temporada), no Mister."""
    liga = config["liga"]
    fin = liga.get("fin_ciclo")
    if fin is not None and jornada_proxima <= fin:
        return fin
    return liga["jornadas_temporada"]


def _reinicio_antes_del_final(config: dict, jornada_proxima: int) -> bool:
    return fin_de_ciclo(config, jornada_proxima) < config["liga"]["jornadas_temporada"]


def precio_punto(
    config: dict, jornada_proxima: int, distancia_lider: int | None
) -> PrecioPunto:
    """€ que vale 1 punto esperado. Suben el valor competitivo y la cercanía al líder;
    y el dinero pierde valor linealmente en las últimas jornadas de cada mitad."""
    cfg = config["precio_punto"]
    liga = config["liga"]
    restantes = max(0, fin_de_ciclo(config, jornada_proxima) - jornada_proxima)
    rampa = cfg["rampa_jornadas"]
    if rampa <= 0 or restantes >= rampa:
        valor_dinero = 1.0
    else:
        final = cfg["valor_dinero_final"]
        valor_dinero = 1 - (1 - final) * (rampa - restantes) / rampa

    # El estilo de juego (logic/perfil.py) multiplica el precio entero del punto.
    base = (liga["dinero_por_punto"] + cfg["valor_competitivo"]) * cfg.get(
        "factor_estilo", 1.0
    )
    cerca = (
        distancia_lider is not None and distancia_lider <= cfg["distancia_cerca_lider"]
    )
    con_lider = base * (cfg["multiplicador_si_cerca_lider"] if cerca else 1)
    euros = round(con_lider / valor_dinero)

    factores: list[Factor] = []
    if cerca:
        quien = (
            "Vas líder"
            if distancia_lider == 0
            else f"Vas a {distancia_lider} pts del líder"
        )
        factores.append(Factor(f"{quien}: cada punto vale más", con_lider - base))
    if valor_dinero < 1:
        if _reinicio_antes_del_final(config, jornada_proxima):
            antes_de, para = "del reinicio", "el reinicio"
        else:
            antes_de, para = "del final de la temporada", "el final de la temporada"
        porcentaje = f"{valor_dinero * 100:.0f} %"
        if restantes == 0:
            texto = f"Última jornada antes {antes_de}"
        else:
            texto = f"Quedan {restantes + 1} jornadas para {para}"
        factores.append(
            Factor(
                f"{texto}: el dinero sobrante vale un {porcentaje}", euros - con_lider
            )
        )
    return PrecioPunto(euros, valor_dinero, restantes, tuple(factores))


def perfil_jugador(
    j: FeaturesJugador,
    disp: PrediccionDisponibilidad,
    pts: PrediccionPuntos,
    pred_valor: PrediccionValor,
    valor_inicio: int,
) -> PerfilJugador:
    """Perfil de valoración a partir de las predicciones de M1, M2 y M3."""
    return PerfilJugador(
        jugador_id=j.jugador_id,
        posicion=j.posicion,
        valor=pred_valor.valor,
        delta_7d=pred_valor.delta_7d,
        p_juega=disp.p_juega,
        p20=pts.p20,
        eps=tuple(e.ep for e in pts.ep_jornadas),
        valor_inicio=valor_inicio,
        confianza=min(disp.confianza, pts.confianza),
    )


def candidatos_jornada(perfiles: list[PerfilJugador], k: int) -> list[CandidatoOnce]:
    """Candidatos al once de la jornada `k` del horizonte (0 = la próxima). Quien no
    tiene partido esa jornada no puede puntuar: P(jugar) = 0."""
    return [
        CandidatoOnce(
            p.jugador_id,
            p.posicion,
            p.eps[k] if k < len(p.eps) else 0.0,
            p.p_juega if k < len(p.eps) else 0.0,
            p.p20,
            p.valor_inicio,
        )
        for p in perfiles
    ]


# Caché del mejor once de la ejecución en curso: la misma plantilla se evalúa decenas
# de veces (cada jugador contra mi plantilla sin él, ventas, ofertas...). Solo existe
# dentro de `cache_onces()`; fuera, cada llamada calcula y nada se guarda.
_cache: ContextVar[dict | None] = ContextVar("cache_onces", default=None)


@contextmanager
def cache_onces() -> Iterator[None]:
    """Memoriza `mejor_once` mientras dure el bloque (una ejecución del motor). La
    clave es el conjunto de IDs: en una ejecución cada ID tiene un único perfil."""
    token = _cache.set({})
    try:
        yield
    finally:
        _cache.reset(token)


def mejor_once(perfiles: list[PerfilJugador], k: int, config: dict) -> Once | None:
    """Mejor once de la jornada `k` del horizonte con esa plantilla, o None si no se
    puede formar ninguno."""
    cache = _cache.get()
    clave = None
    if cache is not None:
        ids = frozenset(p.jugador_id for p in perfiles)
        if len(ids) == len(perfiles):  # con IDs repetidos el conjunto no identifica
            clave = (ids, k)
            if clave in cache:
                return cache[clave]
    onces = mejores_onces(candidatos_jornada(perfiles, k), config, n=1)
    resultado = onces[0] if onces else None
    if clave is not None:
        cache[clave] = resultado
    return resultado


def ep_mejor_once(perfiles: list[PerfilJugador], k: int, config: dict) -> float:
    """Puntos esperados del mejor once de la jornada `k` (0 si no se puede formar)."""
    once = mejor_once(perfiles, k, config)
    return once.ep_total if once else 0.0


def ep_horizonte(
    perfil: PerfilJugador, config: dict, ks: Iterable[int] | None = None
) -> float:
    """EP del jugador en las jornadas `ks` (por defecto, todo el horizonte), descontado:
    Σ γ^k × EP_k (no el marginal). Puede ser negativo; quien lo necesite ≥ 0 lo
    acota."""
    gamma = config["descuento_jornadas"]
    if ks is None:
        ks = range(config["horizonte_jornadas"])
    return sum(gamma**k * perfil.eps[k] for k in ks if k < len(perfil.eps))


def perdida_ep(
    plantilla: list[PerfilJugador],
    quitar: Iterable[int],
    config: dict,
    ks: Iterable[int] | None = None,
) -> float:
    """Puntos que mi mejor once pierde al quitar de la `plantilla` a los jugadores
    `quitar` (IDs) en las jornadas `ks` (por defecto, todo el horizonte): Σ γ^k."""
    fuera = set(quitar)
    sin = [p for p in plantilla if p.jugador_id not in fuera]
    gamma = config["descuento_jornadas"]
    if ks is None:
        ks = range(config["horizonte_jornadas"])
    return sum(
        gamma**k * (ep_mejor_once(plantilla, k, config) - ep_mejor_once(sin, k, config))
        for k in ks
    )


def ep_marginal(
    jugador: PerfilJugador,
    mi_plantilla: list[PerfilJugador],
    config: dict,
    ks: Iterable[int] | None = None,
) -> float:
    """Puntos que `jugador` añade a mi mejor once en las jornadas `ks` (por defecto,
    todo el horizonte; Σ γ^k por jornada): mi mejor once con él menos mi mejor once sin
    él. Si ya es mío, se compara con mi plantilla sin él."""
    sin = [p for p in mi_plantilla if p.jugador_id != jugador.jugador_id]
    return perdida_ep([*sin, jugador], [jugador.jugador_id], config, ks)


def cambio_esperado(delta_7d: float, config: dict) -> int:
    """La subida o bajada esperada en 7 días con el peso del estilo de juego
    (`valoracion.peso_subidas` y `peso_bajadas`, de `logic/perfil.py`). La usan todas
    las decisiones que valoran ese cambio (compras y ventas): así lo miden igual."""
    pesos = config.get("valoracion", {})
    clave = "peso_subidas" if delta_7d >= 0 else "peso_bajadas"
    return round(delta_7d * pesos.get(clave, 1.0))


def valor_para_mi(
    jugador: PerfilJugador,
    mi_plantilla: list[PerfilJugador],
    precio: PrecioPunto,
    config: dict,
    ks: Sequence[int] | None = None,
) -> Valoracion:
    """`valor_justo = valor_dinero × (valor + peso × ΔV_7d) + EP_marginal × €/punto`
    (`peso`: `valoracion.peso_subidas` o `peso_bajadas`, del estilo de juego), con los
    puntos de las jornadas `ks` (por defecto, todo el horizonte).

    El valor de mercado también se multiplica por `valor_dinero`: tras el reinicio se
    pierde la plantilla, así que revenderla deja de valer."""
    marginal = ep_marginal(jugador, mi_plantilla, config, ks)
    jornadas = config["horizonte_jornadas"] if ks is None else len(ks)
    delta = cambio_esperado(jugador.delta_7d, config)
    financiero = round(precio.valor_dinero * (jugador.valor + delta))
    valor_puntos = round(marginal * precio.euros_por_punto)

    factores = [
        Factor(
            f"{coma(marginal, signo=True)} pts esperados sobre tu once en "
            f"{jornadas} jornadas",
            valor_puntos,
        ),
        Factor(
            f"Valor {millones(jugador.valor)} con "
            f"{'subida' if jugador.delta_7d >= 0 else 'bajada'} de "
            f"{millones(jugador.delta_7d)} esperada en 7 días",
            jugador.delta_7d * precio.valor_dinero,
        ),
    ]
    if delta != jugador.delta_7d:
        factores.append(
            Factor(
                "Tu estilo de juego pesa "
                + ("más" if abs(delta) > abs(jugador.delta_7d) else "menos")
                + (" las subidas" if jugador.delta_7d >= 0 else " las bajadas"),
                (delta - jugador.delta_7d) * precio.valor_dinero,
            )
        )
    if precio.valor_dinero < 1:
        factores.append(
            Factor(
                "El dinero pierde valor: la reventa vale menos",
                financiero - (jugador.valor + delta),
            )
        )
    return Valoracion(
        jugador_id=jugador.jugador_id,
        valor_justo=financiero + valor_puntos,
        valor_financiero=financiero,
        ep_marginal_h=marginal,
        valor_puntos=valor_puntos,
        factores=principales(factores),
    )
