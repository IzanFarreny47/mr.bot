import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from logic.features import JornadaProxima
from logic.saldo import gestionar_saldo, mercados_antes_de_jornada
from logic.tipos import Recomendacion
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import (
    CORTE,
    PRECIO,
    contexto_de,
    plan_de,
    plantilla_chica,
    puja,
    rec,
    situacion,
)

MIS = plantilla_chica()  # 16 jugadores, ids 1-16
# CORTE son las 14:00 de Madrid del 18-oct (CEST): queda el mercado de las 17:00.
INICIO_HOY = datetime(2026, 10, 18, 20, tzinfo=UTC)  # 22:00 de Madrid
INICIO_EN_3_DIAS = datetime(2026, 10, 21, 18, tzinfo=UTC)


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def blindaje(importe) -> Recomendacion:
    return rec("clausula", "blindar", importe, 1)


def clausulazo(importe) -> Recomendacion:
    return rec("clausula", "clausular", importe, 200)


def vendido(jid) -> Recomendacion:
    return rec("venta", "vender", 1_000_000, jid)


def en_jornada(saldo=10_000_000, *, futuro=..., inicio=INICIO_EN_3_DIAS, mis=MIS):
    return situacion(
        mis,
        saldo=saldo,
        saldo_futuro=futuro,
        proxima_jornada=JornadaProxima(108, 8, inicio) if inicio else None,
    )


def gestionar(sit, recomendaciones=(), mis=MIS, config=CONFIG):
    """D6 con el plan del día tras aplicar `recomendaciones` (pujas, cláusulas...)."""
    return gestionar_saldo(
        sit,
        {p.jugador_id: p for p in mis},
        contexto_de(mis),
        PRECIO,
        config,
        plan_de(sit, *recomendaciones, config=config),
    )


def test_gestionar_saldo_cuenta_los_clausulazos_y_blindajes_como_gasto():
    sit = en_jornada(10_000_000)
    r = gestionar(sit, [clausulazo(9_000_000)])
    assert r.inputs["saldo_proyectado"] == 1_000_000
    assert r.inputs["clausulas"] == 9_000_000
    assert any("reserva mínima" in a for a in r.inputs["alertas"])  # 1M < reserva 2M


def test_el_saldo_y_los_totales_del_plan_salen_en_inputs():
    sit = en_jornada(10_000_000)
    r = gestionar(
        sit,
        [puja(3_000_000), rec("oferta_recibida", "aceptar", 2_000_000, 1), blindaje(1)],
    )
    assert r.inputs["pujas"] == 3_000_000
    assert r.inputs["ofertas_aceptadas"] == 2_000_000
    assert r.inputs["blindajes"] == 1
    assert r.inputs["saldo_proyectado"] == 10_000_000 - 3_000_000 + 2_000_000 - 1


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
    sit = en_jornada(5_000_000, inicio=INICIO_HOY)
    r = gestionar(sit, [puja(8_000_000)])
    assert r.inputs["saldo_proyectado"] == -3_000_000
    (alerta,) = r.inputs["alertas"]
    assert alerta.startswith("URGENTE")
    assert "-3.000.000 €" in alerta
    (rec,) = r.recomendaciones
    assert (rec.tipo, rec.accion) == ("saldo", "cubrir_saldo")
    assert rec.detalle["urgente"] is True
    (mejor, *_) = r.planes_venta
    assert mejor.suficiente
    # Hay que reunir lo que falta para llegar a 0 y la reserva.
    assert mejor.ingreso >= 3_000_000 + CONFIG["mercado"]["reserva_minima"]
    assert rec.detalle["plan"]["jugadores"] == list(mejor.jugadores)
    assert r.inputs["plan"][0]["ingreso"] == mejor.ingreso
    json.dumps(r.inputs)


def test_el_plan_del_saldo_usa_el_saldo_sin_las_pujas():
    # Con saldo 5M y pujas de 8M faltan 3M + 2M de reserva: un plan de 4M no vale.
    r = gestionar(en_jornada(5_000_000), [puja(8_000_000)])
    assert (
        sum(p.valor for p in MIS if p.jugador_id in r.planes_venta[0].jugadores)
        >= 5_000_000
    )


def test_ultimo_mercado_antes_de_la_jornada_lo_dice():
    r = gestionar(en_jornada(5_000_000, inicio=INICIO_HOY), [puja(8_000_000)])
    assert "Último mercado antes de la jornada: actúa hoy" in r.inputs["alertas"][0]
    assert r.inputs["mercados_antes_de_jornada"] == 1


def test_sin_mercados_restantes_tambien_avisa_de_que_hay_que_actuar_hoy():
    sit = en_jornada(5_000_000, inicio=utc(2026, 10, 18, 13))
    r = gestionar(sit, [puja(8_000_000)])
    assert (
        "Ya no queda ningún mercado antes de la jornada: actúa hoy"
        in r.inputs["alertas"][0]
    )


