"""Bloque de mensajes: radar, veredicto, casi, recordatorio y ventas repetidas."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from core import scheduler
from logic import mensajes
from logic.formato import millones
from logic.radar import radar
from logic.tipos import Factor, Recomendacion
from tests.builders import (
    CONFIG_CLAUSULAS,
    CONFIG_MOTOR,
    CORTE,
    con_clausulas,
    con_mercado,
    liga,
    liga_con_fichable,
    mi_plantilla,
    motor,
    oferta_fichable,
    perfil,
    situacion,
)
from tests.builders import CONFIG_MODELOS as CONFIG


def _rival(mejora=0.0, base=100, posicion="DEL"):
    """Una plantilla como la mía con esa línea mejor, con otros ids."""
    return [
        replace(
            p,
            jugador_id=p.jugador_id + base,
            eps=tuple(e + (mejora if p.posicion == posicion else 0) for e in p.eps),
        )
        for p in mi_plantilla()
    ]


def _radar(plantillas, puntos):
    mios = mi_plantilla()
    datos = liga(
        rivales={
            m: [{"jugador_id": p.jugador_id} for p in ps]
            for m, ps in plantillas.items()
        },
        activos=tuple(plantillas),
    )
    sit = situacion(mios, liga=replace(datos, puntos=puntos))
    rivales = {p.jugador_id: p for ps in plantillas.values() for p in ps}
    return radar(sit, mios, rivales, CONFIG)


def test_el_radar_ordena_y_dice_mi_linea_mas_floja():
    r = _radar({5: _rival(3.0), 6: _rival(1.0, 200)}, {99: 50, 5: 80, 6: 20})
    assert [m["manager_id"] for m in r["managers"]] == [5, 99, 6]
    assert r["managers"][0]["ep"] > r["managers"][1]["ep"]
    assert (r["linea_floja"], r["diferencia_linea"] < 0) == ("DEL", True)


def test_un_rival_sin_once_o_sin_jugadores_no_rompe_el_radar():
    corta = _rival()[:6]
    r = _radar({5: corta, 6: []}, {99: 50, 5: 80, 6: 20})
    por_id = {m["manager_id"]: m for m in r["managers"]}
    # Al 5 le falta gente, pero lo que tiene puntúa.
    assert por_id[5]["huecos"] and 0 < por_id[5]["ep"] < por_id[99]["ep"]
    assert por_id[6]["ep"] is None and por_id[6]["jugadores"] == 0
    assert r["linea_floja"] is None  # nadie con quien compararse


def test_sin_rivales_no_hay_radar():
    assert radar(situacion(mi_plantilla()), mi_plantilla(), {}, CONFIG) is None


def test_el_mensaje_del_radar():
    r = motor(liga_con_fichable(), con_clausulas(), CONFIG_CLAUSULAS)
    texto = mensajes.radar(r)
    assert "1. Rival 300 · " in texto and " esperados con huecos" in texto
    assert "<b>Yo</b> 100 · " in texto
    assert "🏆 El líder te saca 200 pts: con estos onces le recortarías " in texto
    assert "(hoy no puede llenar el suyo)" in texto
    assert "Rival" not in json.dumps(r.inputs, default=str)  # los nombres no se guardan
    assert mensajes.radar(motor()) == "📡 Aún no hay datos de los rivales"


# --- Veredicto, casi y recordatorio ------------------------------------------------


def test_el_veredicto_de_cada_jugador():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    assert mensajes.veredicto(r, 16).startswith("✅ Puja ")
    assert "cierra mañana a las 00:00" in mensajes.veredicto(r, 16)
    assert mensajes.veredicto(r, 13) == "👍 Quédatelo"
    assert mensajes.veredicto(r, 999) is None  # ni mío ni en el mercado


def test_el_veredicto_de_quien_no_compensa_dice_hasta_cuanto():
    cara = {**oferta_fichable(), "precio_salida": 60_000_000}
    r = motor(liga_con_fichable(), con_mercado(cara, saldo=90_000_000))
    texto = mensajes.veredicto(r, 16)
    assert texto.startswith("❌ No pujes: ")
    assert "y sale por 60M · cierra " in texto


def _con_valorada(r, maximo, salida=10_600_000):
    c = {
        "jugador_id": 50,
        "nombre": "Casi Casi",
        "posicion": "MED",
        "precio_salida": salida,
        "puja_maxima": maximo,
        "motivo": "No cabe <hoy>",
        "cierra": None,
    }
    mercado = {**(r.inputs.get("mercado") or {}), "valoradas": [c]}
    return replace(r, inputs={**r.inputs, "mercado": mercado})


CONFIG_CASI = {**CONFIG_MOTOR, "mercado": {**CONFIG_MOTOR["mercado"], "casi": 0.9}}


@pytest.mark.parametrize(
    ("maximo", "sale"),
    [(10_100_000, True), (9_000_000, False), (12_000_000, True), (0, False)],
)
def test_la_lista_de_las_que_casi_compensan(maximo, sale):
    texto = mensajes.mercado(_con_valorada(motor(), maximo), CONFIG_CASI)
    assert ("🤏 Casi compensan" in texto) is sale
    assert "<hoy>" not in texto  # escapado


def test_sin_dinero_la_ficha_no_dice_que_el_jugador_no_vale():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable(), saldo=0))
    texto = mensajes.veredicto(r, 16)
    assert "no te aporta nada" not in texto
    assert texto.startswith("🤏 hasta ") and "No te llega el saldo" in texto


def test_el_veredicto_mira_tambien_las_ventas_por_el_saldo():
    r = motor()
    plan = {"plan": {"jugadores": [13]}}
    cubrir = Recomendacion(
        "saldo", "cubrir_saldo", None, 1, 1.0, 1.0, (), {**plan, "urgente": True}
    )
    pagar = replace(cubrir, accion="vender_para_pujar", detalle=plan)
    urgente = replace(r, recomendaciones=(cubrir,))
    assert mensajes.veredicto(urgente, 13).startswith("🚨 Véndelo")
    assert "pagar las pujas" in mensajes.veredicto(
        replace(r, recomendaciones=(pagar,)), 13
    )
    assert mensajes.veredicto(urgente, 12) == "👍 Quédatelo"


def test_una_oferta_sin_precio_no_rompe_la_lista():
    r = _con_valorada(motor(), 1_000_000, salida=0)
    assert "🤏" not in mensajes.mercado(r, CONFIG_CASI)


def test_el_recordatorio_solo_lo_que_cierra_en_ese_mercado():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    cierre = oferta_fichable()["fecha_cierre"]
    texto = mensajes.recordatorio(r, cierre, CONFIG_MOTOR)
    assert texto.startswith("⏰ <b>Cierra ") and "Fichable" in texto
    antes = cierre - timedelta(hours=5)
    assert mensajes.recordatorio(r, antes, CONFIG_MOTOR) is None
    assert mensajes.recordatorio(motor(), cierre, CONFIG_MOTOR) is None


HORARIOS = {
    "mercados": ["05:00", "17:00"],
    "informe_diario": "08:00",
    "vigilar": ["13:00"],
    "copia_diaria": "03:00",
    "informe_semanal_dia": 0,
    "informe_semanal_hora": "09:00",
}


def test_el_recordatorio_esta_apagado_salvo_que_se_ponga_hora():
    ahora = datetime(2026, 11, 11, 15, 30, tzinfo=UTC)  # 16:30 en Madrid
    apagado = {"horarios": {**HORARIOS, "recordatorio": None}}
    encendido = {"horarios": {**HORARIOS, "recordatorio": "16:00"}}
    tipos = [t.tipo for t in scheduler.pendientes(ahora, [], set(), apagado)]
    assert "recordatorio" not in tipos
    (t,) = (
        t
        for t in scheduler.pendientes(ahora, [], set(), encendido)
        if t.tipo == "recordatorio"
    )
    assert t.caduca == datetime(2026, 11, 11, 16, tzinfo=UTC)  # el mercado de las 17:00
    tarde = ahora + timedelta(hours=1)
    pendientes = scheduler.pendientes(tarde, [], set(), encendido)
    assert "recordatorio" not in [t.tipo for t in pendientes]


# --- Ventas repetidas y calladas ----------------------------------------------------


MERCADO = "poner_en_mercado"


def _venta(jid, nombre, accion="poner_en_mercado", ya=False):
    detalle = {"nombre": nombre, "ya_en_mercado": ya}
    factores = (Factor("No entra en tu once", 1.0),)
    return Recomendacion("venta", accion, jid, 500_000, 1.0, 1.0, factores, detalle)


def _con_ventas():
    r = motor()
    ventas = (_venta(50, "Uno"), _venta(51, "Dos"), _venta(52, "Tres", ya=True))
    otras = tuple(x for x in r.recomendaciones if x.tipo != "venta")
    return replace(r, recomendaciones=(*otras, *ventas))


def test_las_ventas_repetidas_van_plegadas_y_las_calladas_no_salen():
    r = _con_ventas()
    normal = mensajes.informe(r, CONFIG_MOTOR)
    assert "Uno ➜ a la venta" in normal and "🔁" not in normal
    assert "Tres" not in normal
    texto = mensajes.informe(
        r,
        CONFIG_MOTOR,
        repetidas={(50, MERCADO), (51, MERCADO)},
        calladas={(51, MERCADO)},
    )
    assert "🔁 Siguen por vender (1)" in texto
    assert texto.index("ONCE") < texto.index("Uno ➜ a la venta")
    assert "Dos" not in texto


def test_pasar_a_vendelo_ya_se_dice_aunque_lo_otro_se_callara():
    r = motor()
    r = replace(r, recomendaciones=(*r.recomendaciones, _venta(50, "Uno", "vender")))
    antes = {(50, MERCADO)}
    texto = mensajes.informe(r, CONFIG_MOTOR, repetidas=antes, calladas=antes)
    assert "Uno ➜ véndelo ya" in texto and "🔁" not in texto
    callado = {(50, "vender")}
    assert "Uno" not in mensajes.informe(r, CONFIG_MOTOR, calladas=callado)


def test_en_el_menu_salen_todas_con_las_calladas_marcadas():
    r = _con_ventas()
    assert mensajes.ventas_pendientes(r) == [(50, "Uno", MERCADO), (51, "Dos", MERCADO)]
    texto = mensajes.ventas(r, {(51, MERCADO)})
    assert "Dos ➜ a la venta" in texto and "🔕 Sin repetir: Dos" in texto


def test_ventas_repetidas_y_calladas_en_la_base_de_datos(bd):
    hoy = CORTE
    for dias in (0, 1, 2, 3, 9):
        bd.guardar_recomendaciones([_venta(50, "Uno")], hoy - timedelta(days=dias), {})
    bd.guardar_recomendaciones([_venta(51, "Dos")], hoy - timedelta(days=1), {})
    assert bd.ventas_repetidas(hoy, 3) == set()  # el día 1 lo pisó el de "Dos"
    assert bd.ventas_repetidas(hoy, 2) == {(50, MERCADO)}
    assert bd.ventas_repetidas(hoy - timedelta(days=30), 1) == set()
    bd.callar_venta(50, MERCADO, hoy + timedelta(days=14))
    assert bd.ventas_calladas(hoy) == {(50, MERCADO)}
    assert bd.ventas_calladas(hoy + timedelta(days=15)) == set()
    bd.callar_venta(50, MERCADO, None)
    assert bd.ventas_calladas(hoy) == set()


def test_un_importe_pequeno_no_es_cero_millones():
    assert millones(40_000) == "40k"
    assert millones(1_370_000) == "1,4M"
    assert millones(0) == "0,0M"


def test_perfil_de_juguete_sin_partidos_no_rompe():
    sin = [replace(p, eps=()) for p in mi_plantilla()]
    sit = situacion(sin, liga=liga(rivales={5: []}, activos=(5,)))
    assert radar(sit, [perfil(1, "POR", 4.0)], {}, CONFIG)["linea_floja"] is None
