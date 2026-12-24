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
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from core import backtest_puntos, backtest_rivales, backtest_valor
from core.models import ORDEN_POSICIONES
from core.tiempo import dia_madrid
from logic.features import cargar_datos, cargar_situacion, fechas_efectivas
from logic.formato import coma, millones, pct
from logic.rivals import ModeloRivales, construir_modelo
from logic.simulacion import ResumenSimulacion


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


def _cambia_de_golpe(
    validas: pd.DataFrame, actuales, nuevos, franjas, maximo: float
) -> bool:
    """En alguna franja de precio, las predicciones de los últimos 60 días cambian, de
    media, más de `maximo` (fracción de lo que se predecía). Se mira la predicción y no
    peso a peso: las variables se parecen entre sí y sus pesos se compensan unos a
    otros. Y por franja: los baratos se mueven tanto que taparían a los caros."""
    recientes = validas[
        validas["fecha"] > validas["fecha"].max() - pd.Timedelta(days=60)
    ]
    antes = pd.Series(backtest_valor.predecir(recientes, actuales, franjas))
    ahora = pd.Series(backtest_valor.predecir(recientes, nuevos, franjas))
    franja = np.searchsorted(franjas, recientes["valor"].to_numpy(float), side="right")
    cambio = (ahora - antes).abs().groupby(franja).mean()
    return bool((cambio > maximo * antes.abs().groupby(franja).mean()).any())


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
    franjas = cfg.get("franjas_valor") or ()
    comparacion = backtest_valor.validar_desde(
        p, 7, cfg["pesos_7d"], pd.Timestamp(desde), franjas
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
    nuevos_pesos = backtest_valor.ajustar(validas, 7, franjas)
    brusco = _cambia_de_golpe(
        validas, cfg["pesos_7d"], nuevos_pesos, franjas, umbral["cambio_prediccion"]
    )
    texto = (
        f"recalibrar baja el error a 7 días de {coma(actual.error_medio * 100, 1)} a"
        f" {coma(reajustado.error_medio * 100, 1)} pp ({pct(mejora)} mejor)"
    )
    if brusco:
        return Revision("M3", "revisar", texto + "; las predicciones cambian de golpe")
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


def revisar_puntos(casos: list[backtest_puntos.Caso], config: dict) -> Revision:
    """M1-M2 en las jornadas acabadas desde la última calibración: los parámetros de la
    config frente a reajustarlos antes de cada una."""
    umbral = config["recalibracion"]
    desde = _fecha(config["disponibilidad"].get("calibrado_hasta"))
    if desde is None:
        return Revision("M1-M2", "faltan_datos", "sin fecha de la última calibración")
    nuevos = [c for c in casos if dia_madrid(c.fin) > desde]
    jornadas = len({c.jornada for c in nuevos})
    if jornadas < umbral["jornadas_nuevas_puntos"]:
        return Revision(
            "M1-M2",
            "faltan_datos",
            f"{jornadas} de {umbral['jornadas_nuevas_puntos']} jornadas nuevas",
        )
    # Lo reajustado para cada jornada solo usa las anteriores.
    v = backtest_puntos.validar(casos, config, desde)
    if v is None:
        return Revision("M1-M2", "faltan_datos", "pocos casos para reajustar")
    mejora = 1 - v.ecm_nuevo / v.ecm_actual
    if mejora >= umbral["mejora_minima_puntos"] and v.brier_nuevo <= v.brier_actual:
        return Revision(
            "M1-M2",
            "propuesta",
            f"recalibrar baja un {pct(mejora, 1)} el error de los puntos en las últimas"
            f" {jornadas} jornadas",
        )
    con_media = [c for c in nuevos if c.media_previa is not None]
    if con_media:
        bot = sum((c.ep - c.puntos) ** 2 for c in con_media)
        media = sum((c.media_previa - c.puntos) ** 2 for c in con_media)
        if bot > media:
            return Revision(
                "M1-M2",
                "revisar",
                f"en las últimas {jornadas} jornadas la media de cada jugador acierta"
                " más que el bot",
            )
    return Revision(
        "M1-M2", "al_dia", f"en las {jornadas} jornadas nuevas recalibrar no mejora"
    )


_FRANJAS_SESGO = (("< 2M", 0, 2e6), ("2-5M", 2e6, 5e6), ("5-12M", 5e6, 12e6),
                  ("> 12M", 12e6, math.inf))  # fmt: skip
_MIN_CASOS_SESGO = 30
_MIN_SESGO = 0.5  # puntos por jornada
_ERRORES_SESGO = 3  # errores típicos: se miran 8 grupos, con 2 saltaría uno por azar
_JORNADAS_SESGO = 8
_SEMANAS_SIN_JORNADAS = 3


def revisar_sesgos(casos: list[backtest_puntos.Caso]) -> Revision:
    """Si el bot se equivoca siempre hacia el mismo lado con un grupo (precio o
    posición) en las últimas jornadas. El error medio no lo ve: a las
    estrellas les quitaba casi 3 puntos y, siendo pocas, el total casi no cambiaba."""
    ultimas = sorted({c.jornada for c in casos})[-_JORNADAS_SESGO:]
    recientes = [c for c in casos if c.jornada in ultimas and c.jugador.valor]
    grupos = {
        nombre: [c for c in recientes if desde <= c.jugador.valor < hasta]
        for nombre, desde, hasta in _FRANJAS_SESGO
    } | {p: [c for c in recientes if c.jugador.posicion == p] for p in ORDEN_POSICIONES}
    malos, medidos = [], 0
    for nombre, grupo in grupos.items():
        if len(grupo) < _MIN_CASOS_SESGO:
            continue
        medidos += 1
        errores = np.array([c.puntos - c.ep for c in grupo], dtype=float)
        sesgo = float(errores.mean())
        error = float(errores.std(ddof=1)) / math.sqrt(len(errores))
        if abs(sesgo) >= _MIN_SESGO and abs(sesgo) > _ERRORES_SESGO * error:
            signo = "menos" if sesgo > 0 else "más"
            malos.append(f"{nombre}: predice {coma(abs(sesgo), 1)} pts de {signo}")
    if not medidos:
        return Revision("Sesgos", "faltan_datos", "pocos casos por grupo")
    if malos:
        return Revision("Sesgos", "revisar", "; ".join(malos))
    return Revision("Sesgos", "al_dia", f"sin fallos hacia un lado en {medidos} grupos")


def revisar_datos(
    casos: list[backtest_puntos.Caso], acabadas: list[datetime], ahora: datetime
) -> Revision | None:
    """Avisa si hace semanas que ninguna jornada acabada se puede usar para medir (las
    fichas no se terminan de leer): sin esto, los modelos parecerían "sin datos nuevos"
    para siempre. None si todo va bien."""
    ultima = max((c.fin for c in casos), default=None)
    pendientes = [f for f in acabadas if ultima is None or f > ultima]
    limite = ahora - timedelta(weeks=_SEMANAS_SIN_JORNADAS)
    if not pendientes or min(pendientes) > limite:
        return None
    return Revision(
        "Datos",
        "revisar",
        f"{len(pendientes)} jornadas acabadas sin medir: faltan fichas por leer"
        " (se leen unas pocas cada día)",
    )


def proponer_puntos(casos: list[backtest_puntos.Caso]) -> dict[str, dict]:
    """Los parámetros nuevos de M1 y M2, con todas las jornadas."""
    nuevos = backtest_puntos.ajustar(casos)
    if nuevos is None:
        return {}
    hasta = {"calibrado_hasta": str(dia_madrid(max(c.fin for c in casos)))}
    redondeada = {
        k: _redondear(w) for k, w in nuevos["disponibilidad"]["correccion"].items()
    }
    previa = _redondear(nuevos["puntos_esperados"]["previa_precio"])
    return {
        "disponibilidad": {"correccion": redondeada, **hasta},
        "puntos_esperados": {"previa_precio": previa, **hasta},
    }


MIN_COMPRAS_SIMULADAS = 20


def revisar_compras(simulacion: ResumenSimulacion) -> Revision:
    """Lo que el bot da por buena compra, hubiera dinero o no: ¿habría salido a
    cuenta?"""
    g = simulacion.compensaban
    if g is None or g.n < MIN_COMPRAS_SIMULADAS:
        n = g.n if g is not None else 0
        return Revision(
            "Compras", "faltan_datos", f"{n} de {MIN_COMPRAS_SIMULADAS} simuladas"
        )
    if g.real <= 0:
        return Revision(
            "Compras",
            "revisar",
            f"las ofertas que daba por buenas habrían perdido {millones(-g.real)} de"
            " media"
            " (python main.py simular)",
        )
    return Revision(
        "Compras",
        "al_dia",
        f"habrían salido bien {g.aciertos} de {g.n}: {millones(g.real)} de media"
        f" (esperaba {millones(g.esperado)})",
    )


def proponer(
    bd, config: dict, ahora: datetime
) -> tuple[list[Revision], dict[str, dict]]:
    """Las revisiones y los parámetros nuevos de los modelos que salen con "propuesta"
    (para 🔧 Bot → 🧪 Modelos). Lo que cambia de golpe no se propone: hay que mirarlo a
    mano con `python main.py calibrar`."""
    datos = leer(bd, config, ahora)
    revisiones = _revisar(datos, config, ahora)
    propuestas = {r.modelo for r in revisiones if r.estado == "propuesta"}
    cambios = {}
    if "M3" in propuestas:
        cambios["tendencia_valor"] = proponer_valor(datos.valores, config)
    if "M5" in propuestas:
        cambios["rivales"] = proponer_rivales(datos.resueltas, datos.modelo, config)
    if "M1-M2" in propuestas:
        cambios |= proponer_puntos(datos.casos)
    return revisiones, {k: v for k, v in cambios.items() if v}


def proponer_valor(valores: pd.DataFrame, config: dict) -> dict:
    """Los pesos nuevos de M3. La revisión solo mira los de 7 días: los de 1 día se
    cambian si en los días nuevos no empeoran y no cambian de golpe; si no, se quedan
    los que hay. Van con sus franjas: así lo propuesto vale por sí solo."""
    cfg, umbral = config["tendencia_valor"], config["recalibracion"]
    desde = pd.Timestamp(_fecha(cfg["calibrado_hasta"]))
    franjas = cfg.get("franjas_valor") or ()
    p = backtest_valor.panel(valores, config["features"]["dias_volatilidad"])
    cambios: dict = {"franjas_valor": list(franjas)}
    for h in backtest_valor.HORIZONTES:
        clave = f"pesos_{h}d"
        validas = backtest_valor.filas_validas(p, h)
        nuevos = backtest_valor.ajustar(validas, h, franjas)
        comparacion = backtest_valor.validar_desde(p, h, cfg[clave], desde, franjas)
        if (
            comparacion is not None
            and comparacion[1].error_medio <= comparacion[0].error_medio
            and not _cambia_de_golpe(
                validas, cfg[clave], nuevos, franjas, umbral["cambio_prediccion"]
            )
        ):
            cambios[clave] = _redondear(nuevos)
        elif h == 7:
            return {}
        else:
            cambios[clave] = cfg[clave]
    return cambios | {"calibrado_hasta": str(p["fecha"].max().date())}


def _redondear(pesos):
    if isinstance(pesos, dict):
        return {k: round(v, 4) for k, v in pesos.items()}
    return [_redondear(w) for w in pesos]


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
    casos: list[backtest_puntos.Caso]
    acabadas: list[datetime]  # el fin efectivo de cada jornada acabada


def leer(bd, config: dict, ahora: datetime) -> _Datos:
    """Todo lo que miran las revisiones y `calibrar`."""
    historico = bd.valores_hasta(dia_madrid(ahora), 2 * 365)  # una vez para todo
    return _Datos(
        pd.DataFrame(bd.valores_todos(), columns=["jugador_id", "fecha", "valor"]),
        backtest_rivales.resueltas_desde_bd(bd, ahora),
        construir_modelo(
            cargar_datos(bd, ahora, historico),
            cargar_situacion(bd, ahora),
            config,
            ahora,
        ),
        backtest_puntos.recorrer(
            lambda c: cargar_datos(bd, c, historico), config, ahora
        ),
        [
            fin
            for _, fin in fechas_efectivas(bd.jornadas_todas()).values()
            if fin is not None and fin <= ahora
        ],
    )


def _revisar(datos: _Datos, config: dict, ahora: datetime) -> list[Revision]:
    datos_viejos = revisar_datos(datos.casos, datos.acabadas, ahora)
    return [
        revisar_valor(datos.valores, config, dia_madrid(ahora)),
        revisar_rivales(datos.resueltas, datos.modelo, config),
        revisar_puntos(datos.casos, config),
        revisar_sesgos(datos.casos),
        *([datos_viejos] if datos_viejos is not None else []),
    ]


def revisar(bd, config: dict, ahora: datetime) -> list[Revision]:
    """Todas las revisiones con lo que hay en la BD (sin red)."""
    return _revisar(leer(bd, config, ahora), config, ahora)
