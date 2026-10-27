"""Guardarraíles (plan C.5): reglas duras que se aplican al final. Puras.

Este archivo cubre los del once (3) y los datos desactualizados (5). Los de saldo,
ventas y exposición (1, 2, 4, 6) se añaden con las decisiones D1 y D2.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from logic.availability import PrediccionDisponibilidad
from logic.optimizer import Once


def validar_once(
    once: Once, disponibilidades: dict[int, PrediccionDisponibilidad], config: dict
) -> list[str]:
    """Problemas del once (lista vacía = válido): formación permitida, 11 jugadores
    distintos con 1 portero y los de cada posición que pide la formación, nadie sin
    posibilidad de jugar (lesionado o sancionado) y el capitán dentro del once."""
    problemas: list[str] = []
    if once.formacion not in config["liga"]["formaciones"]:
        problemas.append(f"Formación no permitida: {once.formacion}")
        return problemas

    defensas, medios, delanteros = (int(n) for n in once.formacion.split("-"))
    esperadas = {"POR": 1, "DEF": defensas, "MED": medios, "DEL": delanteros}
    if len(once.titulares) != sum(esperadas.values()) or len(
        set(once.titulares)
    ) != len(once.titulares):
        problemas.append(
            f"El once no tiene {sum(esperadas.values())} jugadores distintos"
        )
    for posicion, cuantos in esperadas.items():
        hay = once.posiciones.count(posicion)
        if hay != cuantos:
            problemas.append(
                f"Con {once.formacion} hacen falta {cuantos} {posicion} y hay {hay}"
            )
    for jugador_id in once.titulares:
        disp = disponibilidades.get(jugador_id)
        if disp is None or disp.p_juega <= 0:
            problemas.append(
                f"El jugador {jugador_id} no puede jugar (lesión o sanción)"
            )
    if once.capitan_id not in once.titulares:
        problemas.append("El capitán no está en el once")
    return problemas


def datos_frescos(
    datos_leidos_en: datetime | None, fecha_corte: datetime, config: dict
) -> bool:
    """¿Los datos de la liga se leyeron hace menos de `reglas.horas_max_datos`?"""
    if datos_leidos_en is None:
        return False
    maximo = timedelta(hours=config["reglas"]["horas_max_datos"])
    return fecha_corte - datos_leidos_en <= maximo
