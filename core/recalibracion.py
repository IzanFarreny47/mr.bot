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
    bruscos = [
        v
        for v, x in nuevos_pesos.items()
        if v != "constante"
        and _brusco(cfg["pesos_7d"].get(v, 0.0), x, umbral["cambio_brusco"])
    ]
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
    cfg, umbral = config["rivales"], config["recalibracion"]
    desde = _fecha(cfg.get("calibrado_hasta"))
    nuevas = [
        o for o in ofertas if desde is None or dia_madrid(o["fecha_cierre"]) > desde
    ]
    if len(nuevas) < umbral["ofertas_nuevas"]:
        return Revision(
            "M5",
            "faltan_datos",
            f"{len(nuevas)} de {umbral['ofertas_nuevas']} ofertas nuevas",
        )
    franjas = backtest_rivales.calibrar(nuevas, modelo, config)
    desviadas = []
    for f in franjas:
        if not f.ofertas:
            continue
        error = math.sqrt(max(f.predichas * (1 - f.predichas), 1e-6) / f.ofertas)
        if abs(f.compradas - f.predichas) > max(0.03, 2 * error):
            desviadas.append(f)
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
    (para 🔧 Bot → 🧪 Modelos). Los que cambian de golpe ("revisar") no se proponen:
    hay que mirarlos a mano con `python main.py calibrar`."""
    revisiones = revisar(bd, config, ahora)
    propuestas = {r.modelo for r in revisiones if r.estado == "propuesta"}
    cambios: dict[str, dict] = {}
    if "M3" in propuestas:
        valores = pd.DataFrame(
            bd.valores_todos(), columns=["jugador_id", "fecha", "valor"]
        )
        p = backtest_valor.panel(valores, config["features"]["dias_volatilidad"])
        cambios["tendencia_valor"] = {
            f"pesos_{h}d": {
                k: round(v, 4)
                for k, v in backtest_valor.ajustar(
                    backtest_valor.filas_validas(p, h), h
                ).items()
            }
            for h in backtest_valor.HORIZONTES
        } | {"calibrado_hasta": str(p["fecha"].max().date())}
    if "M5" in propuestas:
        modelo = construir_modelo(
            cargar_datos(bd, ahora), cargar_situacion(bd, ahora), config, ahora
        )
        resueltas = backtest_rivales.resueltas_desde_bd(bd, ahora)
        franjas = backtest_rivales.calibrar(resueltas, modelo, config)
        cambios["rivales"] = {
            "q_base": [round(f.q_base_nuevo, 3) for f in franjas],
            "calibrado_hasta": str(
                max(dia_madrid(o["fecha_cierre"]) for o in resueltas)
            ),
        }
    return revisiones, cambios


def revisar(bd, config: dict, ahora: datetime) -> list[Revision]:
    """Las tres revisiones con lo que hay en la BD (sin red)."""
    modelo = construir_modelo(
        cargar_datos(bd, ahora), cargar_situacion(bd, ahora), config, ahora
    )
    hoy = dia_madrid(ahora)
    valores = pd.DataFrame(bd.valores_todos(), columns=["jugador_id", "fecha", "valor"])
    resueltas = backtest_rivales.resueltas_desde_bd(bd, ahora)
    puntos = backtest_puntos.comparar(lambda c: cargar_datos(bd, c), config, ahora)
    return [
        revisar_valor(valores, config, hoy),
        revisar_rivales(resueltas, modelo, config),
        revisar_puntos(puntos, config),
    ]
