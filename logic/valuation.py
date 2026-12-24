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
from datetime import datetime

from logic.availability import PrediccionDisponibilidad
from logic.expected_points import PrediccionPuntos
from logic.features import FeaturesJugador, fin_de_ciclo
from logic.formato import coma, millones
from logic.market_trend import PrediccionValor
from logic.optimizer import CandidatoOnce, Once, mejores_onces, multiplicador_capitan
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
    # Valor estimado al empezar las jornadas siguientes (k = 1, 2...): quien sube de 5M
    # deja de ser capitán ×3. Vacío = el de la próxima.
    valores_despues: tuple[int, ...] = ()
    # P(juega) en cada jornada (vacío = la de la próxima). Con la de la próxima para
    # todas, un sancionado un partido o un lesionado que vuelve en dos semanas no
    # entraba en ningún once del horizonte.
    p_juega_ks: tuple[float, ...] = ()

    def p_en(self, k: int) -> float:
        if k >= len(self.eps):
            return 0.0  # sin partido no puede puntuar
        return self.p_juega_ks[k] if k < len(self.p_juega_ks) else self.p_juega

    def valor_en(self, k: int) -> int:
        if k <= 0 or not self.valores_despues:
            return self.valor_inicio
        return self.valores_despues[min(k, len(self.valores_despues)) - 1]


@dataclass(frozen=True, slots=True)
class Valoracion:
    jugador_id: int
    valor_justo: int  # euros
    valor_financiero: int
    ep_marginal_h: float  # puntos que añade a mi mejor once en el horizonte
    valor_puntos: int
    factores: tuple[Factor, ...]  # aportes en euros


def _reinicio_antes_del_final(config: dict, jornada_proxima: int) -> bool:
    return fin_de_ciclo(config, jornada_proxima) < config["liga"]["jornadas_temporada"]


def _lucha_por_la_liga(distancia: int | None, cfg: dict) -> float:
    """El multiplicador entero (`multiplicador_si_cerca_lider`) empatado en cabeza, y
    baja en línea recta hasta 1 a `distancia_cerca_lider` puntos, por detrás o por
    delante. Antes era un escalón (a 30 puntos ×1,5 y a 31 ×1: por un punto cambiaban
    todas las pujas) y al líder se le daba siempre entero, aunque sacara 200 (auditoría
    2026-11-19, D-6)."""
    if distancia is None:
        return 1.0
    maxima = cfg["distancia_cerca_lider"]
    if maxima <= 0:
        cercania = 1.0 if distancia == 0 else 0.0
    else:
        cercania = max(0.0, 1 - abs(distancia) / maxima)
    return 1 + (cfg["multiplicador_si_cerca_lider"] - 1) * cercania


def precio_punto(
    config: dict, jornada_proxima: int, distancia_lider: int | None
) -> PrecioPunto:
    """€ que vale 1 punto esperado. `distancia_lider`: los puntos que me saca el líder
    o, en negativo, los que saco yo al segundo. Cuanto más apretada va la cabeza, más
    vale el punto (`_lucha_por_la_liga`). Y el dinero pierde valor linealmente en las
    últimas jornadas de cada mitad."""
    cfg = config["precio_punto"]
    liga = config["liga"]
    restantes = max(0, fin_de_ciclo(config, jornada_proxima) - jornada_proxima)
    rampa = cfg["rampa_jornadas"]
    if rampa <= 0 or restantes >= rampa:
        valor_dinero = 1.0
    else:
        final = cfg["valor_dinero_final"]
        valor_dinero = 1 - (1 - final) * (rampa - restantes) / rampa

    # Todo en euros de hoy. Lo que paga la liga por punto es dinero y pierde valor
    # como el resto (no se divide); el valor competitivo de un punto no se pierde con
    # el reinicio, así que en euros de hoy vale más cuando el dinero vale menos
    # (auditoría 2026-11-19, D-4). El estilo de juego (logic/perfil.py) multiplica el
    # precio entero del punto.
    estilo = cfg.get("factor_estilo", 1.0)
    base = (liga["dinero_por_punto"] + cfg["valor_competitivo"]) * estilo
    multiplicador = _lucha_por_la_liga(distancia_lider, cfg)
    con_lider = base * multiplicador
    euros = round(
        (liga["dinero_por_punto"] + cfg["valor_competitivo"] / valor_dinero)
        * estilo
        * multiplicador
    )

    factores: list[Factor] = []
    if multiplicador != 1:
        if distancia_lider > 0:
            quien = f"Vas a {distancia_lider} pts del líder"
        elif distancia_lider == 0:
            quien = "Vas empatado en cabeza"
        else:
            quien = f"Vas líder con solo {-distancia_lider} pts de ventaja"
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
    valores_despues: tuple[int, ...] = (),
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
        valores_despues=valores_despues,
        p_juega_ks=tuple(e.p_juega for e in pts.ep_jornadas),
    )


