"""D6: gestión de saldo (plan C.4). Pura.

Saldo negativo al empezar la jornada = 0 puntos, así que el saldo proyectado cuenta
todas las pujas recomendadas como ganadas (son ciegas). Si queda negativo, alerta
urgente con un plan de venta (`ventas.vender_para`); si queda bajo la reserva, aviso.
Si lo que falta son pujas que D1 ha decidido pagar vendiendo (`plan.financiado`), no
es una sorpresa: se dice qué poner a la venta, sin alarma.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING

from core.tiempo import MADRID, dia_madrid
from logic.features import Features, Situacion
from logic.formato import euros
from logic.rules import saldo_proyectado
from logic.tipos import Factor, Recomendacion
from logic.valuation import PerfilJugador, PrecioPunto
from logic.ventas import PlanVenta, plan_financiacion, vender_para

if TYPE_CHECKING:
    from logic.plan import PlanDia


@dataclass(frozen=True, slots=True)
class ResultadoSaldo:
    recomendaciones: tuple[Recomendacion, ...]  # tipo "saldo"
    planes_venta: tuple[PlanVenta, ...]  # vacío si no hace falta vender
    inputs: dict


def inicio_que_importa(situacion) -> datetime | None:
    """El inicio de la jornada con que se mira el saldo (y si quedan mercados): la
    próxima o, si ya ha empezado, la siguiente (empezarla con saldo es lo que
    importa). Lo usan D6 y la financiación de pujas (D1), para que no se
    contradigan (auditoría 2026-11-19, D-2)."""
    inicio = situacion.proxima_jornada.inicio if situacion.proxima_jornada else None
    if inicio is not None and inicio <= situacion.fecha_corte:
        inicio = min(situacion.inicios_jornadas, default=None)
    return inicio


def mercados_antes_de_jornada(
    fecha_corte: datetime, inicio_jornada: datetime, config: dict
) -> int:
    """Cuántos mercados (`horarios.mercados`, hora de Madrid) hay después de
    `fecha_corte` y antes de `inicio_jornada` (el de la hora del corte ya pasó)."""
    horas = [time.fromisoformat(h) for h in config["horarios"]["mercados"]]
    dia = dia_madrid(fecha_corte)
    ultimo = dia_madrid(inicio_jornada)
    total = 0
    while dia <= ultimo:
        for hora in horas:
            momento = datetime.combine(dia, hora, tzinfo=MADRID)
            if fecha_corte < momento < inicio_jornada:
                total += 1
        dia += timedelta(days=1)
    return total


def _plan_a_dict(plan: PlanVenta) -> dict:
    return {
        "jugadores": list(plan.jugadores),
        "ingreso": plan.ingreso,
        "perdida_ep_h": plan.perdida_ep_h,
        "valor_futuro_perdido": plan.valor_futuro_perdido,
        "suficiente": plan.suficiente,
    }


def gestionar_saldo(
    situacion: Situacion,
    perfiles: dict[int, PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    config: dict,
    plan: PlanDia,
) -> ResultadoSaldo:
    """El saldo al empezar la jornada sale del `plan`: el saldo futuro (o el actual)
    menos TODAS las pujas, como si se ganaran todas, más las ofertas que se aceptan y
    menos las cláusulas (clausulazos y blindajes). Blindar puede usar la reserva, así
    que el aviso de reponerla se calcula sin los blindajes (el saldo negativo, con
    todo). Los de las ofertas que se aceptan (`plan.cobrados`) ya suman en el saldo y no
    pueden entrar otra vez en el plan de venta de emergencia; los que solo se
    recomienda vender sí: su dinero no está contado, y dejarlos fuera hacía vender al
    portero titular teniendo a otro que sobraba."""
    proyectado = plan.saldo_jornada
    reserva = plan.reserva
    inicio = inicio_que_importa(situacion)
    mercados = (
        mercados_antes_de_jornada(situacion.fecha_corte, inicio, config)
        if inicio is not None
        else None
    )
    inputs = {
        "saldo": situacion.saldo,
        "saldo_futuro": situacion.saldo_futuro,
        "pujas": plan.pujas,
        "ofertas_aceptadas": plan.ofertas_aceptadas,
        "clausulas": plan.gasto_clausulas,
        "blindajes": plan.blindajes,
        "saldo_proyectado": proyectado,
        "reserva_minima": reserva,
        "mercados_antes_de_jornada": mercados,
        "plan": [],
        "alertas": [],
    }
    if situacion.saldo is None and situacion.saldo_futuro is None:
        aviso = "No se conoce tu saldo: no se puede comprobar el de la jornada"
        inputs["alertas"] = [aviso]
        return ResultadoSaldo((), (), inputs)

    alertas: list[str] = []
    recomendaciones: list[Recomendacion] = []
    venta: list[PlanVenta] = []
    falta = reserva - proyectado
    # Las mismas ventas que D1 ha contado para pagar las pujas (sin excluir las que
    # también recomienda D2: es la misma venta). Si algo posterior aumenta lo que
    # falta, el plan lo cubre entero; si no hay ventas que lleguen, alarma.
    financiacion = (
        plan_financiacion(falta, situacion, perfiles, features, precio, config)
        if plan.financiado > 0 and falta > 0
        else None
    )
    if financiacion is not None and financiacion.suficiente:
        mejor = financiacion
        venta = [mejor]
        texto = (
            f"Para pagar las pujas, pon a la venta jugadores por {euros(falta)} "
            "antes de que empiece la jornada"
        )
        recomendaciones.append(
            Recomendacion(
                tipo="saldo",
                accion="vender_para_pujar",
                jugador_id=None,
                importe=falta,
                score=float(falta),
                confianza=1.0,
                factores=(Factor(texto, float(-falta)), *mejor.factores),
                detalle={
                    "urgente": False,
                    "saldo_proyectado": proyectado,
                    "mercados_antes_de_jornada": mercados,
                    "plan": _plan_a_dict(mejor),
                },
            )
        )
    elif proyectado < 0:
        # El plan parte del saldo ya sin las pujas y busca dejar la reserva.
        sin_pujas = replace(situacion, saldo=proyectado, saldo_futuro=proyectado)
        venta = vender_para(
            reserva, sin_pujas, perfiles, features, precio, config, plan.cobrados
        )
        mejor = venta[0]
        # Si solo falta por pujas que a lo mejor no se ganan, hay ventas que lo cubren y
        # quedan mercados para hacerlas, no es una alarma (sonaba a diario). Las que ya
        # están puestas en Mister son lo que va del saldo al saldo futuro.
        puestas = 0
        if situacion.saldo is not None:
            puestas = max(0, situacion.saldo - saldo_proyectado(situacion))
        urgente = (
            mercados is None
            or mercados <= config["saldo"]["mercados_alarma"]
            or proyectado + plan.pujas + puestas < 0
            or not mejor.suficiente
        )
        texto = (
            f"{'URGENTE: tu' if urgente else 'Si ganas todas tus pujas, tu'} saldo al "
            f"empezar la jornada sería {euros(proyectado)} y con saldo negativo no "
            "puntúas"
        )
        if mercados is not None and mercados <= config["saldo"]["mercados_aviso"]:
            texto += ". " + (
                "Último mercado antes de la jornada: actúa hoy"
                if mercados
                else "Ya no queda ningún mercado antes de la jornada: actúa hoy"
            )
        if urgente:  # si no, ya va con las ventas
            alertas.append(texto)
        factores = [Factor(texto, float(proyectado)), *mejor.factores]
        recomendaciones.append(
            Recomendacion(
                tipo="saldo",
                accion="cubrir_saldo",
                jugador_id=None,
                importe=proyectado,
                score=float(-proyectado),
                confianza=1.0,
                factores=tuple(factores),
                detalle={
                    "urgente": urgente,
                    "saldo_proyectado": proyectado,
                    "mercados_antes_de_jornada": mercados,
                    "plan": _plan_a_dict(mejor),
                },
            )
        )
    elif (sin_blindajes := proyectado + plan.blindajes) < reserva:
        texto = (
            f"Tu saldo al empezar la jornada sería {euros(sin_blindajes)}, por debajo "
            f"de la reserva mínima ({euros(reserva)})"
        )
        alertas.append(texto)
        recomendaciones.append(
            Recomendacion(
                tipo="saldo",
                accion="reponer_reserva",
                jugador_id=None,
                importe=sin_blindajes,
                score=float(reserva - sin_blindajes),
                confianza=1.0,
                factores=(Factor(texto, float(sin_blindajes - reserva)),),
                detalle={
                    "urgente": False,
                    "saldo_proyectado": sin_blindajes,
                    "mercados_antes_de_jornada": mercados,
                },
            )
        )
    inputs["plan"] = [_plan_a_dict(p) for p in venta]
    inputs["alertas"] = list(alertas)
    return ResultadoSaldo(tuple(recomendaciones), tuple(venta), inputs)