def test_con_margen_de_mercados_la_alerta_no_dice_actua_hoy():
    r = gestionar(en_jornada(5_000_000), [puja(8_000_000)])
    assert r.inputs["mercados_antes_de_jornada"] == 7
    (rec,) = r.recomendaciones
    # Con mercados de sobra y ventas que lo cubren, se dice sin alarma.
    assert (rec.accion, rec.detalle["urgente"]) == ("cubrir_saldo", False)
    assert rec.factores[0].descripcion.startswith("Si ganas todas tus pujas")
    assert "actúa hoy" not in rec.factores[0].descripcion
    assert r.inputs["alertas"] == []


@pytest.mark.parametrize(
    ("saldo", "futuro", "horas", "urgente"),
    [
        (5_000_000, -2_000_000, 72, False),  # las pujas ya puestas en Mister
        (5_000_000, -2_000_000, 40, False),  # quedan 4 mercados
        (5_000_000, -2_000_000, 30, True),  # quedan 3
        (-1_000_000, -1_000_000, 72, True),  # ya está en negativo
        (-1_000_000, None, 72, True),
        (None, -1_000_000, 72, True),  # no se sabe si es por las pujas
    ],
)
def test_cuando_suena_la_alarma_del_saldo(saldo, futuro, horas, urgente):
    inicio = CORTE + timedelta(hours=horas)
    r = gestionar(en_jornada(saldo, futuro=futuro, inicio=inicio))
    assert r.recomendaciones[0].detalle["urgente"] is urgente


def test_el_umbral_de_mercados_sale_de_config():
    cfg = deepcopy(CONFIG)
    cfg["saldo"]["mercados_aviso"] = cfg["saldo"]["mercados_alarma"] = 7
    r = gestionar(en_jornada(5_000_000), [puja(8_000_000)], config=cfg)
    assert "Último mercado antes de la jornada: actúa hoy" in r.inputs["alertas"][0]
    cfg["saldo"]["mercados_aviso"] = 0
    r = gestionar(
        en_jornada(5_000_000, inicio=INICIO_HOY), [puja(8_000_000)], config=cfg
    )
    assert "actúa hoy" not in r.inputs["alertas"][0]


def test_reserva_no_cubierta_da_alerta_suave_sin_plan():
    sit = en_jornada(5_000_000)
    r = gestionar(sit, [puja(4_000_000)])  # queda 1M < reserva 2M
    assert r.inputs["saldo_proyectado"] == 1_000_000
    (alerta,) = r.inputs["alertas"]
    assert not alerta.startswith("URGENTE")
    assert "por debajo de la reserva mínima (2.000.000 €)" in alerta
    (rec,) = r.recomendaciones
    assert (rec.accion, rec.detalle["urgente"]) == ("reponer_reserva", False)
    assert r.planes_venta == ()


def test_la_reserva_sale_de_config():
    cfg = deepcopy(CONFIG)
    cfg["mercado"]["reserva_minima"] = 500_000
    assert (
        gestionar(en_jornada(5_000_000), [puja(4_000_000)], config=cfg).inputs[
            "alertas"
        ]
        == []
    )


def test_saldo_suficiente_no_da_alertas():
    r = gestionar(en_jornada(10_000_000), [puja(3_000_000)])
    assert r.inputs["alertas"] == []
    assert r.recomendaciones == ()
    assert r.inputs["saldo_proyectado"] == 7_000_000
    assert r.inputs["pujas"] == 3_000_000


def test_el_saldo_justo_en_la_reserva_no_alerta():
    assert gestionar(en_jornada(5_000_000), [puja(3_000_000)]).inputs["alertas"] == []


def test_sin_saldo_conocido_avisa_sin_inventar_alertas():
    sit = en_jornada(None, futuro=None)
    r = gestionar(sit, [])
    assert r.recomendaciones == ()
    assert "No se conoce tu saldo" in r.inputs["alertas"][0]


def test_si_no_se_puede_reunir_lo_dice_en_la_alerta_urgente():
    # Con 14 jugadores justos de mínimos y 2 porteros, hay con qué ingresar poco.
    mis = [p for p in MIS if p.jugador_id not in (15, 16)]
    r = gestionar(en_jornada(-80_000_000, mis=mis), [], mis=mis)
    (rec,) = r.recomendaciones
    assert not r.planes_venta[0].suficiente
    assert any("No se llega a" in f.descripcion for f in rec.factores)


def test_sin_jornada_proxima_no_calcula_mercados_pero_sigue_avisando():
    r = gestionar(en_jornada(5_000_000, inicio=None), [puja(8_000_000)])
    assert r.inputs["mercados_antes_de_jornada"] is None
    assert r.inputs["alertas"][0].startswith("URGENTE")
    assert "actúa hoy" not in r.inputs["alertas"][0]


# --- Sin doble cuenta y blindajes ---


