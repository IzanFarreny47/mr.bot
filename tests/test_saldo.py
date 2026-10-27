import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime

from logic.features import JornadaProxima, Situacion
from logic.saldo import (
    gestionar_saldo,
    mercados_antes_de_jornada,
    saldo_proyectado_jornada,
)
from logic.tipos import Recomendacion
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import CORTE, contexto, features_jugador
from tests.test_ventas import PRECIO, plantilla_chica

MIS = plantilla_chica()  # 16 jugadores, ids 1-16
# CORTE son las 14:00 de Madrid del 18-oct (CEST): queda el mercado de las 17:00.
INICIO_HOY = datetime(2026, 10, 18, 20, tzinfo=UTC)  # 22:00 de Madrid
INICIO_EN_3_DIAS = datetime(2026, 10, 21, 18, tzinfo=UTC)


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def puja(importe, jid=100) -> Recomendacion:
    return Recomendacion("puja", "pujar", jid, importe, 1.0, 1.0, (), {})


def situacion(
    saldo=10_000_000, *, futuro=..., inicio=INICIO_EN_3_DIAS, mis=MIS, mercado=()
):
    return Situacion(
        CORTE,
        mi_id=99,
        mis_jugadores=tuple(p.jugador_id for p in mis),
        saldo=saldo,
        saldo_futuro=saldo if futuro is ... else futuro,
        mercado=tuple(mercado),
        proxima_jornada=JornadaProxima(108, 8, inicio) if inicio else None,
    )


def gestionar(sit, pujas=(), mis=MIS, config=CONFIG, *args):
    feats = contexto(
        [
            features_jugador(
                jugador_id=p.jugador_id, nombre=f"J{p.jugador_id}", posicion=p.posicion
            )
            for p in mis
        ]
    )
    return gestionar_saldo(
        sit, pujas, {p.jugador_id: p for p in mis}, feats, PRECIO, config, *args
    )


# --- Saldo proyectado ---


def test_saldo_proyectado_resta_todas_las_pujas_como_si_se_ganaran():
    sit = situacion(10_000_000)
    assert saldo_proyectado_jornada(
        sit, [puja(3_000_000), puja(4_000_000)], CONFIG
    ) == (3_000_000)
    assert saldo_proyectado_jornada(sit, [], CONFIG) == 10_000_000


def test_saldo_proyectado_parte_del_saldo_futuro_si_lo_hay():
    sit = situacion(10_000_000, futuro=6_000_000)
    assert saldo_proyectado_jornada(sit, [puja(1_000_000)], CONFIG) == 5_000_000


def test_saldo_proyectado_solo_cuenta_las_pujas():
    otra = replace(puja(9_000_000), tipo="venta")
    assert saldo_proyectado_jornada(situacion(10_000_000), [otra], CONFIG) == 10_000_000


def test_saldo_proyectado_puede_ser_negativo():
    sit = situacion(1_000_000)
    assert saldo_proyectado_jornada(sit, [puja(4_000_000)], CONFIG) == -3_000_000


def test_los_gastos_de_clausulas_restan_del_saldo_proyectado():
    sit = situacion(10_000_000)
    assert saldo_proyectado_jornada(
        sit, [puja(3_000_000)], CONFIG, 2_000_000, 4_000_000
    ) == (5_000_000)
    assert saldo_proyectado_jornada(sit, [], CONFIG, gastos=11_000_000) == -1_000_000


def test_gestionar_saldo_cuenta_los_clausulazos_y_blindajes_como_gasto():
    sit = situacion(10_000_000)
    feats = contexto(
        [
            features_jugador(
                jugador_id=p.jugador_id, nombre=f"J{p.jugador_id}", posicion=p.posicion
            )
            for p in MIS
        ]
    )
    r = gestionar_saldo(
        sit, [], {p.jugador_id: p for p in MIS}, feats, PRECIO, CONFIG, 0, 9_000_000
    )
    assert r.saldo_proyectado == 1_000_000
    assert r.inputs["clausulas"] == 9_000_000
    assert any("reserva mínima" in a for a in r.alertas)  # 1M < reserva de 2M


# --- Mercados antes de la jornada ---


def test_mercados_antes_de_jornada_cuenta_los_de_madrid_entre_el_corte_y_el_inicio():
    # 14:00 de Madrid del 18 → 22:00 del mismo día: solo el de las 17:00.
    assert mercados_antes_de_jornada(CORTE, INICIO_HOY, CONFIG) == 1
    # Hasta las 20:00 del 21: 17:00 del 18 y los dos de cada uno de los días 19-21.
    assert mercados_antes_de_jornada(CORTE, INICIO_EN_3_DIAS, CONFIG) == 7


