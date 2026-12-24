from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from logic import recommender
from logic.plan import plan_inicial
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import CORTE, liga, mi_plantilla, plan_de, puja, rec, situacion

MIS = mi_plantilla()  # 18 jugadores: 7 plazas libres
RESERVA = CONFIG["mercado"]["reserva_minima"]  # 2M


def sit(saldo=10_000_000, **cambios):
    return situacion(MIS, saldo=saldo, **cambios)


def aceptar(importe, jid=1):
    return rec("oferta_recibida", "aceptar", importe, jid)


def ofrecer(importe, jid=40):
    return rec("oferta_rival", "ofrecer", importe, jid)


def blindar(importe, jid=2):
    return rec("clausula", "blindar", importe, jid)


def clausular(importe, jid=50):
    return rec("clausula", "clausular", importe, jid)


# --- Plan inicial ---------------------------------------------------------------


def test_el_plan_inicial_parte_de_la_situacion():
    plan = plan_inicial(sit(10_000_000, saldo_futuro=6_000_000), CONFIG)
    assert plan.saldo_hoy == 10_000_000
    assert plan.saldo_jornada == 6_000_000  # el saldo futuro manda sobre el actual
    assert plan.reserva == RESERVA
    assert plan.plazas == plan.plazas_libres == 7
    assert plan.clausulazos_restantes == CONFIG["liga"]["clausulazos_hechos_max_dia"]
    assert plan.salen == plan.entran == frozenset()
    assert plan.gasto_clausulas == 0


def test_sin_saldo_conocido_el_plan_parte_de_cero():
    plan = plan_inicial(sit(None, saldo_futuro=None), CONFIG)
    assert plan.saldo_hoy is None
    assert plan.saldo_jornada == 0
    assert plan.disponible_jornada(usa_reserva=True) == 0


def test_los_clausulazos_que_ya_hice_hoy_cuentan_en_el_plan_inicial():
    cfg = deepcopy(CONFIG)
    cfg["liga"]["clausulazos_hechos_max_dia"] = 0
    assert plan_inicial(sit(), cfg).clausulazos_restantes == 0


# --- Efecto de cada recomendación -----------------------------------------------


def test_las_pujas_restan_del_saldo_de_hoy_y_de_la_jornada_y_ocupan_plaza():
    plan = plan_de(sit(), puja(3_000_000, 20), puja(4_000_000, 21))
    assert plan.pujas == 7_000_000
    assert plan.saldo_hoy == plan.saldo_jornada == 3_000_000
    assert plan.plazas_libres == 5
    assert plan.entran == {20, 21}


def test_el_saldo_de_la_jornada_parte_del_saldo_futuro():
    plan = plan_de(sit(10_000_000, saldo_futuro=6_000_000), puja(1_000_000))
    assert plan.saldo_jornada == 5_000_000
    assert plan.saldo_hoy == 9_000_000


def test_el_saldo_puede_quedar_negativo():
    assert plan_de(sit(1_000_000), puja(4_000_000)).saldo_jornada == -3_000_000


def test_aceptar_una_oferta_ingresa_en_la_jornada_libera_plaza_y_el_jugador_sale():
    plan = plan_de(sit(), aceptar(5_000_000))
    assert plan.ofertas_aceptadas == 5_000_000
    assert plan.saldo_jornada == 15_000_000
    assert plan.saldo_hoy == 10_000_000  # el ingreso no paga nada de hoy
    assert plan.plazas == 8
    assert plan.salen == {1}


def test_vender_solo_hace_salir_al_jugador_sin_contar_el_ingreso():
    plan = plan_de(sit(), rec("venta", "vender", 4_000_000, 3))
    assert plan.salen == {3}
    assert plan.saldo_jornada == plan.saldo_hoy == 10_000_000
    assert plan.plazas == 7


