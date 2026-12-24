from datetime import UTC, datetime, timedelta

import pytest

from core.backtest_rivales import calibrar, ofertas_resueltas
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import modelo

CIERRE = datetime(2026, 11, 3, 16, tzinfo=UTC)
MI_ID = 99


def oferta(jid, valor=500_000, cierre=CIERRE, vendedor=None):
    return {
        "jugador_id": jid,
        "fecha_cierre": cierre,
        "precio_salida": valor,
        "valor": valor,
        "vendedor_id": vendedor,
        "posicion": "DEL",
    }


def compra(jid, cuando, comprador=5):
    return {"jugador_id": jid, "fecha": cuando, "comprador_id": comprador, "precio": 1}


def test_una_compra_cuenta_si_llega_antes_del_cierre():
    # Las ofertas duran hasta dos mercados: la compra puede ser el mercado anterior.
    resueltas = ofertas_resueltas(
        [oferta(1), oferta(2), oferta(3), oferta(4)],
        [
            compra(1, CIERRE - timedelta(hours=12)),  # el mercado anterior
            compra(2, CIERRE + timedelta(minutes=5)),
            compra(3, CIERRE - timedelta(days=3)),  # otra oferta, de antes
            compra(4, CIERRE, comprador=MI_ID),  # la compré yo: no cuenta
        ],
        MI_ID,
    )
    assert [(o["jugador_id"], o["comprada"]) for o in resueltas] == [
        (1, True),
        (2, True),
        (3, False),
    ]


def test_calibrar_encuentra_el_q_que_reproduce_lo_observado():
    # 30 baratas, 3 compradas: el 10 %.
    ofertas = [{**oferta(j), "comprada": j < 3} for j in range(30)]
    franja, *vacias = calibrar(ofertas, modelo(), CONFIG)
    # Una por franja, también las vacías: el q_base propuesto se alinea con ellas.
    assert len(vacias) == len(CONFIG["rivales"]["franjas_valor"])
    assert all(v.ofertas == 0 and v.q_base_nuevo == franja.q_base_nuevo for v in vacias)
    assert franja.ofertas == 30
    assert franja.compradas == pytest.approx(0.1)
    assert franja.predichas > franja.compradas  # el q_base de prueba es mayor
    # Con 3 rivales iguales: 1 − (1 − q × factor)³ = 0,1.
    nuevo = {**CONFIG, "rivales": {**CONFIG["rivales"], "q_base": franja.q_base_nuevo}}
    otra, *_ = calibrar(ofertas, modelo(), nuevo)
    assert otra.predichas == pytest.approx(0.1, abs=1e-3)


def test_sin_ofertas_no_hay_calibracion():
    assert calibrar([], modelo(), CONFIG) == []


def test_la_calibracion_solo_usa_ofertas_de_mister_y_hasta_el_feed_leido():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from core.backtest_rivales import resueltas_desde_bd

    ahora = datetime(2026, 12, 24, 12, tzinfo=UTC)
    feed = ahora - timedelta(days=3)
    pedidas = []

    def ofertas_cerradas(hasta):
        pedidas.append(hasta)
        cierre = feed - timedelta(days=1)
        return [
            {
                "jugador_id": 1,
                "fecha_cierre": cierre,
                "precio_salida": 1,
                "valor": 1,
                "vendedor_id": None,
                "posicion": "DEL",
            },
            {
                "jugador_id": 2,
                "fecha_cierre": cierre,
                "precio_salida": 1,
                "valor": 1,
                "vendedor_id": 77,
                "posicion": "DEL",
            },
        ]

    bd = SimpleNamespace(
        ultima_recogida_buena=lambda: feed,
        ofertas_cerradas=ofertas_cerradas,
        compras_desde=lambda desde: [],
        mi_id=lambda: 5,
    )
    resueltas = resueltas_desde_bd(bd, ahora)
    assert [r["jugador_id"] for r in resueltas] == [1]  # la del manager, fuera
    assert pedidas[0] < feed  # cortado en el feed leído, no en `ahora`
