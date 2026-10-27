"""D3: alineación y capitán óptimos (plan C.4). Búsqueda exacta, pura.

No hace falta un solver: para cada formación y cada posible capitán, el mejor once es
el capitán más los mejores por EP de cada posición. Son 7 formaciones × ≤ 25
capitanes, y el resultado es el óptimo (el capitán se decide junto con el once).
"""

from __future__ import annotations

from dataclasses import dataclass
from heapq import nsmallest
from operator import itemgetter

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


def _lista_posicion(
    candidatos: list[CandidatoOnce], umbral: float
) -> tuple[list[CandidatoOnce], int]:
    """Quien puede jugar en la posición: primero los elegibles (P(jugar) ≥ umbral) por
    EP y luego el resto, también por EP; y cuántos son elegibles."""
    pool = sorted((c for c in candidatos if c.p_juega > 0), key=_orden)
    elegibles = [c for c in pool if c.p_juega >= umbral]
    resto = [c for c in pool if c.p_juega < umbral]
    return elegibles + resto, len(elegibles)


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
    es 1 + `alineacion.alternativas`. Lista vacía si ninguna formación se llena.

    En cada formación, el once con un capitán dado es el de los mejores de cada
    posición (el prefijo de su lista) y, si el capitán no está en el prefijo de su
    posición, él ocupa el lugar del último. Se comparan con una clave ligera y solo se
    construyen los `Once` de los `n` que se devuelven."""
    if n is None:
        n = 1 + config["alineacion"]["alternativas"]
    umbral = config["disponibilidad"]["umbral_alinear"]
    minimo_capitan = config["alineacion"]["capitan_min_p_juega"]
    puntos_p20 = {c.jugador_id: c.p20 for c in candidatos}
    listas = {
        posicion: _lista_posicion(
            [c for c in candidatos if c.posicion == posicion], umbral
        )
        for posicion in _ORDEN_POSICIONES
    }
    indices = {
        posicion: {id(c): i for i, c in enumerate(lista)}
        for posicion, (lista, _) in listas.items()
    }
    # Sin valor conocido (0) saldría x3: no se arriesga la capitanía con él.
    fiables = [
        c
        for c in candidatos
        if c.p_juega > 0 and c.p_juega >= minimo_capitan and c.valor_inicio > 0
    ]
    multiplicadores: dict[int, float] = {}

    def multiplicador(valor_inicio: int) -> float:
        if valor_inicio not in multiplicadores:
            multiplicadores[valor_inicio] = multiplicador_capitan(valor_inicio, config)
        return multiplicadores[valor_inicio]

    prefijos: dict[tuple[str, int], list[CandidatoOnce]] = {}

    def prefijo(posicion: str, cuantos: int) -> list[CandidatoOnce]:
        if (posicion, cuantos) not in prefijos:
            prefijos[posicion, cuantos] = sorted(
                listas[posicion][0][:cuantos], key=_orden
            )
        return prefijos[posicion, cuantos]

    # (clave, formación, titulares, completo, capitán), en el orden de generación.
    opciones: list[tuple[tuple, str, list[CandidatoOnce], bool, CandidatoOnce]] = []

    def anotar(formacion, titulares, completo, capitan, ep_sin, riesgo):
        ep_total = ep_sin + (multiplicador(capitan.valor_inicio) - 1) * capitan.ep
        # Redondeo para que el desempate por P20 no dependa del ruido de los floats.
        clave = (
            -round(ep_total, _DECIMALES),
            -round(riesgo, _DECIMALES),
            formacion,
            capitan.jugador_id,
        )
        opciones.append((clave, formacion, titulares, completo, capitan))

    for formacion in config["liga"]["formaciones"]:
        necesarios = _necesarios(formacion)
        if any(len(listas[p][0]) < necesarios[p] for p in _ORDEN_POSICIONES):
            continue
        # Elegibles de sobra en cada posición: el prefijo es todo elegible.
        completas = {p: necesarios[p] <= listas[p][1] for p in _ORDEN_POSICIONES}
        base = [c for p in _ORDEN_POSICIONES for c in prefijo(p, necesarios[p])]
        completo_base = all(completas.values())
        ep_base = sum(c.ep for c in base)
        riesgo_base = sum(puntos_p20[c.jugador_id] for c in base)
        if not fiables:
            # Nadie es fiable: capitán entre los alineados del mejor once.
            for capitan in base:
                anotar(formacion, base, completo_base, capitan, ep_base, riesgo_base)
            continue
        for capitan in fiables:
            posicion = capitan.posicion
            indice = indices.get(posicion, {}).get(id(capitan))
            if indice is None or indice < necesarios[posicion]:
                anotar(formacion, base, completo_base, capitan, ep_base, riesgo_base)
                continue
            cuantos = necesarios[posicion] - 1
            en_posicion = sorted([*listas[posicion][0][:cuantos], capitan], key=_orden)
            titulares = [
                c
                for p in _ORDEN_POSICIONES
                for c in (en_posicion if p == posicion else prefijo(p, necesarios[p]))
            ]
            completo = (
                all(v for p, v in completas.items() if p != posicion)
                and cuantos <= listas[posicion][1]
                and capitan.p_juega >= umbral
            )
            anotar(
                formacion,
                titulares,
                completo,
                capitan,
                sum(c.ep for c in titulares),
                sum(puntos_p20[c.jugador_id] for c in titulares),
            )

    return [
        _construir(formacion, titulares, completo, capitan, config)
        for _, formacion, titulares, completo, capitan in nsmallest(
            n, opciones, key=itemgetter(0)
        )
    ]
