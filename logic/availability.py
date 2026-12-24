"""M1: disponibilidad (plan C.2). Versión heurística; pura (sin BD ni red).

Salida: probabilidad de estar disponible, de ser titular y de jugar algún minuto,
y minutos esperados. `predecir` es la interfaz estable: un modelo entrenado
(regresión logística, v1.0) la reemplazará sin tocar a quien la llama.
Sin factor europeo ni de cambio de entrenador: no hay datos todavía.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from datetime import date

from core.tiempo import dia_madrid
from logic.features import Features, FeaturesJugador, PartidoFuturo
from logic.formato import pct
from logic.tipos import Factor, principales
from logic.vueltas import fecha_vuelta, jornada_de_baja, vuelta_vencida

_ESTADOS_BAJA = {"lesion", "sancion"}
_P_MINIMA = 0.02  # para el logit: ni 0 ni 1 rotundos
_DELTA_7D_MAX = 0.5  # un cambio de valor mayor no dice más
_MILLON = 1_000_000
VARIABLES_CORRECCION = ("logit", "log_valor", "delta_7d", "ultima")


@dataclass(frozen=True, slots=True)
class PrediccionDisponibilidad:
    jugador_id: int
    p_disponible: float  # 0-1: no lesionado ni sancionado
    p_titular: float  # 0-1: disponible y titular
    p_juega: float  # 0-1: juega algún minuto
    minutos_esperados: float  # 0-90
    confianza: float  # 0-1
    factores: tuple[Factor, ...]  # aportes en probabilidad
    # P(juega) en las jornadas siguientes a la próxima: sin lo puntual de esta semana
    # (una duda, una sanción, la alineación probable), solo una lesión se arrastra.
    # Antes la de la próxima valía para las 4 del horizonte (auditoría 2026-11-19,
    # M2-4). None = la misma que `p_juega`.
    p_juega_despues: float | None = None
    # P(juega) de las primeras jornadas cuando no vale esa: un lesionado con fecha de
    # vuelta, una sanción de varios partidos o lo que ya es para la jornada siguiente.
    p_juega_jornadas: tuple[float, ...] = ()


def _p_disponible(j: FeaturesJugador, cfg: dict) -> float:
    """Según el estado de la fuente. Su porcentaje no se usa aquí: es la probabilidad
    de ser titular (coincide con la de la alineación probable, que ya entra en
    `p_titular`); usarlo también como "disponible" lo contaba dos veces y una
    "duda 0 %" no podía ni salir del banquillo (auditoría 2026-11-19, M1-5)."""
    if j.estado_externo in _ESTADOS_BAJA:
        return 0.0
    if j.estado_externo == "duda":
        return cfg["factor_duda"]
    return 1.0


def _parte_de_sano(
    j: FeaturesJugador, partido: PartidoFuturo, hoy: date, cfg: dict
) -> float:
    """Qué parte de lo que jugaría sano se espera de un lesionado en ese partido, según
    cuándo dice la fuente que vuelve. 0 si no lo dice (como hasta ahora)."""
    v = cfg["vuelta_lesion"]
    vuelta = fecha_vuelta(j.vuelta_externa, hoy, j.desde_externa)
    if vuelta_vencida(j.vuelta_externa, hoy, j.desde_externa):
        return v["cerca"]  # ya tenía que haber vuelto y sigue de baja
    if vuelta is not None and partido.inicio is not None:
        dias = (dia_madrid(partido.inicio) - vuelta).days
        if dias >= 0:
            return 1.0
        return v["cerca"] if dias >= -v["dias_cerca"] else v["lejos"]
    baja = jornada_de_baja(j.vuelta_externa)
    if baja is not None and partido.numero is not None:
        if partido.numero <= baja:
            return 0.0
        return v["jornada_siguiente"] if partido.numero == baja + 1 else 1.0
    return 0.0


def _suavizar(
    frecuencia: float | None, n: int, previa: float, k: float
) -> float | None:
    """Una frecuencia de las últimas `n` jornadas, con `k` jornadas ficticias de
    `previa`: 5 de 5 no es un 100 % seguro ni 0 de 5 un 0 % (con 0/1 rotundos, los de
    p=0 jugaban el 18 % y los de p=1 el 84 %: auditoría 2026-11-19, M1-3)."""
    if frecuencia is None:
        return None
    return (frecuencia * n + previa * k) / (n + k)


def _p_titular_base(
    j: FeaturesJugador, cfg: dict
) -> tuple[float, list[tuple[str, float, float]]]:
    """Media ponderada de las señales que existan. Devuelve la probabilidad y la
    lista (nombre, peso normalizado, valor) de las señales usadas."""
    pesos = cfg["pesos"]
    n = min(j.jornadas_equipo, cfg["ventana_frecuencias"])
    previa, k = cfg["p_titular_sin_datos"], cfg["jornadas_previas"]
    candidatas = [
        ("alineacion", j.prob_titular_externa),
        ("titularidades", _suavizar(j.pct_titular_ult, n, previa, k)),
        ("minutos", _suavizar(j.pct_minutos_ult, n, previa, k)),
    ]
    señales = [(n, pesos[n], v) for n, v in candidatas if v is not None]
    total = sum(p for _, p, _ in señales)
    if not señales or total <= 0:
        return cfg["p_titular_sin_datos"], []
    normalizadas = [(n, p / total, v) for n, p, v in señales]
    return sum(p * v for _, p, v in normalizadas), normalizadas


def _p_entra_banquillo(j: FeaturesJugador, cfg: dict) -> float:
    if j.pct_jugo_ult is None or j.pct_titular_ult is None or j.pct_titular_ult >= 1:
        return cfg["p_entra_banquillo_defecto"]
    p = (j.pct_jugo_ult - j.pct_titular_ult) / (1 - j.pct_titular_ult)
    n = min(j.jornadas_equipo, cfg["ventana_frecuencias"])
    p = _suavizar(p, n, cfg["p_entra_banquillo_defecto"], cfg["jornadas_previas"])
    return min(1.0, max(0.0, p))


def variables_correccion(p: float, j: FeaturesJugador) -> dict[str, float]:
    """Lo que afina la P(juega) de las señales: su logit, el valor (el mercado ya sabe
    quién cuenta para su entrenador), cómo se mueve y los puntos de la última."""
    p = min(1 - _P_MINIMA, max(_P_MINIMA, p))
    delta = j.delta_pct_7d or 0.0
    return {
        "logit": math.log(p / (1 - p)),
        "log_valor": math.log(j.valor / _MILLON),
        "delta_7d": max(-_DELTA_7D_MAX, min(_DELTA_7D_MAX, delta)),
        "ultima": j.puntos_ultima or 0.0,
    }


def corregir(p: float, j: FeaturesJugador, cfg: dict, con_fuente: bool) -> float:
    """P(juega) calibrada con lo que pasó (`disponibilidad.correccion`, pesos aparte
    con y sin alineación probable). Una baja (p = 0) no se toca."""
    correccion = cfg.get("correccion")
    if not correccion or p <= 0 or not j.valor:
        return p
    pesos = correccion["con_fuente" if con_fuente else "sin_fuente"]
    x = variables_correccion(p, j)
    z = pesos["constante"] + sum(pesos[v] * x[v] for v in VARIABLES_CORRECCION)
    return 1 / (1 + math.exp(-z))


def _fuente_vigente(contexto: Features, cfg: dict) -> bool:
    fecha = contexto.fecha_datos_externos
    if fecha is None:
        return False
    return (dia_madrid(contexto.fecha_corte) - fecha).days <= cfg["dias_validez_fuente"]


def predecir(
    j: FeaturesJugador, contexto: Features, config: dict
) -> PrediccionDisponibilidad:
    cfg = config["disponibilidad"]
    factores: list[Factor] = []

    p_disp = _p_disponible(j, cfg)
    if p_disp < 1:
        if j.estado_externo in _ESTADOS_BAJA and j.prob_disponible_externa is None:
            nombre = "Lesionado" if j.estado_externo == "lesion" else "Sancionado"
        else:
            nombre = f"Disponible al {pct(p_disp)}"
        vuelta = f" (vuelta: {j.vuelta_externa})" if j.vuelta_externa else ""
        factores.append(Factor(f"{nombre} según la fuente externa{vuelta}", p_disp - 1))

    p_tit, señales = _p_titular_base(j, cfg)
    for nombre, peso, valor in señales:
        if nombre == "alineacion":
            rol = j.rol_alineacion or "titular"
            texto = f"Alineación probable: {rol} ({pct(valor)})"
        elif nombre == "titularidades":
            texto = f"Titular en el {pct(valor)} de sus últimas jornadas"
        else:
            texto = f"Juega de media el {pct(valor)} de los minutos"
        factores.append(Factor(texto, peso * valor))
    if not señales:
        factores.append(
            Factor("Sin historial: probabilidad de titular por defecto", p_tit)
        )

    # La alineación probable ya sabe que vuelve de lesión: penalizarlo otra vez lo
    # contaría dos veces (Raphinha: titular al 90 % según la fuente, 43 % con ambos).
    if (
        j.prob_titular_externa is None
        and j.jornadas_desde_lesion is not None
        and j.jornadas_desde_lesion <= cfg["jornadas_vuelta_lesion"]
    ):
        ajustada = p_tit * cfg["factor_vuelta_lesion"]
        factores.append(Factor("Vuelve de lesión", ajustada - p_tit))
        p_tit = ajustada

    p_banquillo = _p_entra_banquillo(j, cfg)
    p_señales = p_disp * (p_tit + (1 - p_tit) * p_banquillo)
    p_juega = corregir(p_señales, j, cfg, j.prob_titular_externa is not None)
    p_titular = min(p_disp * p_tit, p_juega)
    if abs(p_juega - p_señales) >= 0.005:
        factores.append(
            Factor("Por su valor, su tendencia y su última", p_juega - p_señales)
        )
    minutos = (
        p_titular * cfg["minutos_titular"]
        + (p_juega - p_titular) * cfg["minutos_suplente"]
    )

    vigente = _fuente_vigente(contexto, cfg)
    confianza = min(1.0, j.jornadas_equipo / cfg["jornadas_confianza_plena"])
    if not vigente:
        confianza *= cfg["confianza_sin_fuente"]
        factores.append(
            Factor("Sin datos externos recientes", -(1 - cfg["confianza_sin_fuente"]))
        )
    confianza = max(cfg["confianza_minima"], confianza)

    # Las jornadas siguientes: sin la duda o la sanción de esta semana ni su
    # alineación probable (solo una lesión sigue).
    # Una sanción con fecha de vuelta (de varios partidos) también se arrastra.
    arrastra = j.estado_externo == "lesion" or (
        j.estado_externo == "sancion" and bool(j.vuelta_externa)
    )
    p_disp_despues = p_disp if arrastra else 1.0
    tit_despues, _ = _p_titular_base(
        dataclasses.replace(j, prob_titular_externa=None), cfg
    )
    p_juega_despues = corregir(
        p_disp_despues * (tit_despues + (1 - tit_despues) * p_banquillo), j, cfg, False
    )

    por_jornada: tuple[float, ...] = ()
    if j.estado_externo == "lesion" and j.vuelta_externa and "vuelta_lesion" in cfg:
        sano = corregir(tit_despues + (1 - tit_despues) * p_banquillo, j, cfg, False)
        hoy = dia_madrid(contexto.fecha_corte)
        por_jornada = (
            p_juega,
            *(sano * _parte_de_sano(j, p, hoy, cfg) for p in j.proximos[1:]),
        )
    elif j.estado_externo == "sancion" and j.sancion_despues:
        por_jornada = (p_juega,) + (0.0,) * j.sancion_despues
    elif j.estado_externo == "duda" and contexto.jornada_en_curso:
        # Con la jornada en curso, la fuente ya habla de la siguiente.
        siguiente = j.proximos[1].numero if len(j.proximos) > 1 else None
        if siguiente is not None and jornada_de_baja(j.vuelta_externa) == siguiente:
            por_jornada = (p_juega, p_juega_despues * p_disp)

    factores.append(Factor(f"Probabilidad de jugar {pct(p_juega)}", p_juega))
    return PrediccionDisponibilidad(
        jugador_id=j.jugador_id,
        p_disponible=p_disp,
        p_titular=p_titular,
        p_juega=p_juega,
        minutos_esperados=minutos,
        confianza=confianza,
        factores=principales(factores),
        p_juega_despues=p_juega_despues,
        p_juega_jornadas=por_jornada,
    )


def predecir_todos(
    features: Features, config: dict
) -> dict[int, PrediccionDisponibilidad]:
    return {jid: predecir(j, features, config) for jid, j in features.jugadores.items()}
