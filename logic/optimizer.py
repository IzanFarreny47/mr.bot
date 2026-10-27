"""D3: alineación y capitán óptimos (plan C.4). Búsqueda exacta, pura.

No hace falta un solver: para cada formación y cada posible capitán, el mejor once es
el capitán más los mejores por EP de cada posición. Son 7 formaciones × ≤ 25
capitanes, y el resultado es el óptimo (el capitán se decide junto con el once).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from logic.market_trend import PrediccionValor
from logic.tipos import Factor

_ORDEN_POSICIONES = ("POR", "DEF", "MED", "DEL")
_DECIMALES = 9  # para comparar floats sin ruido


@dataclass(frozen=True, slots=True)
class CandidatoOnce:
    jugador_id: int
    posicion: str  # POR | DEF | MED | DEL
    ep: float  # puntos esperados de la jornada
    p_juega: float  # 0-1
    p20: float  # percentil 20 de sus puntos (para desempatar por riesgo)
    valor_inicio: int  # valor estimado al empezar la jornada (fija el multiplicador)


@dataclass(frozen=True, slots=True)
class Once:
    formacion: str  # "4-4-2" (sin el portero)
    titulares: tuple[int, ...]  # por posición (POR, DEF, MED, DEL) y, dentro, por EP
    posiciones: tuple[str, ...]  # la posición de cada titular, en el mismo orden
    capitan_id: int
    multiplicador: float
    ep_total: float  # con el extra del capitán
    ep_sin_capitan: float
    completo: bool  # False si hubo que alinear a alguien por debajo del umbral
    factores: tuple[Factor, ...]


def multiplicador_capitan(valor_inicio: int, config: dict) -> float:
    """Multiplicador del capitán según su valor al empezar la jornada."""
    for tramo in config["liga"]["capitan"]:
        tope = tramo["valor_max"]
        if tope is None or valor_inicio < tope:
            return tramo["mult"]
    raise ValueError("liga.capitan debe acabar en un tramo sin tope (valor_max: null)")


def valor_inicio_estimado(
    valor: int, pred_valor: PrediccionValor, dias_hasta_inicio: int, config: dict
) -> int:
    """Valor al empezar la jornada: se proyecta `pct_1d` con la amortiguación de M3
    (las rachas se frenan) durante los días que faltan. 0 días = el valor actual."""
    amortiguacion = config["tendencia_valor"]["amortiguacion"]
    proyectado = float(valor)
    for k in range(max(0, dias_hasta_inicio)):
        proyectado *= 1 + pred_valor.pct_1d * amortiguacion**k
    return round(proyectado)


def cambia_multiplicador(valor_hoy: int, valor_inicio: int, config: dict) -> bool:
    """¿Cruza un umbral de capitán (p. ej. 4,9M → 5M) antes de empezar la jornada?"""
    return multiplicador_capitan(valor_hoy, config) != multiplicador_capitan(
        valor_inicio, config
    )


def _necesarios(formacion: str) -> dict[str, int]:
    defensas, medios, delanteros = (int(n) for n in formacion.split("-"))
    return {"POR": 1, "DEF": defensas, "MED": medios, "DEL": delanteros}


def _orden(c: CandidatoOnce) -> tuple[float, float, int]:
    return (-c.ep, -c.p20, c.jugador_id)


def _formar(
    candidatos: list[CandidatoOnce],
    necesarios: dict[str, int],
    umbral: float,
    forzado: CandidatoOnce | None,
) -> tuple[list[CandidatoOnce], bool] | None:
    """Mejor once de la formación con `forzado` dentro (si lo hay). Primero los
    elegibles (P(jugar) ≥ umbral) por EP; si faltan, los mejores no elegibles que
    puedan jugar. None si no se llena."""
    por_posicion: dict[str, list[CandidatoOnce]] = defaultdict(list)
    for c in candidatos:
        if c is not forzado and c.p_juega > 0:
            por_posicion[c.posicion].append(c)
    titulares: list[CandidatoOnce] = []
    completo = True
    for posicion in _ORDEN_POSICIONES:
        dentro = [forzado] if forzado and forzado.posicion == posicion else []
        pool = sorted(por_posicion[posicion], key=_orden)
        elegibles = [c for c in pool if c.p_juega >= umbral]
        resto = [c for c in pool if c.p_juega < umbral]
        faltan = necesarios[posicion] - len(dentro)
        if faltan < 0:
            return None
        elegidos = (elegibles + resto)[:faltan]
        if len(elegidos) < faltan:
            return None
        dentro += elegidos
        completo = completo and all(c.p_juega >= umbral for c in dentro)
        titulares += sorted(dentro, key=_orden)
    return titulares, completo


def _opciones_formacion(
    candidatos: list[CandidatoOnce], formacion: str, config: dict
) -> list[Once]:
    umbral = config["disponibilidad"]["umbral_alinear"]
    minimo_capitan = config["alineacion"]["capitan_min_p_juega"]
    necesarios = _necesarios(formacion)

    # Sin valor conocido (0) saldría x3: no se arriesga la capitanía con él.
    fiables = [
        c
        for c in candidatos
        if c.p_juega > 0 and c.p_juega >= minimo_capitan and c.valor_inicio > 0
    ]
    onces: list[Once] = []
    if fiables:
        for capitan in fiables:
            base = _formar(candidatos, necesarios, umbral, capitan)
            if base is not None:
                onces.append(_construir(formacion, *base, capitan, config))
    else:
        # Nadie es fiable: capitán entre los alineados del mejor once.
        base = _formar(candidatos, necesarios, umbral, None)
        if base is not None:
            titulares, completo = base
            onces += [
                _construir(formacion, titulares, completo, c, config) for c in titulares
            ]
    return onces


def _construir(
    formacion: str,
    titulares: list[CandidatoOnce],
    completo: bool,
    capitan: CandidatoOnce,
    config: dict,
) -> Once:
    multiplicador = multiplicador_capitan(capitan.valor_inicio, config)
    ep_sin = sum(c.ep for c in titulares)
    extra = (multiplicador - 1) * capitan.ep
    factores = [Factor(f"Capitán x{_numero(multiplicador)}", extra)]
    if not completo:
        factores.append(Factor("Hay titulares con P(jugar) por debajo del umbral", 0.0))
    return Once(
        formacion=formacion,
        titulares=tuple(c.jugador_id for c in titulares),
        posiciones=tuple(c.posicion for c in titulares),
        capitan_id=capitan.jugador_id,
        multiplicador=multiplicador,
        ep_total=ep_sin + extra,
        ep_sin_capitan=ep_sin,
        completo=completo,
        factores=tuple(factores),
    )


def _numero(x: float) -> str:
    return f"{x:g}".replace(".", ",")


def mejores_onces(
    candidatos: list[CandidatoOnce], config: dict, n: int | None = None
) -> list[Once]:
    """Los `n` mejores onces (formación, capitán), del mejor al peor; `n` por defecto
    es 1 + `alineacion.alternativas`. Lista vacía si ninguna formación se llena."""
    if n is None:
        n = 1 + config["alineacion"]["alternativas"]
    puntos_p20 = {c.jugador_id: c.p20 for c in candidatos}
    opciones: list[Once] = []
    for formacion in config["liga"]["formaciones"]:
        opciones += _opciones_formacion(candidatos, formacion, config)

    def clave(o: Once) -> tuple[float, float, str, int]:
        riesgo = sum(puntos_p20[j] for j in o.titulares)
        # Redondeo para que el desempate por P20 no dependa del ruido de los floats.
        return (
            -round(o.ep_total, _DECIMALES),
            -round(riesgo, _DECIMALES),
            o.formacion,
            o.capitan_id,
        )

    return sorted(opciones, key=clave)[:n]
