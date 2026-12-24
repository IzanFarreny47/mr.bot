"""M3: predicción de la variación de valor (plan C.2). Pura.

`predecir` es la interfaz estable: otro modelo la puede reemplazar sin tocar a quien
la llama. Sin término de popularidad: no hay datos.

La inercia es un modelo lineal (Fase 7) con pesos propios a 1 y a 7 días
(`tendencia_valor.pesos_1d` y `pesos_7d`), calibrados con el histórico de valores por
`python main.py calibrar` (`core/backtest_valor.py`), que usa estas mismas
`variables_valor` e `inercia`. Los pesos van por franja de precio
(`tendencia_valor.franjas_valor`): un jugador de 20M y uno de 300.000 € no se mueven
igual, y con unos pesos para todos los baratos mandaban sobre los caros. En Mister el
valor tiene mucha inercia, y más al bajar que al subir. Encima se suman la sorpresa de
la última jornada (en euros por punto: el mercado paga los puntos parecido valga lo que
valga el jugador) y los cambios de rol y las bajas nuevas, que el histórico de valores
solo no ve.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from core.tiempo import dia_madrid
from logic.availability import PrediccionDisponibilidad
from logic.features import Features, FeaturesJugador
from logic.formato import coma, pct
from logic.tipos import Factor, principales
from logic.vueltas import fecha_desde

_ESTADOS_BAJA = {"lesion", "sancion"}
_DIAS_SEMANA = 7
# Variables del modelo lineal de la inercia (más "constante" en los pesos). La racha
# se acota a ±`_RACHA_MAX` días y se pasa a fracción.
VARIABLES = (
    "d1",  # cambio de ayer a hoy (fracción)
    "d3",  # cambio en 3 días
    "d7",  # cambio en 7 días
    "d1_sube",  # d1 si sube, 0 si baja: subir y bajar no pesan igual
    "racha",  # días seguidos en la misma dirección / _RACHA_MAX
    "volatilidad",  # desviación típica de la variación diaria (14 días)
    "dist_max",  # fracción por debajo del máximo del año
    "dist_min",  # fracción por encima del mínimo del año
)
_RACHA_MAX = 10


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


def variables_valor(
    d1: float | None,
    d3: float | None,
    d7: float | None,
    racha: int | None,
    volatilidad: float | None,
    dist_max: float | None,
    valor: int | None,
    valor_min: int | None,
) -> dict[str, float]:
    """Las `VARIABLES` de un jugador; lo que falta (pocos días de historial) cuenta
    como 0. Las mismas en producción y en el backtesting."""
    d1 = d1 or 0.0
    return {
        "d1": d1,
        "d3": d3 or 0.0,
        "d7": d7 or 0.0,
        "d1_sube": max(d1, 0.0),
        # Escalada por lo que suele moverse al día (su volatilidad): sin escala, a un
        # jugador de 25M que sube un 0,05 % al día le atribuía lo mismo que a uno de
        # 300k que sube un 10 % (±3 %/semana fantasma en los caros; auditoría
        # 2026-11-19, M3-1).
        "racha": max(-_RACHA_MAX, min(_RACHA_MAX, racha or 0))
        / _RACHA_MAX
        * (volatilidad or 0.0),
        "volatilidad": volatilidad or 0.0,
        "dist_max": dist_max or 0.0,
        "dist_min": valor / valor_min - 1 if valor and valor_min else 0.0,
    }


def inercia(x: dict[str, float], pesos: dict[str, float]) -> float:
    """Cambio de valor (fracción) que da la inercia con unos pesos."""
    return pesos.get("constante", 0.0) + sum(pesos[v] * x[v] for v in VARIABLES)


def pesos_de(
    pesos: dict[str, float] | list[dict[str, float]],
    valor: float,
    franjas: Sequence[int] = (),
) -> dict[str, float]:
    """Los pesos de la franja de precio de `valor` (`tendencia_valor.franjas_valor`), o
    los únicos si no van por franjas."""
    if isinstance(pesos, dict):
        return pesos
    return pesos[min(bisect_right(franjas, valor), len(pesos) - 1)]


def pct_en_dias(
    pred: PrediccionValor, dias: int, inercia_larga: dict[int, float] | None = None
) -> float:
    """Cambio de valor previsto en `dias` días: entre el de 1 y el de 7, en línea
    recta. Más allá, el de 7 por lo que suele seguir la inercia (`inercia_larga`: días →
    veces el cambio de 7 días, en línea recta entre medias); sin ella, el de 7."""
    if dias <= 0:
        return 0.0
    if dias == 1:
        return pred.pct_1d
    if dias > _DIAS_SEMANA and inercia_larga:
        antes, veces = _DIAS_SEMANA, 1.0
        for hasta, x in sorted(inercia_larga.items()):
            if dias <= hasta:
                veces += (x - veces) * (dias - antes) / (hasta - antes)
                break
            antes, veces = hasta, x
        return pred.pct_7d * veces
    tramo = min(dias, _DIAS_SEMANA) - 1
    return pred.pct_1d + (pred.pct_7d - pred.pct_1d) * tramo / (_DIAS_SEMANA - 1)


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


def puntos_sorpresa(ultima: float, suma_antes: float, n_antes: int, cfg: dict) -> float:
    """Puntos de la última jornada menos los que cabía esperar: su media por jornada
    hasta entonces (no jugar = 0), con unas jornadas ficticias de un jugador medio."""
    k = cfg["jornadas_previas"]
    esperados = (suma_antes + k * cfg["media_previa"]) / (n_antes + k)
    return ultima - esperados


def efecto_sorpresa(
    puntos: float, dias: int, horizonte: int, valor: int, cfg: dict
) -> float:
    """Euros que suma la sorpresa al cambio de valor a `horizonte` días (1 o 7),
    `dias` días después de acabar la jornada. `cfg`: `tendencia_valor.sorpresa`. En los
    muy caros no se nota; en los baratos, el € por punto se limita a una parte de su
    valor (35.000 € por punto no caben en uno de 160.000 €)."""
    tabla = cfg[f"eur_punto_{horizonte}d"]
    if not 0 <= dias < len(tabla) or valor > cfg["valor_max"]:
        return 0.0
    return puntos * min(tabla[dias], cfg["max_fraccion_valor"] * valor)


def _sorpresa(
    j: FeaturesJugador, contexto: Features, cfg: dict
) -> tuple[float, int] | None:
    """(puntos de sorpresa, días desde el fin de la jornada). None si no hay jornada
    acabada o si lo último que se sabe del jugador es de otra anterior (su ficha aún no
    se ha releído)."""
    fin = contexto.ultima_jornada_fin
    if (
        fin is None
        or j.puntos_ultima is None
        or j.media_jornada is None
        or j.jornada_ultima != contexto.ultima_jornada_id
    ):
        return None
    dias = (dia_madrid(contexto.fecha_corte) - dia_madrid(fin)).days
    suma_antes = j.media_jornada * j.jornadas_equipo - j.puntos_ultima
    antes = j.jornadas_equipo - 1
    return puntos_sorpresa(j.puntos_ultima, suma_antes, antes, cfg), dias


def _baja_reciente(j: FeaturesJugador, contexto: Features, cfg: dict) -> bool:
    if j.estado_externo not in ("lesion", "duda") or j.valor >= cfg["valor_maximo"]:
        return False
    hoy = dia_madrid(contexto.fecha_corte)
    desde = fecha_desde(j.desde_externa, hoy)
    return desde is not None and (hoy - desde).days <= cfg["dias"]


def predecir(
    j: FeaturesJugador,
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

    x = variables_valor(
        j.delta_pct_1d,
        j.delta_pct_3d,
        j.delta_pct_7d,
        j.racha,
        j.volatilidad,
        j.dist_max,
        j.valor,
        j.valor_min_365,
    )
    media_3d = x["d3"] / 3
    franjas = cfg.get("franjas_valor") or ()
    pesos = pesos_de(cfg["pesos_7d"], j.valor, franjas)
    inercia_1d = inercia(x, pesos_de(cfg["pesos_1d"], j.valor, franjas))
    inercia_7d = inercia(x, pesos)
    # Los factores, con su aporte a los 7 días: la tendencia y la volatilidad.
    tendencia = sum(pesos[v] * x[v] for v in ("d1", "d3", "d7", "d1_sube", "racha"))
    color = "en verde" if x["d1"] > 0 else "en rojo" if x["d1"] < 0 else "estable"
    sumar(
        f"Tendencia: {color} hoy ({coma(x['d1'] * 100, signo=True)} %) y "
        f"{coma(x['d7'] * 100, signo=True)} % en 7 días",
        tendencia,
    )
    sumar(
        f"Volatilidad del {pct(x['volatilidad'], 1)} al día",
        pesos["volatilidad"] * x["volatilidad"],
    )

    sorpresa_1d = sorpresa_7d = 0.0
    sorpresa = _sorpresa(j, contexto, cfg["sorpresa"])
    if sorpresa is not None and j.valor > 0:
        puntos, dias = sorpresa
        sorpresa_1d, sorpresa_7d = (
            efecto_sorpresa(puntos, dias, h, j.valor, cfg["sorpresa"]) / j.valor
            for h in (1, 7)
        )
        texto = "por encima" if puntos >= 0 else "por debajo"
        sumar(
            f"Jornada {texto} de lo esperado ({coma(puntos, signo=True)} pts)",
            sorpresa_7d,
        )

    puntual = 0.0  # cambios de rol y bajas nuevas: un solo golpe, no cada día

    if disp_hoy is not None and disp_ayer is not None:
        cambio = disp_hoy.p_titular - disp_ayer.p_titular
        pp = f"{coma(cambio * 100, signo=True)} pp"
        quien = "titular" if cambio >= 0 else "suplente"
        puntual += sumar(
            f"Ahora es {quien} probable ({pp})", cfg["peso_titularidad"] * cambio
        )

    reciente = 0.0
    if _baja_reciente(j, contexto, cfg["baja_reciente"]):
        # La caída por una lesión o una duda tarda unos días en verse en la inercia.
        que = "Lesión" if j.estado_externo == "lesion" else "Duda"
        reciente = sumar(f"{que} de hace pocos días", -cfg["baja_reciente"]["peso"])
    # El primer día, las dos: con una sola el error a 7 días era mayor (14,7 frente a
    # 13,7 puntos en 22 casos de oct-dic).
    if j.estado_externo in _ESTADOS_BAJA and estado_ayer not in _ESTADOS_BAJA:
        nombre = "Nueva lesión" if j.estado_externo == "lesion" else "Nueva sanción"
        puntual += sumar(nombre, -cfg["peso_lesion"])

    tope = cfg["max_pct_dia"]
    pct_1d = max(
        -tope, min(tope, inercia_1d + sorpresa_1d + puntual + reciente / _DIAS_SEMANA)
    )
    tope_7d = cfg["max_pct_7d"]
    pct_7d = max(-tope_7d, min(tope_7d, inercia_7d + sorpresa_7d + puntual + reciente))
    # Mister no baja a nadie de su valor mínimo: tampoco la predicción.
    minimo = cfg.get("valor_minimo", 0)
    if j.valor > 0 and minimo:
        suelo_pct = minimo / j.valor - 1
        pct_1d = max(pct_1d, min(0.0, suelo_pct))
        pct_7d = max(pct_7d, min(0.0, suelo_pct))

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
        ayer = features_ayer.jugadores.get(jid) if features_ayer is not None else None
        resultado[jid] = predecir(
            j,
            disp_hoy.get(jid),
            disp_ayer.get(jid) if disp_ayer is not None else None,
            # Sin features de ayer no se puede saber si la baja es nueva.
            ayer.estado_externo if ayer is not None else j.estado_externo,
            features_hoy,
            config,
        )
    return resultado
