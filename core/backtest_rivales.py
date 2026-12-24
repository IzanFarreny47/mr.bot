"""Fase 7: calibración de M5 (cuánto pujan los rivales) con lo que ha pasado.

Cada oferta del mercado que ha visto el bot acaba de dos maneras: la compra un
manager (alguien pujó) o caduca sin que nadie la compre. Una oferta dura hasta dos
mercados: si alguien puja se resuelve en el siguiente, así que la compra cuenta si
llega antes de su cierre (`HORAS_OFERTA` como mucho). Las que compré yo no dicen si
los rivales pujaban y no cuentan.

Para cada franja de `rivales.franjas_valor` se busca el `q_base` con el que el
modelo (con la actividad y las necesidades de cada rival de ahora) predice la misma
proporción de ofertas compradas que la observada. `python main.py calibrar` lo
enseña; cambiarlo es a mano.
"""

from __future__ import annotations

from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta

from logic.rivals import ModeloRivales, probabilidades_puja

HORAS_OFERTA = 27  # una oferta dura como mucho dos mercados (24 h) y algo de margen
HORAS_MARGEN = 3  # la compra puede figurar un poco después del cierre
MIN_OFERTAS = 20  # con menos en una franja, se usa la de todas juntas
_ITERACIONES = 50


@dataclass(frozen=True, slots=True)
class FranjaRivales:
    nombre: str
    ofertas: int
    compradas: float  # proporción observada
    predichas: float  # la que da el modelo con el `q_base` actual
    q_base_actual: float
    q_base_nuevo: float


def ofertas_resueltas(
    ofertas: list[dict], compras: list[dict], mi_id: int | None
) -> list[dict]:
    """Cada oferta con `comprada` (por un rival); sin las que compré yo."""
    salida = []
    for o in ofertas:
        cierre = o["fecha_cierre"]
        compra = next(
            (
                c
                for c in compras
                if c["jugador_id"] == o["jugador_id"]
                and cierre - timedelta(hours=HORAS_OFERTA)
                <= c["fecha"]
                <= cierre + timedelta(hours=HORAS_MARGEN)
            ),
            None,
        )
        if compra is not None and compra["comprador_id"] == mi_id:
            continue
        salida.append({**o, "comprada": compra is not None})
    return salida


def _p_alguien(oferta: dict, modelo: ModeloRivales, config: dict) -> float:
    nadie = 1.0
    for q in probabilidades_puja(oferta, modelo, config).values():
        nadie *= 1 - q
    return 1 - nadie


def _con_q(config: dict, q: float) -> dict:
    copia = deepcopy(config)
    copia["rivales"]["q_base"] = q
    return copia


def _q_para(ofertas: list[dict], objetivo: float, modelo, config: dict) -> float:
    """El `q_base` con el que la media de P(alguien puja) es `objetivo` (crece con
    q_base: bisección)."""
    bajo, alto = 0.0, 1.0
    for _ in range(_ITERACIONES):
        medio = (bajo + alto) / 2
        con_medio = _con_q(config, medio)
        prediccion = sum(_p_alguien(o, modelo, con_medio) for o in ofertas)
        if prediccion / len(ofertas) < objetivo:
            bajo = medio
        else:
            alto = medio
    return (bajo + alto) / 2


def calibrar(
    ofertas: list[dict], modelo: ModeloRivales, config: dict
) -> list[FranjaRivales]:
    """Por franja de valor (todas, para que el `q_base` propuesto se alinee con
    `franjas_valor`): ofertas, proporción comprada observada y predicha, y el
    `q_base` actual y el que la reproduce. Una franja sin ofertas repite el de la
    anterior (el de todas juntas si es la primera)."""
    if not ofertas:
        return []
    limites = sorted(config["rivales"]["franjas_valor"])
    nombres = _nombres_franjas(limites)
    grupos: list[list[dict]] = [[] for _ in nombres]
    for o in ofertas:
        grupos[bisect_right(limites, o["valor"] or o["precio_salida"])].append(o)
    todas = _q_para(ofertas, _proporcion(ofertas), modelo, config)
    salida = []
    anterior = todas
    for i, (nombre, grupo) in enumerate(zip(nombres, grupos, strict=True)):
        actual = config["rivales"]["q_base"]
        if isinstance(actual, list):
            actual = actual[min(i, len(actual) - 1)]
        if not grupo:
            salida.append(FranjaRivales(nombre, 0, 0.0, 0.0, actual, anterior))
            continue
        predichas = sum(_p_alguien(o, modelo, config) for o in grupo) / len(grupo)
        observada = _proporcion(grupo)
        nuevo = (
            _q_para(grupo, observada, modelo, config)
            if len(grupo) >= MIN_OFERTAS
            else todas
        )
        anterior = nuevo
        salida.append(
            FranjaRivales(nombre, len(grupo), observada, predichas, actual, nuevo)
        )
    return salida


def _proporcion(ofertas: list[dict]) -> float:
    return sum(o["comprada"] for o in ofertas) / len(ofertas)


def _nombres_franjas(limites: list[int]) -> list[str]:
    def m(x: int) -> str:
        return f"{x / 1_000_000:g}M"

    if not limites:
        return ["todas"]
    nombres = [f"< {m(limites[0])}"]
    nombres += [f"{m(a)}–{m(b)}" for a, b in zip(limites, limites[1:], strict=False)]
    return [*nombres, f"≥ {m(limites[-1])}"]


def resueltas_desde_bd(bd, ahora: datetime) -> list:
    """Las ofertas resueltas hasta `ahora` que sirven para calibrar (auditoría
    2026-11-19, M5-5):

    - Solo las de Mister (`vendedor_id` nulo): las que ponen los managers acaban
      vendidas a Mister y ningún rival las ha comprado nunca; contarlas como "no
      compradas" bajaba la probabilidad de puja un 18-27 %.
    - Hasta la última recogida que fue bien (leyó el feed): con el feed atrasado
      (equipo apagado, recogida a medias), las ofertas recientes contarían como no
      compradas. No vale la fecha del último evento: en días sin compras
      descartaría justo las ofertas que nadie compró."""
    ultima = bd.ultima_recogida_buena()
    hasta = min(ahora, ultima) if ultima is not None else ahora
    ofertas = [
        o
        for o in bd.ofertas_cerradas(hasta - timedelta(hours=HORAS_MARGEN))
        if o["vendedor_id"] is None
    ]
    compras = bd.compras_desde(
        min((o["fecha_cierre"] for o in ofertas), default=hasta)
        - timedelta(hours=HORAS_OFERTA)
    )
    return ofertas_resueltas(ofertas, compras, bd.mi_id())


def desde_bd(bd, config: dict, ahora: datetime, modelo: ModeloRivales):
    """Las ofertas resueltas hasta `ahora` y su calibración."""
    return calibrar(resueltas_desde_bd(bd, ahora), modelo, config)