def test_una_oferta_a_un_rival_no_toca_el_saldo_pero_resta_de_lo_disponible():
    plan = plan_de(sit(), ofrecer(6_000_000))
    assert plan.ofertas_rivales == 6_000_000
    assert plan.n_ofertas_rivales == 1
    assert plan.saldo_jornada == plan.saldo_hoy == 10_000_000  # D6 no la cuenta
    assert plan.disponible_jornada(usa_reserva=True) == 4_000_000
    assert plan.disponible_hoy(usa_reserva=False) == 2_000_000
    assert plan.plazas_libres == 6
    assert plan.entran == {40}


def test_un_blindaje_gasta_hoy_y_en_la_jornada_sin_ocupar_plaza():
    plan = plan_de(sit(), blindar(1_000_000))
    assert plan.blindajes == plan.gasto_clausulas == 1_000_000
    assert plan.saldo_hoy == plan.saldo_jornada == 9_000_000
    assert plan.plazas == 7
    assert plan.clausulazos_restantes == 3


def test_un_clausulazo_gasta_ocupa_plaza_y_gasta_uno_de_los_del_dia():
    plan = plan_de(sit(), clausular(4_000_000))
    assert plan.clausulazos == plan.gasto_clausulas == 4_000_000
    assert plan.saldo_hoy == plan.saldo_jornada == 6_000_000
    assert plan.plazas == 6
    assert plan.clausulazos_restantes == 2
    assert plan.entran == {50}


@pytest.mark.parametrize(
    "ignorada",
    [
        rec("mercado", "no_pujar"),
        rec("oferta_recibida", "rechazar", 1_000_000, 1),
        rec("venta", "poner_en_mercado", 1_000_000, 3),
        rec("alineacion", "Alinear 4-4-2", None, 1),
        rec("saldo", "cubrir_saldo", -1_000_000, None),
    ],
)
def test_las_recomendaciones_sin_efecto_no_cambian_el_plan(ignorada):
    base = plan_inicial(sit(), CONFIG)
    assert base.con([ignorada]) == base


def test_con_no_modifica_el_plan_original_y_se_puede_encadenar():
    base = plan_inicial(sit(), CONFIG)
    plan = base.con([puja(1_000_000, 20)]).con([aceptar(2_000_000)])
    assert base.pujas == 0
    assert plan.saldo_jornada == 10_000_000 - 1_000_000 + 2_000_000
    assert plan == base.con([puja(1_000_000, 20), aceptar(2_000_000)])


# --- Lo disponible --------------------------------------------------------------


def test_lo_disponible_respeta_la_reserva_salvo_que_se_pueda_usar():
    plan = plan_de(sit(5_000_000))
    assert plan.disponible_jornada(usa_reserva=False) == 5_000_000 - RESERVA
    assert plan.disponible_jornada(usa_reserva=True) == 5_000_000
    assert plan_de(sit(1_000_000)).disponible_jornada(usa_reserva=False) == 0


def test_lo_disponible_hoy_no_cuenta_los_ingresos_futuros():
    plan = plan_de(sit(1_000_000), aceptar(8_000_000))
    assert plan.disponible_hoy(usa_reserva=True) == 1_000_000
    assert plan.disponible_jornada(usa_reserva=True) == 9_000_000


def test_sin_saldo_de_hoy_conocido_solo_limita_el_de_la_jornada():
    plan = plan_de(sit(None, saldo_futuro=7_000_000), puja(2_000_000, 20))
    assert plan.saldo_hoy is None
    assert plan.disponible_hoy(usa_reserva=True) == 5_000_000


def test_el_presupuesto_de_una_clausula_es_lo_menor_de_hoy_y_la_jornada():
    # Hoy hay 10M; al empezar la jornada habrá 10 − 4 (puja) + 20 (oferta) = 26M.
    plan = plan_de(sit(), puja(4_000_000, 20), aceptar(20_000_000))
    assert plan.presupuesto("clausula", "blindar") == 6_000_000
    # Los ingresos futuros no pagan una cláusula de hoy, pero la puja sí la frena.
    plan = plan_de(sit(), puja(8_000_000, 20), aceptar(20_000_000))
    assert plan.presupuesto("clausula", "blindar") == 2_000_000


