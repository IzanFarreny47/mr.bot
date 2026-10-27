"""Guardarraíles (plan C.5): reglas duras que se aplican al final. Puras.

Este archivo cubre los del once (3), los datos desactualizados (5) y los de las pujas
(1 saldo y 6 exposición, con D1). El 4 (recorte por confianza) lo aplica `compras.py`
al calcular la puja máxima. El 2 (ventas) es `validar_ventas`, con D2.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

from logic.availability import PrediccionDisponibilidad
from logic.features import Situacion
from logic.optimizer import Once, mejores_onces
from logic.tipos import Recomendacion
from logic.valuation import PerfilJugador, candidatos_jornada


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


def saldo_proyectado(situacion: Situacion) -> int | None:
    """Saldo tras resolverse las pujas y ventas pendientes (o el actual si falta)."""
    if situacion.saldo_futuro is not None:
        return situacion.saldo_futuro
    return situacion.saldo


def disponible_pujas(situacion: Situacion, config: dict) -> int:
    """Euros que se pueden comprometer en pujas nuevas: saldo proyectado menos la
    reserva mínima. Sin saldo conocido, 0."""
    saldo = saldo_proyectado(situacion)
    if saldo is None:
        return 0
    return max(0, saldo - config["mercado"]["reserva_minima"])


def tope_exposicion(patrimonio: int, config: dict) -> int:
    """Máximo en un solo jugador: `max_exposicion_jugador` × patrimonio."""
    return int(config["mercado"]["max_exposicion_jugador"] * max(0, patrimonio))


def plazas_libres(situacion: Situacion, config: dict) -> int:
    return max(0, config["liga"]["plantilla_max"] - len(situacion.mis_jugadores))


def validar_pujas(
    recomendaciones: list[Recomendacion], situacion: Situacion, config: dict
) -> list[str]:
    """Problemas de las pujas recomendadas (lista vacía = válidas). Cada una: entre el
    precio de salida y su máxima (y bajo el tope de exposición). Todas juntas, contando
    que se ganan todas: caben en el saldo disponible, sin dejar el saldo proyectado
    negativo, y en las plazas libres."""
    pujas = [r for r in recomendaciones if r.tipo == "puja"]
    problemas: list[str] = []
    for r in pujas:
        d = r.detalle
        nombre = d.get("nombre", r.jugador_id)
        if r.importe is None or r.importe < d["precio_salida"]:
            problemas.append(
                f"La puja por {nombre} está por debajo del precio de salida"
            )
        elif r.importe > d["puja_maxima"]:
            problemas.append(f"La puja por {nombre} supera su puja máxima")
        if r.importe is not None and r.importe > d.get("tope_exposicion", r.importe):
            problemas.append(f"La puja por {nombre} supera el límite de exposición")
    total = sum(r.importe or 0 for r in pujas)
    if total > disponible_pujas(situacion, config):
        problemas.append(
            "Las pujas juntas superan el saldo disponible sobre la reserva"
        )
    saldo = saldo_proyectado(situacion)
    if pujas and (saldo is None or saldo - total < 0):
        problemas.append("Las pujas dejarían el saldo proyectado en negativo")
    if len(pujas) > plazas_libres(situacion, config):
        problemas.append("Hay más pujas que plazas libres en la plantilla")
    return problemas


def problemas_plantilla(
    plantilla: list[PerfilJugador],
    config: dict,
    exigir_completo: bool = True,
    antes: list[PerfilJugador] | None = None,
) -> list[str]:
    """Problemas de una plantilla para la próxima jornada (lista vacía = válida):
    bajo los `liga.minimos_posicion` o sin un once posible. Con `exigir_completo`, el
    mejor once tampoco puede incluir a nadie con P(jugar) bajo el umbral.

    Con `antes` (la plantilla antes de vender), una posición que ya estaba bajo el
    mínimo solo es problema si se reduce aún más: si no, con 4 defensas y mínimo 5
    no se podría vender ni a un delantero."""
    problemas: list[str] = []
    for posicion, minimo in config["liga"]["minimos_posicion"].items():
        hay = sum(1 for p in plantilla if p.posicion == posicion)
        habia = (
            sum(1 for p in antes if p.posicion == posicion)
            if antes is not None
            else minimo
        )
        if hay < minimo and hay < habia:
            problemas.append(f"Quedarían {hay} {posicion} y el mínimo es {minimo}")
    onces = mejores_onces(candidatos_jornada(plantilla, 0), config, n=1)
    if not onces:
        problemas.append("La plantilla se quedaría sin un once válido")
    elif exigir_completo and not onces[0].completo:
        problemas.append("El once incluiría titulares con poca probabilidad de jugar")
    return problemas


def validar_ventas(
    vendidos: Iterable[int], plantilla: list[PerfilJugador], config: dict
) -> list[str]:
    """Problemas de vender a `vendidos` de mi `plantilla` (guardarraíl 2): sin once
    válido o bajo los mínimos por posición. Si el once ya no era completo antes de
    vender (lesiones), no se exige que lo sea después."""
    fuera = set(vendidos)
    antes = mejores_onces(candidatos_jornada(plantilla, 0), config, n=1)
    resto = [p for p in plantilla if p.jugador_id not in fuera]
    return problemas_plantilla(
        resto, config, bool(antes) and antes[0].completo, antes=plantilla
    )