def candidatos_jornada(perfiles: list[PerfilJugador], k: int) -> list[CandidatoOnce]:
    """Candidatos al once de la jornada `k` del horizonte (0 = la próxima). Quien no
    tiene partido esa jornada (o ya lo jugó) no puede puntuar: P(jugar) = 0."""
    return [
        CandidatoOnce(
            p.jugador_id,
            p.posicion,
            p.eps[k] if k < len(p.eps) else 0.0,
            p.p_en(k),
            p.p20,
            p.valor_en(k),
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
    """Puntos esperados del mejor once de la jornada `k`. Si no se puede formar
    (falta gente disponible en alguna posición), el mejor once dejando huecos: así
    un jugador que falta nunca "vale" el once entero (antes daba 0 y su valor marginal
    era todo el once: 28-38M por jugadores de 0,17M, auditoría 2026-11-19, M4-3)."""
    once = mejor_once(perfiles, k, config)
    if once:
        return once.ep_total
    return _ep_once_con_huecos(perfiles, k, config)


def _ep_once_con_huecos(perfiles: list[PerfilJugador], k: int, config: dict) -> float:
    """EP del mejor once posible con los que hay, contando 0 en los puestos que no se
    pueden llenar: la mejor formación por posición, con el extra del mejor capitán
    entre los alineados (como en un once completo: si no, el que falta se llevaría
    también todo el extra del capitán)."""
    candidatos = [c for c in candidatos_jornada(perfiles, k) if c.p_juega > 0]
    por_posicion: dict[str, list[CandidatoOnce]] = {}
    for c in candidatos:
        por_posicion.setdefault(c.posicion, []).append(c)
    for lista in por_posicion.values():
        lista.sort(key=lambda c: -c.ep)
    minimo_capitan = config["alineacion"]["capitan_min_p_juega"]
    mejor = 0.0
    for formacion in config["liga"]["formaciones"]:
        defensas, medios, delanteros = (int(n) for n in formacion.split("-"))
        necesarios = {"POR": 1, "DEF": defensas, "MED": medios, "DEL": delanteros}
        once = [
            c for pos, n in necesarios.items() for c in por_posicion.get(pos, [])[:n]
        ]
        extra = max(
            (
                (multiplicador_capitan(c.valor_inicio, config) - 1) * c.ep
                for c in once
                if c.p_juega >= minimo_capitan and c.valor_inicio > 0
            ),
            default=0.0,
        )
        mejor = max(mejor, sum(c.ep for c in once) + extra)
    return mejor


def jornadas_que_cuentan(features, config: dict) -> range | None:
    """Las jornadas del horizonte que cuentan para un jugador que cambia de dueño
    ahora: todas (None) o, con la jornada en curso, desde la siguiente (antes compras,
    ventas y ofertas contaban también la que se está jugando: auditoría 2026-11-19,
    D-2)."""
    horizonte = config["horizonte_jornadas"]
    if getattr(features, "jornada_en_curso", False) and horizonte > 1:
        return range(1, horizonte)
    return None


def jornadas_de_puja(features, cierre: datetime | None, config: dict) -> range | None:
    """Las que cuentan para un fichaje del mercado: si su oferta se resuelve con la
    jornada ya empezada, a esa no llega (tras el último mercado se pujaba contando
    puntos que nunca serían míos)."""
    ks, horizonte = jornadas_que_cuentan(features, config), config["horizonte_jornadas"]
    inicio = getattr(features, "siguiente_inicio", None)
    if cierre is None or inicio is None or cierre < inicio:
        return ks
    primera = (ks[0] if ks is not None else 0) + 1
    return range(primera, horizonte) if primera < horizonte else ks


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


def valor_si_se_queda(
    jugador: PerfilJugador, valoracion: Valoracion, config: dict
) -> int:
    """El `valor_justo` de uno mío al decidir si se vende (D2, D5). Quien baja sigue
    bajando: en las jornadas en que se cuentan sus puntos pierde más que en los 7 días
    de la predicción (`venta.factor_bajada`), sin pasar del valor mínimo de Mister."""
    baja_7d = min(0, valoracion.valor_financiero - jugador.valor)
    suelo = config["tendencia_valor"].get("valor_minimo", 0) - jugador.valor
    baja = max(round(config["venta"]["factor_bajada"] * baja_7d), min(suelo, baja_7d))
    return valoracion.valor_justo + baja - baja_7d


def valor_para_mi(
    jugador: PerfilJugador,
    mi_plantilla: list[PerfilJugador],
    precio: PrecioPunto,
    config: dict,
    ks: Sequence[int] | None = None,
) -> Valoracion:
    """`valor_justo = (valor + peso × ΔV_7d) + EP_marginal × €/punto` (`peso`:
    `valoracion.peso_subidas` o `peso_bajadas`, del estilo de juego), con los puntos de
    las jornadas `ks` (por defecto, todo el horizonte).

    Todo en euros de hoy: el jugador se convierte en dinero 1:1 (se vende ≈ a su
    valor) y los dos se pierden igual en un reinicio, así que el fin de ciclo no
    descuenta el valor (sí lo pagado no lo descuenta nadie): solo sube el precio del
    punto (`precio_punto`). Antes se descontaba solo el valor del jugador y cualquier
    compra parecía perder dinero (auditoría 2026-11-19, D-1)."""
    marginal = ep_marginal(jugador, mi_plantilla, config, ks)
    jornadas = config["horizonte_jornadas"] if ks is None else len(ks)
    delta = cambio_esperado(jugador.delta_7d, config)
    financiero = round(jugador.valor + delta)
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
            jugador.delta_7d,
        ),
    ]
    if delta != jugador.delta_7d:
        factores.append(
            Factor(
                "Tu estilo de juego pesa "
                + ("más" if abs(delta) > abs(jugador.delta_7d) else "menos")
                + (" las subidas" if jugador.delta_7d >= 0 else " las bajadas"),
                delta - jugador.delta_7d,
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
