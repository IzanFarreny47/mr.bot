"""M1: disponibilidad (plan C.2). Versión heurística; pura (sin BD ni red).

Salida: probabilidad de estar disponible, de ser titular y de jugar algún minuto,
y minutos esperados. `predecir` es la interfaz estable: un modelo entrenado
(regresión logística, v1.0) la reemplazará sin tocar a quien la llama.
Sin factor europeo ni de cambio de entrenador: no hay datos todavía.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.tiempo import dia_madrid
from logic.features import Features, FeaturesJugador
from logic.tipos import Factor, principales

_ESTADOS_BAJA = {"lesion", "sancion"}


@dataclass(frozen=True, slots=True)
class PrediccionDisponibilidad:
    jugador_id: int
    p_disponible: float  # 0-1: no lesionado ni sancionado
    p_titular: float  # 0-1: disponible y titular
    p_juega: float  # 0-1: juega algún minuto
    minutos_esperados: float  # 0-90
    confianza: float  # 0-1
    factores: tuple[Factor, ...]  # aportes en probabilidad


def _pct(x: float) -> str:
    return f"{x * 100:.0f} %"


def _p_disponible(j: FeaturesJugador, cfg: dict) -> float:
    if j.prob_disponible_externa is not None:
        return j.prob_disponible_externa
    if j.estado_externo in _ESTADOS_BAJA:
        return 0.0
    if j.estado_externo == "duda":
        return cfg["factor_duda"]
    return 1.0


def _p_titular_base(
    j: FeaturesJugador, cfg: dict
) -> tuple[float, list[tuple[str, float, float]]]:
    """Media ponderada de las señales que existan. Devuelve la probabilidad y la
    lista (nombre, peso normalizado, valor) de las señales usadas."""
    pesos = cfg["pesos"]
    candidatas = [
        ("alineacion", j.prob_titular_externa),
        ("titularidades", j.pct_titular_ult),
        ("minutos", j.pct_minutos_ult),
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
    return min(1.0, max(0.0, p))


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
            nombre = f"Disponible al {_pct(p_disp)}"
        vuelta = f" (vuelta: {j.vuelta_externa})" if j.vuelta_externa else ""
        factores.append(Factor(f"{nombre} según la fuente externa{vuelta}", p_disp - 1))

    p_tit, señales = _p_titular_base(j, cfg)
    for nombre, peso, valor in señales:
        if nombre == "alineacion":
            rol = j.rol_alineacion or "titular"
            texto = f"Alineación probable: {rol} ({_pct(valor)})"
        elif nombre == "titularidades":
            texto = f"Titular en el {_pct(valor)} de sus últimas jornadas"
        else:
            texto = f"Juega de media el {_pct(valor)} de los minutos"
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
    p_titular = p_disp * p_tit
    p_juega = p_disp * (p_tit + (1 - p_tit) * p_banquillo)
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

    factores.append(Factor(f"Probabilidad de jugar {_pct(p_juega)}", p_juega))
    return PrediccionDisponibilidad(
        jugador_id=j.jugador_id,
        p_disponible=p_disp,
        p_titular=p_titular,
        p_juega=p_juega,
        minutos_esperados=minutos,
        confianza=confianza,
        factores=principales(factores),
    )


def predecir_todos(
    features: Features, config: dict
) -> dict[int, PrediccionDisponibilidad]:
    return {jid: predecir(j, features, config) for jid, j in features.jugadores.items()}