def test_el_plan_de_emergencia_no_incluye_a_quien_ya_sale():
    sit = en_jornada(5_000_000)
    plan = gestionar(sit, [puja(8_000_000)]).planes_venta[0].jugadores
    assert plan
    # El mismo escenario, con esos jugadores vendidos en una oferta que se acepta: su
    # dinero ya está en el saldo.
    ofertas = [rec("oferta_recibida", "aceptar", 1, j) for j in plan]
    r = gestionar(sit, [puja(8_000_000), *ofertas])
    assert not set(plan) & set(r.planes_venta[0].jugadores)
    assert not set(plan) & set(r.recomendaciones[0].detalle["plan"]["jugadores"])


def test_el_plan_de_emergencia_cuenta_con_los_que_ya_se_iban_a_vender():
    """Su dinero no está en el saldo: dejarlos fuera mandaba vender al portero titular
    teniendo a uno lesionado que el mismo informe ponía a la venta."""
    sit = en_jornada(5_000_000)
    plan = gestionar(sit, [puja(8_000_000)]).planes_venta[0].jugadores
    r = gestionar(sit, [puja(8_000_000), *map(vendido, plan)])
    assert r.planes_venta[0].jugadores == plan


def test_los_blindajes_no_disparan_el_aviso_de_reponer_la_reserva():
    # 5M − 4M de blindajes = 1M, bajo la reserva de 2M; pero blindar puede usarla.
    r = gestionar(en_jornada(5_000_000), [blindaje(4_000_000)])
    assert r.inputs["saldo_proyectado"] == 1_000_000
    assert r.inputs["alertas"] == []
    assert r.recomendaciones == ()
    assert r.inputs["blindajes"] == 4_000_000


def test_los_clausulazos_si_disparan_el_aviso_de_reponer_la_reserva():
    # Mismo gasto, pero en clausulazos (que respetan la reserva): sí avisa.
    r = gestionar(en_jornada(5_000_000), [clausulazo(4_000_000)])
    assert r.recomendaciones[0].accion == "reponer_reserva"


def test_el_aviso_de_la_reserva_cuenta_los_clausulazos_pero_no_los_blindajes():
    # 5M − 3,5M de gasto, 1M de ellos en blindajes: sin blindajes quedan 2,5M (> 2M).
    r = gestionar(en_jornada(5_000_000), [blindaje(1_000_000), clausulazo(2_500_000)])
    assert r.inputs["alertas"] == []
    # Con 4M de clausulazos quedarían 1M sin contar blindajes.
    r = gestionar(en_jornada(5_000_000), [blindaje(1_000_000), clausulazo(4_000_000)])
    assert r.recomendaciones[0].importe == 1_000_000


def test_con_los_blindajes_el_saldo_negativo_sigue_dando_la_alerta_urgente():
    r = gestionar(en_jornada(5_000_000), [blindaje(6_000_000)])
    assert r.inputs["saldo_proyectado"] == -1_000_000
    assert r.inputs["alertas"][0].startswith("URGENTE")


# --- Pujas pagadas vendiendo ---------------------------------------------------------


def gestionar_financiado(sit, recomendaciones, financiado, config=CONFIG):
    plan = replace(plan_de(sit, *recomendaciones, config=config), financiado=financiado)
    return gestionar_saldo(
        sit, {p.jugador_id: p for p in MIS}, contexto_de(MIS), PRECIO, config, plan
    )


def test_lo_financiado_se_vende_sin_alarma():
    config = deepcopy(CONFIG)
    config["mercado"]["reserva_minima"] = 0
    sit = en_jornada(1_000_000)
    r = gestionar_financiado(sit, [puja(4_000_000)], 3_000_000, config)
    (saldo,) = r.recomendaciones
    assert saldo.accion == "vender_para_pujar"
    assert saldo.detalle["urgente"] is False
    plan = saldo.detalle["plan"]
    assert plan["suficiente"] and plan["ingreso"] * 0.9 >= 3_000_000


def test_lo_financiado_sin_ventas_que_lo_cubran_es_urgente():
    config = deepcopy(CONFIG)
    config["mercado"]["reserva_minima"] = 0
    sit = en_jornada(1_000_000)
    # Ni vendiendo 4 jugadores se llega a 200M: vuelve la alarma de saldo negativo.
    r = gestionar_financiado(sit, [puja(200_000_000)], 199_000_000, config)
    (saldo,) = r.recomendaciones
    assert saldo.accion == "cubrir_saldo"
    assert saldo.detalle["urgente"] is True


def test_el_saldo_y_la_financiacion_miran_la_misma_jornada():
    from datetime import timedelta
    from types import SimpleNamespace

    from logic.saldo import inicio_que_importa

    ahora = datetime(2026, 12, 20, 12, tzinfo=UTC)
    siguiente = ahora + timedelta(days=6)
    en_juego = SimpleNamespace(
        fecha_corte=ahora,
        proxima_jornada=SimpleNamespace(inicio=ahora - timedelta(hours=5)),
        inicios_jornadas=(siguiente,),
    )
    assert inicio_que_importa(en_juego) == siguiente
    antes = SimpleNamespace(
        fecha_corte=ahora,
        proxima_jornada=SimpleNamespace(inicio=siguiente),
        inicios_jornadas=(siguiente,),
    )
    assert inicio_que_importa(antes) == siguiente
