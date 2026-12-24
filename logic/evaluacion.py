"""Fase 7: el resultado real de cada recomendación. Pura.

Se mide con lo que pasó, se siguiera o no la recomendación: los valores y los puntos
de Mister son de todos los jugadores, y el feed dice por cuánto se vendió cada uno.
Cada día se vuelve a calcular y el resultado se va completando (el valor a 7 días
no se sabe hasta pasada una semana, los puntos hasta que acaba la jornada).

- `delta_valor_{1,3,7}d`: valor del jugador ese día menos el del día de la
  recomendación (subir es bueno para una puja; bajar, para una venta).
- `puntos`: los del jugador en la jornada para la que se recomendó (0 si su equipo
  jugó y él no), cuando ya ha acabado.
- `seguida`: si se hizo lo recomendado, visto en mi plantilla de los días siguientes.
- `ganaria` (pujas): si la puja recomendada se habría llevado al jugador: si lo
  compró otro, si superaba su precio; si no lo compró nadie, sí.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from core.tiempo import dia_madrid
from logic.features import proxima_jornada

# Las que tienen un jugador cuyo resultado se puede medir así. La alineación guarda
# al capitán, pero su valor no dice si el once era bueno: eso, en el backtesting.
TIPOS = frozenset({"puja", "venta", "oferta_recibida", "oferta_rival", "clausula"})
# Días tras la recomendación en que se mira si se siguió (lo que tarda en verse).
DIAS_PUJA = 2  # la puja se resuelve en el siguiente mercado
DIAS_VENTA = 7  # vender puede tardar varios mercados
DIAS_OFERTA = 3
DIAS_BLINDAJE = 1
# Una puja se resuelve en el siguiente mercado: lo que se compra en este plazo tras
# la recomendación es esa misma subasta.
HORAS_SUBASTA = 36
DIAS_VALOR = (1, 3, 7)


@dataclass(frozen=True, slots=True)
class ResultadoRecomendacion:
    recomendacion_id: int
    seguida: bool | None = None
    delta_valor_1d: int | None = None
    delta_valor_3d: int | None = None
    delta_valor_7d: int | None = None
    puntos: float | None = None
    ganaria: bool | None = None


@dataclass(frozen=True, slots=True)
class DatosEvaluacion:
    """Lo que se necesita de la BD. `plantilla`: día → jugador mío → `clausula` y
    `en_venta`. `puntos`: (jugador, jornada_id) → puntos. `compras`: las del feed."""

    mi_id: int | None
    valores: Mapping[tuple[int, date], int] = field(default_factory=dict)
    puntos: Mapping[tuple[int, int], float] = field(default_factory=dict)
    plantilla: Mapping[date, Mapping[int, dict]] = field(default_factory=dict)
    compras: tuple[dict, ...] = ()
    jornadas: tuple[dict, ...] = ()


def evaluar(
    recomendaciones: list[dict], datos: DatosEvaluacion, ahora: datetime
) -> list[ResultadoRecomendacion]:
    """El resultado, hasta donde se sabe a `ahora`, de cada recomendación con
    jugador (las de alineación, saldo o "no pujar" se evalúan en el backtesting)."""
    resultados = (
        _evaluar(r, datos, ahora)
        for r in recomendaciones
        if r["jugador_id"] is not None and r["tipo"] in TIPOS
    )
    # Sin ningún dato aún no hay resultado: una fila vacía haría que guardar otra vez
    # las recomendaciones de hoy no sustituyera a estas (las evaluadas se conservan).
    return [r for r in resultados if _tiene_datos(r)]


def _tiene_datos(r: ResultadoRecomendacion) -> bool:
    return any(
        x is not None
        for x in (
            r.seguida,
            r.delta_valor_1d,
            r.delta_valor_3d,
            r.delta_valor_7d,
            r.puntos,
            r.ganaria,
        )
    )


def _evaluar(
    r: dict, datos: DatosEvaluacion, ahora: datetime
) -> ResultadoRecomendacion:
    jid, dia = r["jugador_id"], r["fecha"]
    deltas = {k: _delta(datos.valores, jid, dia, k) for k in DIAS_VALOR}
    return ResultadoRecomendacion(
        r["id"],
        seguida=_seguida(r, datos, ahora),
        delta_valor_1d=deltas[1],
        delta_valor_3d=deltas[3],
        delta_valor_7d=deltas[7],
        puntos=_puntos(r, datos, ahora),
        ganaria=_ganaria(r, datos, ahora) if r["tipo"] == "puja" else None,
    )


def _delta(valores, jid: int, dia: date, dias: int) -> int | None:
    antes = valores.get((jid, dia))
    despues = valores.get((jid, dia + timedelta(days=dias)))
    if antes is None or despues is None:
        return None
    return despues - antes


def _puntos(r: dict, datos: DatosEvaluacion, ahora: datetime) -> float | None:
    if r["fecha_corte"] is None:
        return None
    jornada = proxima_jornada(list(datos.jornadas), r["fecha_corte"])
    if jornada is None or jornada["fin"] is None or jornada["fin"] > ahora:
        return None
    return datos.puntos.get((r["jugador_id"], jornada["jornada_id"]))


def _dias_tras(datos: DatosEvaluacion, dia: date, dias: int) -> list[date]:
    return sorted(d for d in datos.plantilla if dia < d <= dia + timedelta(days=dias))


def _seguida(r: dict, datos: DatosEvaluacion, ahora: datetime) -> bool | None:
    """Sí o no cuando ya se ha visto mi plantilla durante todo el plazo; None si aún
    no se puede saber (o el tipo no se puede comprobar así)."""
    jid, dia, hoy = r["jugador_id"], r["fecha"], dia_madrid(ahora)
    clave = (r["tipo"], r["accion"])

    def mio(d: date) -> bool:
        return jid in datos.plantilla[d]

    if clave in {
        ("puja", "pujar"),
        ("clausula", "clausular"),
        ("oferta_rival", "ofrecer"),
    }:
        dias = _dias_tras(datos, dia, DIAS_PUJA)
        if any(mio(d) for d in dias):
            return True
        return False if dias and hoy > dia + timedelta(days=DIAS_PUJA) else None
    if r["tipo"] == "venta" or clave == ("oferta_recibida", "aceptar"):
        dias = _dias_tras(datos, dia, DIAS_VENTA)
        if any(not mio(d) or datos.plantilla[d][jid]["en_venta"] for d in dias):
            return True
        return False if dias and hoy > dia + timedelta(days=DIAS_VENTA) else None
    if clave == ("oferta_recibida", "rechazar"):
        dias = _dias_tras(datos, dia, DIAS_OFERTA)
        if any(not mio(d) for d in dias):
            return False
        return True if dias and hoy > dia + timedelta(days=DIAS_OFERTA) else None
    if clave == ("clausula", "blindar"):
        # La cláusula sube sola con el valor: blindar es subir pasos.
        antes = datos.plantilla.get(dia, {}).get(jid)
        dias = _dias_tras(datos, dia, DIAS_BLINDAJE)
        if antes is None or not dias or antes.get("paso") is None:
            return None
        despues = [datos.plantilla[d].get(jid) for d in dias]
        return any(
            j is not None and (j.get("paso") or 0) > antes["paso"] for j in despues
        )
    return None


def _ganaria(r: dict, datos: DatosEvaluacion, ahora: datetime) -> bool | None:
    corte = r["fecha_corte"]
    if corte is None or r["importe"] is None:
        return None
    hasta = corte + timedelta(hours=HORAS_SUBASTA)
    compras = [
        c
        for c in datos.compras
        if c["jugador_id"] == r["jugador_id"] and corte < c["fecha"] <= hasta
    ]
    if compras:
        compra = compras[0]
        if compra["comprador_id"] == datos.mi_id:
            return True
        return r["importe"] > compra["precio"]
    # Nadie se lo llevó: cualquier puja por encima del precio de salida ganaba.
    return True if ahora > hasta else None


# Cómo se agrupan en el resumen y cómo se llaman: las acciones opuestas de un mismo
# tipo (aceptar y rechazar, blindar y clausular) van aparte, que subir de valor
# significa cosas contrarias en cada una.
NOMBRES = {
    "puja": "Pujas",
    "venta": "Ventas",
    "oferta_rival": "Ofertas a rivales",
    "oferta_recibida:aceptar": "Ofertas aceptadas",
    "oferta_recibida:rechazar": "Ofertas rechazadas",
    "clausula:blindar": "Blindajes",
    "clausula:clausular": "Clausulazos",
}


def clave_grupo(tipo: str, accion: str) -> str:
    return f"{tipo}:{accion}" if f"{tipo}:{accion}" in NOMBRES else tipo


def _por_jugador(grupo: list[dict], campo: str) -> list[list]:
    """Los valores sabidos de `campo` de cada jugador del grupo que tiene alguno."""
    sabidos: dict[int, list] = {}
    for f in grupo:
        if f[campo] is not None:
            sabidos.setdefault(f["jugador_id"], []).append(f[campo])
    return list(sabidos.values())


def resumen(filas: list[dict]) -> dict[str, dict]:
    """Por grupo de `NOMBRES`: cuántos avisos hay y, contando jugadores, cuántos ya
    tienen resultado, cuántos se siguieron, la media del cambio de valor a 7 días y, en
    las pujas, cuántas habrían ganado. `filas` como las da
    `BaseDatos.resultados_desde`."""
    por_tipo: dict[str, list[dict]] = {}
    for f in filas:
        if f["jugador_id"] is not None and f["tipo"] in TIPOS:
            por_tipo.setdefault(clave_grupo(f["tipo"], f["accion"]), []).append(f)
    salida = {}
    for tipo, grupo in sorted(por_tipo.items()):
        # Por jugador: el mismo consejo repetido una semana es uno, no siete.
        seguidas = [any(v) for v in _por_jugador(grupo, "seguida")]
        deltas = [sum(v) / len(v) for v in _por_jugador(grupo, "delta_valor_7d")]
        ganan = [any(v) for v in _por_jugador(grupo, "ganaria")]
        salida[tipo] = {
            "total": len(grupo),
            "jugadores": len({f["jugador_id"] for f in grupo}),
            "con_valor_7d": len(deltas),
            "delta_7d_medio": round(sum(deltas) / len(deltas)) if deltas else None,
            "seguidas": sum(seguidas),
            "sabidas_si_seguidas": len(seguidas),
            "ganarian": sum(ganan),
            "pujas_resueltas": len(ganan),
        }
    return salida