def test_el_mercado_de_la_hora_exacta_del_corte_o_del_inicio_no_cuenta():
    a_las_5 = utc(2026, 10, 18, 3)  # 05:00 de Madrid
    assert mercados_antes_de_jornada(a_las_5, utc(2026, 10, 18, 15), CONFIG) == 0
    assert mercados_antes_de_jornada(a_las_5, utc(2026, 10, 18, 15, 1), CONFIG) == 1


def test_sin_tiempo_o_con_la_jornada_ya_empezada_no_quedan_mercados():
    assert mercados_antes_de_jornada(CORTE, CORTE, CONFIG) == 0
    assert mercados_antes_de_jornada(INICIO_HOY, CORTE, CONFIG) == 0


def test_mercados_antes_de_jornada_respeta_el_cambio_de_hora():
    # El 25-oct-2026 se pasa de CEST a CET: las 17:00 de Madrid son las 16:00 UTC.
    corte = utc(2026, 10, 25, 3)  # 04:00 de Madrid (CET)
    assert mercados_antes_de_jornada(corte, utc(2026, 10, 25, 15, 30), CONFIG) == 1
    assert mercados_antes_de_jornada(corte, utc(2026, 10, 25, 16, 30), CONFIG) == 2
    # Y en verano son las 15:00 UTC.
    corte = utc(2026, 7, 1, 2)
    assert mercados_antes_de_jornada(corte, utc(2026, 7, 1, 14, 30), CONFIG) == 1
    assert mercados_antes_de_jornada(corte, utc(2026, 7, 1, 15, 30), CONFIG) == 2


def test_los_horarios_de_los_mercados_salen_de_config():
    cfg = deepcopy(CONFIG)
    cfg["horarios"]["mercados"] = ["05:00", "12:00", "17:00"]
    assert mercados_antes_de_jornada(CORTE, INICIO_HOY, cfg) == 1  # 14:00 → solo 17:00
    assert mercados_antes_de_jornada(utc(2026, 10, 18, 3), INICIO_HOY, cfg) == 2


# --- Alertas ---


def test_saldo_negativo_da_alerta_urgente_con_plan_de_venta():
    sit = situacion(5_000_000)
    r = gestionar(sit, [puja(8_000_000)])
    assert r.saldo_proyectado == -3_000_000
    (alerta,) = r.alertas
    assert alerta.startswith("URGENTE")
    assert "-3.000.000 €" in alerta
    (rec,) = r.recomendaciones
    assert (rec.tipo, rec.accion) == ("saldo", "cubrir_saldo")
    assert rec.detalle["urgente"] is True
    (mejor, *_) = r.plan
    assert mejor.suficiente
    # Hay que reunir lo que falta para llegar a 0 y la reserva.
    assert mejor.ingreso >= 3_000_000 + CONFIG["mercado"]["reserva_minima"]
    assert rec.detalle["plan"]["jugadores"] == list(mejor.jugadores)
    assert r.inputs["plan"][0]["ingreso"] == mejor.ingreso
    json.dumps(r.inputs)


def test_el_plan_del_saldo_usa_el_saldo_sin_las_pujas():
    # Con saldo 5M y pujas de 8M faltan 3M + 2M de reserva: un plan de 4M no vale.
    r = gestionar(situacion(5_000_000), [puja(8_000_000)])
    assert sum(p.valor for p in MIS if p.jugador_id in r.plan[0].jugadores) >= 5_000_000


def test_ultimo_mercado_antes_de_la_jornada_lo_dice():
    r = gestionar(situacion(5_000_000, inicio=INICIO_HOY), [puja(8_000_000)])
    assert "Último mercado antes de la jornada: actúa hoy" in r.alertas[0]
    assert r.inputs["mercados_antes_de_jornada"] == 1


def test_sin_mercados_restantes_tambien_avisa_de_que_hay_que_actuar_hoy():
    sit = situacion(5_000_000, inicio=utc(2026, 10, 18, 13))
    r = gestionar(sit, [puja(8_000_000)])
    assert "Ya no queda ningún mercado antes de la jornada: actúa hoy" in r.alertas[0]


def test_con_margen_de_mercados_la_alerta_no_dice_actua_hoy():
    r = gestionar(situacion(5_000_000), [puja(8_000_000)])
    assert r.inputs["mercados_antes_de_jornada"] == 7
    assert "actúa hoy" not in r.alertas[0]


def test_el_umbral_de_mercados_sale_de_config():
    cfg = deepcopy(CONFIG)
    cfg["saldo"]["mercados_aviso"] = 7
    r = gestionar(situacion(5_000_000), [puja(8_000_000)], config=cfg)
    assert "Último mercado antes de la jornada: actúa hoy" in r.alertas[0]
    cfg["saldo"]["mercados_aviso"] = 0
    r = gestionar(
        situacion(5_000_000, inicio=INICIO_HOY), [puja(8_000_000)], config=cfg
    )
    assert "actúa hoy" not in r.alertas[0]


