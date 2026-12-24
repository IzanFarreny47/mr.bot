"""M4: riesgo de un jugador (plan C.2). Versión heurística; pura.

`Riesgo = Σ w_c × R_c` con los pesos de `config["riesgo"]["pesos"]`, cada componente
entre 0 y 1. Solo cuentan (y los pesos se renormalizan sobre) los componentes que
aplican: `clausula` solo para mis jugadores y `salida` nunca, porque no hay datos de
mercado de clubes (se anota con valor 0 en los componentes). `predecir` es la
interfaz estable: un modelo entrenado la reemplazaría sin tocar a quien la llama.
"""

from __future__ import annotations

from dataclasses import dataclass

from logic.availability import PrediccionDisponibilidad
from logic.features import FeaturesJugador
from logic.formato import pct
from logic.market_trend import PrediccionValor
from logic.tipos import Factor, principales

_NOMBRES = {
    "lesion": "lesión",
    "rol": "rol",
    "valor": "valor",
    "clausula": "cláusula",
    "salida": "salida",
}


@dataclass(frozen=True, slots=True)
class PrediccionRiesgo:
    jugador_id: int
    total: float  # 0-1
    componentes: dict[str, float]  # cada uno 0-1 (los que no aplican, 0)
    factores: tuple[Factor, ...]  # aportes al total (peso renormalizado × componente)


def _lesion(j: FeaturesJugador, disp: PrediccionDisponibilidad) -> float:
    """1 si no puede jugar. Si no, `1 − P(disponible)` combinado con la fracción de
    jornadas de su equipo en que estuvo lesionado como un O probabilístico,
    `1 − (1 − a)(1 − b)`: una duda pesa más en quien ya acumula lesiones."""
    historial = j.jornadas_lesionado / j.jornadas_equipo if j.jornadas_equipo else 0.0
    if j.estado_externo == "sancion":
        return historial  # el partido que se pierde ya está en sus puntos esperados
    if disp.p_disponible == 0:
        return 1.0
    return 1 - disp.p_disponible * (1 - historial)


def _rol(j: FeaturesJugador, disp: PrediccionDisponibilidad) -> float:
    """Variabilidad de la titularidad: máxima si es titular la mitad de las veces,
    nula si siempre o nunca. Sin histórico, `1 − P(titular)`."""
    if j.pct_titular_ult is None:
        return 1 - disp.p_titular
    return 1 - abs(2 * j.pct_titular_ult - 1)


def _valor(j: FeaturesJugador, valor_pred: PrediccionValor, cfg: dict) -> float:
    """Volatilidad diaria del valor frente a la de referencia (sin historial, 0) y un
    extra si M3 marca techo probable."""
    riesgo = min(1.0, (j.volatilidad or 0.0) / cfg["volatilidad_ref"])
    if valor_pred.techo_probable:
        riesgo += cfg["extra_techo"]
    return min(1.0, riesgo)


def predecir(
    j: FeaturesJugador,
    disp: PrediccionDisponibilidad,
    valor_pred: PrediccionValor,
    riesgo_clausula: float | None,
    config: dict,
) -> PrediccionRiesgo:
    """Riesgo de `j`. `riesgo_clausula` es la probabilidad de que me lo roben en el
    horizonte (D4); `None` para jugadores que no son míos (el componente no aplica)."""
    cfg = config["riesgo"]
    componentes = {
        "lesion": _lesion(j, disp),
        "rol": _rol(j, disp),
        "valor": _valor(j, valor_pred, cfg),
        "clausula": riesgo_clausula or 0.0,
        "salida": 0.0,  # sin datos de mercado de clubes
    }
    aplican = [c for c in componentes if c != "salida"]
    if riesgo_clausula is None:
        aplican.remove("clausula")
    suma = sum(cfg["pesos"][c] for c in aplican)
    aportes = {
        c: cfg["pesos"][c] / suma * componentes[c] if suma > 0 else 0.0 for c in aplican
    }
    factores = [
        Factor(f"Riesgo de {_NOMBRES[c]}: {pct(componentes[c])}", a)
        for c, a in aportes.items()
        if a > 0
    ]
    return PrediccionRiesgo(
        jugador_id=j.jugador_id,
        total=min(1.0, sum(aportes.values())),
        componentes=componentes,
        factores=principales(factores),
    )


def predecir_todos(
    riesgos_clausula: dict[int, float],
    jugadores: dict[int, FeaturesJugador],
    disp: dict[int, PrediccionDisponibilidad],
    valores: dict[int, PrediccionValor],
    ids: list[int],
    config: dict,
) -> dict[int, PrediccionRiesgo]:
    """M4 de los `ids` que tienen features, disponibilidad y predicción de valor.
    Solo reciben riesgo de cláusula los que aparecen en `riesgos_clausula`."""
    return {
        jid: predecir(
            jugadores[jid], disp[jid], valores[jid], riesgos_clausula.get(jid), config
        )
        for jid in ids
        if jid in jugadores and jid in disp and jid in valores
    }


def motivos(pred: PrediccionRiesgo, config: dict, n: int = 2) -> list[str]:
    """Nombres de los `n` componentes que más pesan en el total, de mayor a menor."""
    pesos = config["riesgo"]["pesos"]
    aportes = {
        c: pesos[c] * v for c, v in pred.componentes.items() if v > 0 and c in pesos
    }
    return [_NOMBRES[c] for c in sorted(aportes, key=lambda c: -aportes[c])[:n]]
