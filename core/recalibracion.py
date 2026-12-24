"""Fase 7: recalibración vigilada. Cada semana (con el informe semanal) se repite el
backtesting y, si hace falta, se propone recalibrar; nunca se cambia nada solo.

Solo se propone si hay bastantes datos nuevos desde la última calibración (la fecha
está en la config junto a los parámetros: `tendencia_valor.calibrado_hasta`,
`rivales.calibrado_hasta`), si mejora claramente en esos datos nuevos (que ningún
modelo ha visto) y se avisa si algún parámetro cambiaría de golpe. Umbrales en
`config["recalibracion"]`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

import pandas as pd

from core import backtest_puntos, backtest_rivales, backtest_valor
from core.tiempo import dia_madrid
from logic.features import cargar_datos, cargar_situacion
from logic.formato import coma, pct
from logic.rivals import ModeloRivales, construir_modelo


@dataclass(frozen=True, slots=True)
class Revision:
    modelo: str  # "M3", "M5", "M1-M2"
    estado: str  # al_dia | faltan_datos | propuesta | revisar
    texto: str


def _fecha(texto) -> date | None:
    if texto is None:
        return None
    return texto if isinstance(texto, date) else date.fromisoformat(str(texto))


def _brusco(actual: float, nuevo: float, factor: float) -> bool:
    """El parámetro cambia de golpe: se multiplica (o divide) por más de `factor`, o
    cambia de signo siendo apreciable."""
    if abs(actual) < 1e-3 and abs(nuevo) < 1e-3:
        return False
    if actual * nuevo < 0:
        return True
    pequeño, grande = sorted((abs(actual), abs(nuevo)))
    return pequeño == 0 or grande / pequeño > factor


def _bruscos(actuales: dict, nuevos: dict, factor: float) -> list[str]:
    return [
        v
        for v, x in nuevos.items()
        if v != "constante" and _brusco(actuales.get(v, 0.0), x, factor)
    ]


def _ofertas_nuevas(ofertas: list[dict], config: dict) -> list[dict]:
    desde = _fecha(config["rivales"].get("calibrado_hasta"))
    return [
        o for o in ofertas if desde is None or dia_madrid(o["fecha_cierre"]) > desde
    ]


def _desviada(f: backtest_rivales.FranjaRivales) -> bool:
    """Lo comprado se aparta del modelo más de lo que explica el azar."""
    if not f.ofertas:
        return False
    error = math.sqrt(max(f.predichas * (1 - f.predichas), 1e-6) / f.ofertas)
    return abs(f.compradas - f.predichas) > max(0.03, 2 * error)


def revisar_valor(valores: pd.DataFrame, config: dict, hoy: date) -> Revision:
    """M3 a 7 días (el que usan pujas y ventas)."""
    cfg, umbral = config["tendencia_valor"], config["recalibracion"]
    desde = _fecha(cfg.get("calibrado_hasta"))
    if desde is None:
        return Revision("M3", "faltan_datos", "sin fecha de la última calibración")
    nuevos = (hoy - desde).days - 7  # el objetivo a 7 días tarda una semana en saberse
    if nuevos < umbral["dias_nuevos_valor"]:
        return Revision(
            "M3",
            "faltan_datos",
            f"{max(nuevos, 0)} de {umbral['dias_nuevos_valor']} días nuevos"
            " con resultado",
        )
    p = backtest_valor.panel(valores, config["features"]["dias_volatilidad"])
    comparacion = backtest_valor.validar_desde(
        p, 7, cfg["pesos_7d"], pd.Timestamp(desde)
    )
    if comparacion is None:
        return Revision("M3", "faltan_datos", "sin días nuevos que medir")
    actual, reajustado = comparacion
    mejora = 1 - reajustado.error_medio / actual.error_medio
    if mejora < umbral["mejora_minima"]:
        return Revision(
            "M3",
            "al_dia",
            f"error a 7 días {coma(actual.error_medio * 100, 1)} pp; recalibrar no"
            f" mejora ({coma(mejora * 100, 0, signo=True)} %)",
        )
    validas = backtest_valor.filas_validas(p, 7)
    nuevos_pesos = backtest_valor.ajustar(validas, 7)
    bruscos = _bruscos(cfg["pesos_7d"], nuevos_pesos, umbral["cambio_brusco"])
    texto = (
        f"recalibrar baja el error a 7 días de {coma(actual.error_medio * 100, 1)} a"
        f" {coma(reajustado.error_medio * 100, 1)} pp ({pct(mejora)} mejor)"
    )
    if bruscos:
        return Revision(
            "M3", "revisar", texto + f"; cambian de golpe: {', '.join(bruscos)}"
        )
    return Revision("M3", "propuesta", texto)


def revisar_rivales(
    ofertas: list[dict], modelo: ModeloRivales, config: dict
) -> Revision:
    """M5: lo comprado frente a lo que predice el modelo, en las ofertas nuevas."""
    umbral = config["recalibracion"]
    nuevas = _ofertas_nuevas(ofertas, config)
    if len(nuevas) < umbral["ofertas_nuevas"]:
        return Revision(
            "M5",
            "faltan_datos",
            f"{len(nuevas)} de {umbral['ofertas_nuevas']} ofertas nuevas",
        )
    franjas = backtest_rivales.calibrar(nuevas, modelo, config)
    desviadas = [f for f in franjas if _desviada(f)]
    if not desviadas:
        return Revision(
            "M5", "al_dia", "las compras de los rivales cuadran con el modelo"
        )
    detalle = "; ".join(
        f"{f.nombre}: compran el {pct(f.compradas)} y el modelo dice {pct(f.predichas)}"
        for f in desviadas
    )
    bruscos = [
        f.nombre
        for f in desviadas
        if _brusco(f.q_base_actual, f.q_base_nuevo, umbral["cambio_brusco"])
    ]
    if bruscos:
        return Revision(
            "M5", "revisar", detalle + f" (cambio grande en {', '.join(bruscos)})"
        )
    return Revision("M5", "propuesta", detalle)


def revisar_puntos(comparacion: dict, config: dict) -> Revision:
    """M1-M2: aviso cuando ya haya jornadas con datos de futbolfantasy para medirlos."""
    con = comparacion.get("con datos externos")
    jornadas = con.jornadas if con is not None else 0
    minimo = config["recalibracion"]["jornadas_externas_m12"]
    if jornadas < minimo:
        return Revision(
            "M1-M2",
            "faltan_datos",
            f"{jornadas} de {minimo} jornadas con alineaciones de futbolfantasy",
        )
    return Revision(
        "M1-M2",
        "revisar",
        f"ya hay {jornadas} jornadas con alineaciones: toca revisarlos"
        f" (puntos: error {coma(con.error_bot, 2)} frente a {coma(con.error_media, 2)}"
        " de la media)",
    )


def proponer(
    bd, config: dict, ahora: datetime
) -> tuple[list[Revision], dict[str, dict]]:
    """Las revisiones y los parámetros nuevos de los modelos que salen con "propuesta"
    (para 🔧 Bot → 🧪 Modelos). Lo que cambia de golpe no se propone: hay que mirarlo a
    mano con `python main.py calibrar`."""
    datos = _leer(bd, config, ahora)
    revisiones = _revisar(datos, config, ahora)
    propuestas = {r.modelo for r in revisiones if r.estado == "propuesta"}
    cambios = {}
    if "M3" in propuestas:
        cambios["tendencia_valor"] = proponer_valor(datos.valores, config)
    if "M5" in propuestas:
        cambios["rivales"] = proponer_rivales(datos.resueltas, datos.modelo, config)
    return revisiones, {k: v for k, v in cambios.items() if v}


def proponer_valor(valores: pd.DataFrame, config: dict) -> dict:
    """Los pesos nuevos de M3. La revisión solo mira los de 7 días: los de 1 día entran
    si en los días nuevos no empeoran y ninguno cambia de golpe."""
    cfg, umbral = config["tendencia_valor"], config["recalibracion"]
    desde = pd.Timestamp(_fecha(cfg["calibrado_hasta"]))
    p = backtest_valor.panel(valores, config["features"]["dias_volatilidad"])
    cambios: dict = {}
    for h in backtest_valor.HORIZONTES:
        actuales = cfg[f"pesos_{h}d"]
        nuevos = backtest_valor.ajustar(backtest_valor.filas_validas(p, h), h)
        if _bruscos(actuales, nuevos, umbral["cambio_brusco"]):
            continue
        comparacion = backtest_valor.validar_desde(p, h, actuales, desde)
        if (
            comparacion is None
            or comparacion[1].error_medio > comparacion[0].error_medio
        ):
            continue
        cambios[f"pesos_{h}d"] = {k: round(v, 4) for k, v in nuevos.items()}
    if "pesos_7d" not in cambios:
        return {}
    return cambios | {"calibrado_hasta": str(p["fecha"].max().date())}


def proponer_rivales(ofertas: list[dict], modelo: ModeloRivales, config: dict) -> dict:
    """El `q_base` nuevo de M5: solo cambia en las franjas que se apartan del modelo, y
    con las mismas ofertas nuevas que lo demuestran (las viejas lo diluirían)."""
    nuevas = _ofertas_nuevas(ofertas, config)
    franjas = backtest_rivales.calibrar(nuevas, modelo, config)
    q_base = []
    for f in franjas:
        cambia = _desviada(f) and f.ofertas >= backtest_rivales.MIN_OFERTAS
        q_base.append(round(f.q_base_nuevo if cambia else f.q_base_actual, 4))
        if cambia and _brusco(
            f.q_base_actual, f.q_base_nuevo, config["recalibracion"]["cambio_brusco"]
        ):
            return {}
    if q_base == [round(f.q_base_actual, 4) for f in franjas]:
        return {}
    ultima = max(dia_madrid(o["fecha_cierre"]) for o in nuevas)
    return {"q_base": q_base, "calibrado_hasta": str(ultima)}


@dataclass(frozen=True, slots=True)
class _Datos:
    valores: pd.DataFrame
    resueltas: list[dict]
    modelo: ModeloRivales
    puntos: dict


def _leer(bd, config: dict, ahora: datetime) -> _Datos:
    return _Datos(
        pd.DataFrame(bd.valores_todos(), columns=["jugador_id", "fecha", "valor"]),
        backtest_rivales.resueltas_desde_bd(bd, ahora),
        construir_modelo(
            cargar_datos(bd, ahora), cargar_situacion(bd, ahora), config, ahora
        ),
        backtest_puntos.comparar(lambda c: cargar_datos(bd, c), config, ahora),
    )


def _revisar(datos: _Datos, config: dict, ahora: datetime) -> list[Revision]:
    return [
        revisar_valor(datos.valores, config, dia_madrid(ahora)),
        revisar_rivales(datos.resueltas, datos.modelo, config),
        revisar_puntos(datos.puntos, config),
    ]


def revisar(bd, config: dict, ahora: datetime) -> list[Revision]:
    """Las tres revisiones con lo que hay en la BD (sin red)."""
    return _revisar(_leer(bd, config, ahora), config, ahora)
