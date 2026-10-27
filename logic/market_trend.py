"""M3: predicción de la variación de valor (plan C.2). Versión heurística; pura.

`predecir` es la interfaz estable: un modelo entrenado (LightGBM, v1.0) la
reemplazará sin tocar a quien la llama. Sin término de popularidad: no hay datos.
Los pesos de `config["tendencia_valor"]` son provisionales hasta calibrarlos con el
histórico de valores.
"""

from __future__ import annotations

from dataclasses import dataclass

from logic.availability import PrediccionDisponibilidad
from logic.expected_points import PrediccionPuntos
from logic.features import Features, FeaturesJugador
from logic.tipos import Factor, principales

_ESTADOS_BAJA = {"lesion", "sancion"}
_DIAS_SEMANA = 7


@dataclass(frozen=True, slots=True)
class PrediccionValor:
    jugador_id: int
    valor: int  # euros, el actual
    pct_1d: float  # fracción: 0,01 = 1 %
    pct_7d: float
    delta_1d: int  # euros: round(valor × pct)
    delta_7d: int
    tendencia: str  # subida_fuerte | sube | estancado | baja | bajada_picado
    techo_probable: bool
    suelo_probable: bool
    confianza: float  # 0-1
    factores: tuple[Factor, ...]  # aportes en fracción de valor


def _pct(x: float) -> str:
    return f"{abs(x) * 100:.1f}".replace(".", ",") + " %"


def _signo(x: float, unidad: str) -> str:
    return f"{x:+.1f}".replace(".", ",") + f" {unidad}"


def _tendencia(pct_1d: float, umbrales: dict) -> str:
    if pct_1d >= umbrales["subida_fuerte"] / 100:
        return "subida_fuerte"
    if pct_1d >= umbrales["sube"] / 100:
        return "sube"
    if pct_1d <= umbrales["bajada_picado"] / 100:
        return "bajada_picado"
    if pct_1d <= umbrales["baja"] / 100:
        return "baja"
    return "estancado"


def _sorpresa(
    j: FeaturesJugador, mu_partido: float | None, contexto: Features, cfg: dict
) -> tuple[float, float] | None:
    """(puntos de sorpresa, días desde el fin de la jornada) si aún cuenta."""
    fin = contexto.ultima_jornada_fin
    if fin is None or j.puntos_ultima is None or mu_partido is None:
        return None
    dias = (contexto.fecha_corte - fin).days
    if dias > cfg["dias_efecto_jornada"]:
        return None
    return j.puntos_ultima - mu_partido, dias