def test_solo_el_blindaje_puede_gastar_la_reserva():
    plan = plan_de(sit(5_000_000), ofrecer(500_000))
    assert plan.presupuesto("clausula", "blindar") == 4_500_000
    assert plan.presupuesto("clausula", "clausular") == 2_500_000


def test_los_blindajes_ya_hechos_reducen_el_presupuesto_del_ataque():
    plan = plan_de(sit(5_000_000), blindar(1_000_000))
    assert plan.presupuesto("clausula", "clausular") == 2_000_000
    assert plan.plazas_libres == 7  # blindar no ocupa plaza


def test_las_plazas_no_bajan_de_cero_en_la_consulta():
    cfg = deepcopy(CONFIG)
    cfg["liga"]["plantilla_max"] = len(MIS)
    plan = plan_inicial(sit(), cfg).con([puja(1_000_000, 20)])
    assert plan.plazas == -1
    assert plan.plazas_libres == 0


def test_un_clausulazo_posterior_al_corte_no_cuenta_en_el_plan_inicial():
    # Un clausulazo mío de hoy sí cuenta, pero uno posterior al corte no.
    posterior = {
        "evento_id": 1,
        "jugador_id": 500,
        "fecha": CORTE.replace(hour=23),
        "tipo": "clausulazo",
        "comprador_id": 99,
        "vendedor_id": 900005,
        "precio": 9_000_000,
    }
    plan = plan_inicial(sit(liga=liga(eventos=[posterior])), CONFIG)
    assert plan.clausulazos_restantes == CONFIG["liga"]["clausulazos_hechos_max_dia"]


# --- Reparto del dinero entre pujas y un clausulazo -----------------------------------


def _reparto(monkeypatch, gana_puja, gana_clausula, vende_para_pujar=False):
    """Con 10M: una puja de 6M y una cláusula de 8M. ¿Se queda la puja?"""

    def compras(sit, mercado, mios, feats, precio, config, plan, *_):
        financia = vende_para_pujar and config["mercado"]["financiar"]["activo"]
        pujas = ()
        if plan.saldo_jornada >= 6_000_000 or financia:
            pujas = (replace(puja(6_000_000), score=gana_puja),)
        return SimpleNamespace(pujas=pujas, recomendaciones=pujas)

    def ataque(*args):
        if args[-2].saldo_jornada < 8_000_000:
            return []
        return [
            SimpleNamespace(jugador_id=2, clausula=8_000_000, beneficio=gana_clausula)
        ]

    monkeypatch.setattr(recommender, "recomendar_compras", compras)
    monkeypatch.setattr(recommender, "mejor_ataque", ataque)
    campos = "situacion mercado features precio modelo riesgos rivales perfiles defensa"
    e = SimpleNamespace(**dict.fromkeys(campos.split()), config=CONFIG)
    e.defensa = SimpleNamespace(contexto=None)
    plan = plan_inicial(sit(10_000_000), CONFIG)
    return bool(recommender._repartir_dinero(e, plan, []).pujas)


def test_se_guarda_dinero_para_un_clausulazo_mejor_que_la_puja(monkeypatch):
    assert _reparto(monkeypatch, 1_000_000, 3_000_000) is False
    assert _reparto(monkeypatch, 3_000_000, 1_000_000) is True


def test_lo_guardado_para_el_clausulazo_no_se_gasta_financiando(monkeypatch):
    """Vendiendo se podía pagar la puja con el dinero ya apartado: ni se guardaba nada
    ni se hacía el clausulazo que justificaba guardarlo."""
    assert _reparto(monkeypatch, 1_000_000, 3_000_000, vende_para_pujar=True) is False
