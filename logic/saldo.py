"""D6: gestión de saldo (plan C.4). Pura.

Saldo negativo al empezar la jornada = 0 puntos, así que el saldo proyectado cuenta
todas las pujas recomendadas como ganadas (son ciegas). Si queda negativo, alerta
urgente con un plan de venta (`ventas.vender_para`); si queda bajo la reserva, aviso.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta

from core.tiempo import MADRID, dia_madrid
from logic.features import Features, Situacion
from logic.rules import saldo_proyectado
from logic.tipos import Factor, Recomendacion
from logic.valuation import PerfilJugador, PrecioPunto
from logic.ventas import PlanVenta, vender_para


@dataclass(frozen=True, slots=True)
class ResultadoSaldo:
    saldo_proyectado: int
    alertas: tuple[str, ...]
    recomendaciones: tuple[Recomendacion, ...]  # tipo "saldo"
    plan: tuple[PlanVenta, ...]  # vacío si no hace falta vender
    inputs: dict


def _euros(x: int) -> str:
    return f"{x:,}".replace(",", ".") + " €"


def saldo_proyectado_jornada(
    situacion: Situacion,
    pujas_recomendadas: Iterable[Recomendacion],
    config: dict,
    ingresos: int = 0,
    gastos: int = 0,
) -> int:
    """Saldo al empezar la jornada: el saldo futuro (o el actual) menos TODAS las pujas
    recomendadas, como si se ganaran todas, más los `ingresos` (ofertas recibidas que
    se recomienda aceptar, D5) y menos los `gastos` (clausulazos y blindajes que se
    recomiendan, D4). Sin saldo conocido, parte de 0."""
    pujas = sum(r.importe or 0 for r in pujas_recomendadas if r.tipo == "puja")
    return (saldo_proyectado(situacion) or 0) - pujas + ingresos - gastos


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
    pujas_recomendadas: Iterable[Recomendacion],
    perfiles: dict[int, PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    config: dict,
    ingresos_ofertas: int = 0,
    gastos_clausulas: int = 0,
    gastos_blindajes: int = 0,
    ya_salen: Collection[int] = (),
) -> ResultadoSaldo:
    """`gastos_clausulas` es todo el gasto de D4 (clausulazos y blindajes) y
    `gastos_blindajes` la parte que son blindajes: blindar puede usar la reserva, así
    que el aviso de reponerla se calcula sin ellos (el saldo negativo, con todo).
    `ya_salen`: jugadores que ya se van (ofertas que se aceptan, ventas recomendadas),
    que no pueden entrar otra vez en el plan de venta de emergencia."""
    pujas = [r for r in pujas_recomendadas if r.tipo == "puja"]
    total_pujas = sum(r.importe or 0 for r in pujas)
    proyectado = saldo_proyectado_jornada(
        situacion, pujas, config, ingresos_ofertas, gastos_clausulas
    )
    reserva = config["mercado"]["reserva_minima"]
    inicio = situacion.proxima_jornada.inicio if situacion.proxima_jornada else None
    mercados = (
        mercados_antes_de_jornada(situacion.fecha_corte, inicio, config)
        if inicio is not None
        else None
    )
    inputs = {
        "saldo": situacion.saldo,
        "saldo_futuro": situacion.saldo_futuro,
        "pujas": total_pujas,
        "ofertas_aceptadas": ingresos_ofertas,
        "clausulas": gastos_clausulas,
        "blindajes": gastos_blindajes,
        "saldo_proyectado": proyectado,
        "reserva_minima": reserva,
        "mercados_antes_de_jornada": mercados,
        "plan": [],
        "alertas": [],
    }
    if situacion.saldo is None and situacion.saldo_futuro is None:
        aviso = "No se conoce tu saldo: no se puede comprobar el de la jornada"
        inputs["alertas"] = [aviso]
        return ResultadoSaldo(proyectado, (aviso,), (), (), inputs)

    alertas: list[str] = []
    recomendaciones: list[Recomendacion] = []
    plan: list[PlanVenta] = []
    if proyectado < 0:
        texto = (
            f"URGENTE: tu saldo al empezar la jornada sería {_euros(proyectado)} y "
            "con saldo negativo no puntúas"
        )
        if mercados is not None and mercados <= config["saldo"]["mercados_aviso"]:
            texto += ". " + (
                "Último mercado antes de la jornada: actúa hoy"
                if mercados
                else "Ya no queda ningún mercado antes de la jornada: actúa hoy"
            )
        alertas.append(texto)
        # El plan parte del saldo ya sin las pujas y busca dejar la reserva.
        sin_pujas = replace(situacion, saldo=proyectado, saldo_futuro=proyectado)
        plan = vender_para(
            reserva, sin_pujas, perfiles, features, precio, config, ya_salen
        )
        mejor = plan[0]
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
                    "urgente": True,
                    "saldo_proyectado": proyectado,
                    "mercados_antes_de_jornada": mercados,
                    "plan": _plan_a_dict(mejor),
                },
            )
        )
    elif (sin_blindajes := proyectado + gastos_blindajes) < reserva:
        texto = (
            f"Tu saldo al empezar la jornada sería {_euros(sin_blindajes)}, por debajo "
            f"de la reserva mínima ({_euros(reserva)})"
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
    inputs["plan"] = [_plan_a_dict(p) for p in plan]
    inputs["alertas"] = list(alertas)
    return ResultadoSaldo(
        proyectado, tuple(alertas), tuple(recomendaciones), tuple(plan), inputs
    )