def test_reserva_no_cubierta_da_alerta_suave_sin_plan():
    sit = situacion(5_000_000)
    r = gestionar(sit, [puja(4_000_000)])  # queda 1M < reserva 2M
    assert r.saldo_proyectado == 1_000_000
    (alerta,) = r.alertas
    assert not alerta.startswith("URGENTE")
    assert "por debajo de la reserva mínima (2.000.000 €)" in alerta
    (rec,) = r.recomendaciones
    assert (rec.accion, rec.detalle["urgente"]) == ("reponer_reserva", False)
    assert r.plan == ()


def test_la_reserva_sale_de_config():
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["reserva_minima"] = 500_000
    assert gestionar(situacion(5_000_000), [puja(4_000_000)], config=cfg).alertas == ()


def test_saldo_suficiente_no_da_alertas():
    r = gestionar(situacion(10_000_000), [puja(3_000_000)])
    assert r.alertas == ()
    assert r.recomendaciones == ()
    assert r.saldo_proyectado == 7_000_000
    assert r.inputs["pujas"] == 3_000_000


def test_el_saldo_justo_en_la_reserva_no_alerta():
    assert gestionar(situacion(5_000_000), [puja(3_000_000)]).alertas == ()


def test_sin_saldo_conocido_avisa_sin_inventar_alertas():
    sit = situacion(None, futuro=None)
    r = gestionar(sit, [])
    assert r.recomendaciones == ()
    assert "No se conoce tu saldo" in r.alertas[0]


def test_si_no_se_puede_reunir_lo_dice_en_la_alerta_urgente():
    # Con 14 jugadores justos de mínimos y 2 porteros, hay con qué ingresar poco.
    mis = [p for p in MIS if p.jugador_id not in (15, 16)]
    r = gestionar(situacion(-80_000_000, mis=mis), [], mis=mis)
    (rec,) = r.recomendaciones
    assert not r.plan[0].suficiente
    assert any("No se llega a" in f.descripcion for f in rec.factores)


def test_sin_jornada_proxima_no_calcula_mercados_pero_sigue_avisando():
    r = gestionar(situacion(5_000_000, inicio=None), [puja(8_000_000)])
    assert r.inputs["mercados_antes_de_jornada"] is None
    assert r.alertas[0].startswith("URGENTE")
    assert "actúa hoy" not in r.alertas[0]


# --- Sin doble cuenta y blindajes ---


def test_el_plan_de_emergencia_no_incluye_a_quien_ya_sale():
    sit = situacion(5_000_000)
    plan = gestionar(sit, [puja(8_000_000)]).plan[0].jugadores
    assert plan
    # El mismo escenario, con esos jugadores ya vendidos por otra recomendación.
    r = gestionar(sit, [puja(8_000_000)], MIS, CONFIG, 0, 0, 0, set(plan))
    assert not set(plan) & set(r.plan[0].jugadores)
    assert not set(plan) & set(r.recomendaciones[0].detalle["plan"]["jugadores"])


def test_los_blindajes_no_disparan_el_aviso_de_reponer_la_reserva():
    # 5M − 4M de blindajes = 1M, bajo la reserva de 2M; pero blindar puede usarla.
    r = gestionar(situacion(5_000_000), (), MIS, CONFIG, 0, 4_000_000, 4_000_000)
    assert r.saldo_proyectado == 1_000_000
    assert r.alertas == ()
    assert r.recomendaciones == ()
    assert r.inputs["blindajes"] == 4_000_000


def test_los_clausulazos_si_disparan_el_aviso_de_reponer_la_reserva():
    # Mismo gasto, pero en clausulazos (que respetan la reserva): sí avisa.
    r = gestionar(situacion(5_000_000), (), MIS, CONFIG, 0, 4_000_000, 0)
    assert r.recomendaciones[0].accion == "reponer_reserva"


def test_el_aviso_de_la_reserva_cuenta_los_clausulazos_pero_no_los_blindajes():
    # 5M − 3,5M de gasto, 1M de ellos en blindajes: sin blindajes quedan 2,5M (> 2M).
    r = gestionar(situacion(5_000_000), (), MIS, CONFIG, 0, 3_500_000, 1_000_000)
    assert r.alertas == ()
    # Con 4M de clausulazos quedarían 1M sin contar blindajes.
    r = gestionar(situacion(5_000_000), (), MIS, CONFIG, 0, 5_000_000, 1_000_000)
    assert r.recomendaciones[0].importe == 1_000_000


def test_con_los_blindajes_el_saldo_negativo_sigue_dando_la_alerta_urgente():
    r = gestionar(situacion(5_000_000), (), MIS, CONFIG, 0, 6_000_000, 6_000_000)
    assert r.saldo_proyectado == -1_000_000
    assert r.alertas[0].startswith("URGENTE")