def predecir(
    j: FeaturesJugador,
    mu_partido: float | None,
    disp_hoy: PrediccionDisponibilidad | None,
    disp_ayer: PrediccionDisponibilidad | None,
    estado_ayer: str | None,
    contexto: Features,
    config: dict,
) -> PrediccionValor:
    cfg = config["tendencia_valor"]
    minima = config["disponibilidad"]["confianza_minima"]
    if j.valor is None:
        return PrediccionValor(
            j.jugador_id, 0, 0.0, 0.0, 0, 0, "estancado", False, False, minima, ()
        )

    factores: list[Factor] = []

    def sumar(descripcion: str, aporte: float) -> float:
        if aporte:
            factores.append(Factor(descripcion, aporte))
        return aporte

    ayer = j.delta_pct_1d or 0.0
    media_3d = (j.delta_pct_3d or 0.0) / 3
    inercia = sumar(
        f"Inercia: {'subió' if ayer >= 0 else 'bajó'} un {_pct(ayer)} ayer",
        cfg["peso_ayer"] * ayer,
    )
    inercia += sumar(
        f"Inercia de los últimos 3 días ({_signo(media_3d * 100, '%')} al día)",
        cfg["peso_media_3d"] * media_3d,
    )

    # Sorpresa por día de la semana: decae y se acaba a los `dias_efecto_jornada`.
    sorpresa_dias = [0.0] * _DIAS_SEMANA
    sorpresa = _sorpresa(j, mu_partido, contexto, cfg)
    if sorpresa is not None:
        puntos, dias = sorpresa
        sorpresa_dias = [
            cfg["peso_sorpresa"] * puntos * cfg["decae_efecto_jornada"] ** (dias + k)
            if dias + k <= cfg["dias_efecto_jornada"]
            else 0.0
            for k in range(_DIAS_SEMANA)
        ]
        texto = "por encima" if puntos >= 0 else "por debajo"
        sumar(
            f"Jornada {texto} de lo esperado ({_signo(puntos, 'pts')})",
            sorpresa_dias[0],
        )

    puntual = 0.0  # cambios de rol y bajas nuevas: un solo golpe, no cada día

    if disp_hoy is not None and disp_ayer is not None:
        cambio = disp_hoy.p_titular - disp_ayer.p_titular
        pp = _signo(cambio * 100, "pp")
        quien = "titular" if cambio >= 0 else "suplente"
        puntual += sumar(
            f"Ahora es {quien} probable ({pp})", cfg["peso_titularidad"] * cambio
        )

    if j.estado_externo in _ESTADOS_BAJA and estado_ayer not in _ESTADOS_BAJA:
        nombre = "Nueva lesión" if j.estado_externo == "lesion" else "Nueva sanción"
        puntual += sumar(nombre, -cfg["peso_lesion"])

    tope = cfg["max_pct_dia"]
    pct_1d = max(-tope, min(tope, inercia + sorpresa_dias[0] + puntual))
    pct_7d = (
        sum(inercia * cfg["amortiguacion"] ** k for k in range(_DIAS_SEMANA))
        + sum(sorpresa_dias)
        + puntual
    )

    techo = (
        j.dist_max is not None
        and j.dist_max <= cfg["techo_dist_max"]
        and (j.racha or 0) > 0
        and pct_1d < media_3d
    )
    suelo = (
        j.valor_min_365 is not None
        and j.valor <= j.valor_min_365 * (1 + cfg["suelo_dist_min"])
        and (j.racha or 0) < 0
        and pct_1d > media_3d
    )

    confianza = 1 / (1 + (j.volatilidad or 0.0) / cfg["volatilidad_ref"])
    if j.delta_pct_7d is None:
        confianza *= cfg["confianza_pocos_datos"]
    confianza = max(minima, confianza)

    return PrediccionValor(
        jugador_id=j.jugador_id,
        valor=j.valor,
        pct_1d=pct_1d,
        pct_7d=pct_7d,
        delta_1d=round(j.valor * pct_1d),
        delta_7d=round(j.valor * pct_7d),
        tendencia=_tendencia(pct_1d, config["tendencia_umbrales_pct_dia"]),
        techo_probable=techo,
        suelo_probable=suelo,
        confianza=confianza,
        factores=principales(factores),
    )


def predecir_todos(
    features_hoy: Features,
    features_ayer: Features | None,
    puntos: dict[int, PrediccionPuntos],
    disp_hoy: dict[int, PrediccionDisponibilidad],
    disp_ayer: dict[int, PrediccionDisponibilidad] | None,
    config: dict,
) -> dict[int, PrediccionValor]:
    """`features_ayer` y `disp_ayer` son lo mismo calculado con corte un día antes;
    sin ellos, o si ayer no había datos externos, no hay términos de cambio
    (titularidad y lesión nueva): todo parecería nuevo."""
    if features_ayer is None or features_ayer.fecha_datos_externos is None:
        features_ayer, disp_ayer = None, None
    resultado = {}
    for jid, j in features_hoy.jugadores.items():
        pp = puntos.get(jid)
        ayer = features_ayer.jugadores.get(jid) if features_ayer is not None else None
        resultado[jid] = predecir(
            j,
            pp.mu_partido if pp is not None else None,
            disp_hoy.get(jid),
            disp_ayer.get(jid) if disp_ayer is not None else None,
            # Sin features de ayer no se puede saber si la baja es nueva.
            ayer.estado_externo if ayer is not None else j.estado_externo,
            features_hoy,
            config,
        )
    return resultado
