"""M2: puntos esperados (plan C.2). Versión heurística; pura (sin BD ni red).

`predecir` es la interfaz estable: un modelo entrenado la reemplazará sin tocar a
quien la llama.

Limitación: se usa la misma `p_juega` de M1 en todas las jornadas del horizonte
(M1 solo conoce el estado de hoy).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from logic.availability import PrediccionDisponibilidad
from logic.features import Features, FeaturesJugador, fin_de_ciclo, horizonte_maximo
from logic.formato import coma
from logic.tipos import Factor, principales

_ITERACIONES_CUANTIL = 80


@dataclass(frozen=True, slots=True)
class EPJornada:
    jornada_id: int
    numero: int | None
    rival_id: int
    local: bool | None
    mu: float  # puntos si juega
    ep: float  # p_juega × mu
    jugado: bool = False  # partido adelantado que ya se jugó (ep = 0)
    p_juega: float = 0.0  # la de esa jornada (un sancionado vuelve a la siguiente)


@dataclass(frozen=True, slots=True)
class PrediccionPuntos:
    jugador_id: int
    mu_partido: float  # puntos por partido jugado, suavizados y con forma
    ep_jornadas: tuple[EPJornada, ...]
    ep_proxima: float  # 0 si no hay próximos partidos
    ep_horizonte: float  # Σ γ^(k−1) EP_k sobre las próximas H jornadas
    p20: float  # cuantiles de los puntos de la próxima jornada
    p80: float
    confianza: float  # 0-1
    factores: tuple[Factor, ...]  # aportes en puntos


def _cdf_mezcla(
    x: float, p_juega: float, mu: float, sigma: float, minimo: float
) -> float:
    """P(puntos ≤ x): 0 si no juega; si juega, normal(mu, sigma) con suelo."""
    no_juega = (1 - p_juega) * (x >= 0)
    if x < minimo:
        return no_juega
    if sigma <= 0:
        juega = float(x >= mu)
    else:
        juega = 0.5 * (1 + math.erf((x - mu) / (sigma * math.sqrt(2))))
    return no_juega + p_juega * juega


def _cuantil(q: float, p_juega: float, mu: float, sigma: float, minimo: float) -> float:
    """Menor x con P(puntos ≤ x) ≥ q, por bisección (sin scipy)."""
    bajo = min(minimo, 0.0)
    alto = max(mu + 8 * sigma, 0.0) + 1
    for _ in range(_ITERACIONES_CUANTIL):
        medio = (bajo + alto) / 2
        if _cdf_mezcla(medio, p_juega, mu, sigma, minimo) >= q:
            alto = medio
        else:
            bajo = medio
    return round(float(max(alto, minimo)), 6) + 0.0


# Desde aquí los puntos suben con cada millón: con el logaritmo solo, a los de más de
# 20M se les quitaban casi 3 puntos por partido (2026-12-24).
_CARO_DESDE_M = 12.0


def millones_caros(millones: float) -> float:
    return max(0.0, millones - _CARO_DESDE_M)


def previa(j: FeaturesJugador, cfg: dict) -> float | None:
    """Puntos por partido jugado que se esperan de alguien de su precio y su posición
    (`puntos_esperados.previa_precio`): dice bastante más que la media de la posición.
    None sin valor o sin configurar."""
    pesos = cfg.get("previa_precio")
    if not pesos or not j.valor:
        return None
    millones = j.valor / 1_000_000
    return (
        pesos["constante"]
        + pesos["log_valor"] * math.log(millones)
        + pesos.get("millon_caro", 0.0) * millones_caros(millones)
        + pesos.get(j.posicion, 0.0)
    )


def predecir(
    j: FeaturesJugador,
    disp: PrediccionDisponibilidad,
    contexto: Features,
    config: dict,
) -> PrediccionPuntos:
    cfg = config["puntos_esperados"]
    gamma = config["descuento_jornadas"]
    horizonte = config["horizonte_jornadas"]
    lejos = horizonte_maximo(config)
    k = cfg["prior_partidos"]

    pos = contexto.medias_posicion.get(j.posicion)
    if pos is not None:
        media_pos, sd_pos = pos.media, pos.desviacion
    elif contexto.medias_posicion:
        medias = [m.media for m in contexto.medias_posicion.values()]
        media_pos = sum(medias) / len(medias)
        sds = [m.desviacion for m in contexto.medias_posicion.values()]
        sds = [s for s in sds if s is not None]
        sd_pos = sum(sds) / len(sds) if sds else None
    else:
        # Al empezar la temporada aún no hay medias por posición: sin esto todo se
        # acercaba a 0 (en la J3, 0,65 pts de media frente a 4,1 reales: auditoría
        # 2026-11-19, M2-7). Se usa una media de liga por defecto.
        media_pos, sd_pos = cfg["media_sin_datos"], None

    por_precio = previa(j, cfg)
    if por_precio is not None:
        media_pos = por_precio
    grupo = "su posición" if por_precio is None else "los de su precio"

    factores: list[Factor] = []
    if j.partidos and j.media_partido is not None:
        base = (j.partidos * j.media_partido + k * media_pos) / (j.partidos + k)
        if j.partidos < k:
            factores.append(
                Factor(
                    f"Pocos partidos: se tira hacia la media de {grupo}",
                    base - j.media_partido,
                )
            )
    else:
        base = media_pos
        factores.append(Factor(f"Sin partidos: se usa la media de {grupo}", base))

    mu = base
    if j.ewma is not None and j.media_jornada and j.media_jornada > 0:
        ratio = min(cfg["forma_max"], max(cfg["forma_min"], j.ewma / j.media_jornada))
        mu = base * (1 + cfg["peso_forma"] * (ratio - 1))
        if mu != base:
            texto = "Forma reciente" if mu > base else "Mala forma reciente"
            factores.append(
                Factor(f"{texto} ({coma(mu - base, signo=True)} pts)", mu - base)
            )

    sd_j = j.desviacion
    if sd_j is not None and sd_pos is not None:
        sigma = (j.partidos * sd_j + k * sd_pos) / (j.partidos + k)
    else:
        sigma = sd_pos if sd_pos is not None else (sd_j or 0.0)

    jornadas = []
    mu_proxima = mu
    # Lo que se juegue después del fin del ciclo (un reinicio) ya no es mío: no cuenta
    # (auditoría 2026-11-19, U4).
    numero = contexto.proxima_numero or (j.proximos[0].numero if j.proximos else None)
    fin = fin_de_ciclo(config, numero) if numero is not None else None
    for i, p in enumerate(j.proximos[:lejos]):
        if fin is not None and p.numero is not None and p.numero > fin:
            break
        f_pos = contexto.factor_local.get(j.posicion, 1.0)
        f_loc = 1.0 if p.local is None else (f_pos if p.local else 2 - f_pos)
        fuerza = contexto.fuerza_rival.get((p.rival_id, j.posicion), 1.0)
        f_rival = 1 + cfg["peso_rival"] * (fuerza - 1)
        mu_k = mu * f_rival * f_loc
        # La duda o la sanción de esta semana solo cuenta para la próxima (k = 0). Un
        # partido adelantado que ya se jugó no puede dar puntos otra vez.
        if p.jugado:
            p_k = 0.0
        elif i == 0 or disp.p_juega_despues is None:
            p_k = disp.p_juega
        elif i < len(disp.p_juega_jornadas):
            p_k = disp.p_juega_jornadas[i]
        else:
            p_k = disp.p_juega_despues
        jornadas.append(
            EPJornada(
                p.jornada_id,
                p.numero,
                p.rival_id,
                p.local,
                mu_k,
                p_k * mu_k,
                p.jugado,
                p_k,
            )
        )
        if i == 0 and not p.jugado:
            mu_proxima = mu_k
            if f_rival != 1.0:
                tipo = "débil" if f_rival > 1 else "fuerte"
                factores.append(
                    Factor(
                        f"Rival {tipo} para su posición ({(f_rival - 1) * 100:+.0f} %)",
                        mu * (f_rival - 1) * f_loc,
                    )
                )
            if p.local is not None and f_loc != 1.0:
                factores.append(
                    Factor(
                        "Juega en casa" if p.local else "Juega fuera",
                        mu * f_rival * (f_loc - 1),
                    )
                )

    ep_proxima = jornadas[0].ep if jornadas else 0.0
    ep_horizonte = sum(gamma**i * e.ep for i, e in enumerate(jornadas[:horizonte]))
    proxima_jugada = bool(jornadas) and jornadas[0].jugado
    if proxima_jugada:
        factores.append(Factor("Su partido de la próxima jornada ya se jugó", -mu))
    if jornadas and not proxima_jugada and disp.p_juega < 1:
        factores.append(
            Factor(
                f"Probabilidad de jugar {disp.p_juega * 100:.0f} %",
                ep_proxima - mu_proxima,
            )
        )

    if jornadas and not proxima_jugada:
        suelo = cfg["puntos_minimos"]
        p20 = _cuantil(0.2, disp.p_juega, mu_proxima, sigma, suelo)
        p80 = _cuantil(0.8, disp.p_juega, mu_proxima, sigma, suelo)
    else:
        p20 = p80 = 0.0

    # Confianza de M1 × fracción de los partidos que dan confianza plena, con el
    # mismo suelo que M1: un fichaje sin partidos no debe quedar descartado del todo.
    confianza = max(
        config["disponibilidad"]["confianza_minima"],
        disp.confianza * min(1.0, j.partidos / cfg["partidos_confianza_plena"]),
    )
    return PrediccionPuntos(
        jugador_id=j.jugador_id,
        mu_partido=mu,
        ep_jornadas=tuple(jornadas),
        ep_proxima=ep_proxima,
        ep_horizonte=ep_horizonte,
        p20=p20,
        p80=p80,
        confianza=confianza,
        factores=principales(factores),
    )


def predecir_todos(
    features: Features,
    disponibilidades: dict[int, PrediccionDisponibilidad],
    config: dict,
) -> dict[int, PrediccionPuntos]:
    return {
        jid: predecir(j, disponibilidades[jid], features, config)
        for jid, j in features.jugadores.items()
    }
