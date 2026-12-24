import dataclasses
import json
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta

from core.notifier import trocear
from logic import mensajes
from logic.tipos import Factor, Recomendacion
from tests.builders import (
    CONFIG_CLAUSULAS,
    CONFIG_MOTOR,
    CORTE,
    con_clausulas,
    con_mercado,
    liga_con_fichable,
    mini_liga,
    motor,
    oferta_fichable,
    rec,
    situacion_motor,
)

CONFIG = {**CONFIG_MOTOR, "notificaciones": {"max_pujas": 5}}
TITULO = "━━━━━━ {} <b>{}</b> ━━━━━━"


def _claves(avisos):
    return {a.clave: a for a in avisos}


def _lesion(jid, vuelta=None):
    return {
        "jugador_id": jid,
        "fuente": "f",
        "fecha": date(2026, 10, 18),
        "estado": "lesion",
        "probabilidad": None,
        "vuelta": vuelta,
    }


def test_informe_con_secciones_y_la_cifra_delante():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    texto = mensajes.informe(r, CONFIG)
    assert texto.startswith("⚽ <b>MISTER · DOM 18/10 · JORNADA 8</b>\n💶 Tienes 30M")
    assert " · tras los fichajes, " in texto
    assert TITULO.format("🛒", "FICHAJES") in texto
    assert "</b> ➜ Fichable <i>DEL</i>" in texto
    assert texto.index("FICHAJES") < texto.index("🧩 <b>ONCE ")
    assert "<blockquote expandable><b>🔎 Por qué</b>\n<b>Fichable</b>: sale por " in (
        texto
    )
    assert all(len(t) <= 4096 for t in trocear(texto))


def test_cada_puja_dice_hasta_cuando_y_hasta_cuanto():
    cierres = (CORTE + timedelta(hours=3), CORTE + timedelta(hours=15))
    ofertas = [
        {**oferta_fichable(), "fecha_cierre": cierre, "precio_salida": 1_000_000}
        for cierre in cierres
    ]
    for oferta, texto_cierre in zip(
        ofertas, ("hoy a las 17:00", "mañana a las 05:00"), strict=True
    ):
        r = motor(liga_con_fichable(), con_mercado(oferta))
        texto = mensajes.informe(r, CONFIG)
        assert f"⏰ <i>Hasta {texto_cierre}</i>" in texto
        assert "(máx. " in texto
        json.dumps(r.inputs)
        (puja,) = (x for x in r.recomendaciones if x.tipo == "puja")
        assert puja.detalle["cierra"] == oferta["fecha_cierre"].isoformat()


def test_las_pujas_que_cierran_antes_van_primero():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    (puja,) = (x for x in r.recomendaciones if x.tipo == "puja")

    def otra(nombre, horas):
        cierra = (CORTE + timedelta(hours=horas)).isoformat()
        detalle = {**puja.detalle, "nombre": nombre, "cierra": cierra}
        return dataclasses.replace(puja, detalle=detalle)

    varias = (otra("Tarde", 15), otra("Pronto", 3), otra("Pronto2", 3))
    r = dataclasses.replace(r, recomendaciones=varias)
    texto = mensajes.informe(r, CONFIG)
    assert texto.count("⏰") == 2
    orden = [texto.index(f"➜ {n} ") for n in ("Pronto", "Pronto2", "Tarde")]
    assert orden == sorted(orden)


def test_la_primera_linea_de_un_aviso_dice_que_es_nuevo():
    r = motor()
    nuevos = {"saldo": [8, 2], "blindar": [14], "bajas": [[13, "lesion"]]}
    texto = mensajes.informe(r, CONFIG, "🔔 AVISO", mensajes.novedades(r, nuevos))
    segunda = texto.split("\n")[1]
    assert segunda == (
        "🆕 empezarías en <b>negativo</b> · cláusula de <b>14</b> en riesgo"
        " · <b>13</b> lesionado"
    )
    assert "🆕" not in mensajes.informe(r, CONFIG)


def test_los_cambios_antes_de_la_jornada_se_dicen():
    r = motor()
    antes = {"once": [1, 2, 3], "capitan": 2, "avisos": {"blindar": [14, 13]}}
    ahora = {"once": [1, 2, 4], "capitan": 2, "avisos": {"blindar": [13]}}
    assert mensajes.cambios_prejornada(r, antes, ahora) == [
        "entra <b>4</b>",
        "sale <b>3</b>",
    ]
    resuelto = {**antes, "avisos": {}}
    assert mensajes.cambios_prejornada(r, antes, resuelto) == []


def test_informe_limita_las_pujas():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    texto = mensajes.informe(r, {**CONFIG, "notificaciones": {"max_pujas": 0}})
    assert "➜ Fichable" not in texto
    assert "… y 1 más, menos claras" in texto


def test_informe_sin_pujas_dice_hoy_no_pujes_con_el_motivo():
    texto = mensajes.informe(motor(), CONFIG)
    assert "Hoy no pujes: <i>" in texto


def test_informe_sin_datos_solo_da_el_motivo():
    r = motor(sit=situacion_motor(datos_leidos_en=None))
    texto = mensajes.informe(r, CONFIG)
    assert "━━" not in texto
    assert "• " in texto
    assert mensajes.avisos(r) == []


def test_once_con_capitan_a_la_vista_y_completo_plegado():
    texto = mensajes.informe(motor(), CONFIG)
    assert "Capitán <b>" in texto and "(x3) · " in texto and " pts esperados" in texto
    assert "<blockquote expandable><b>🧩 Once completo</b>\n<code>POR</code> " in texto
    assert " (C)" in texto


def test_saldo_negativo_va_en_urgente():
    sit = situacion_motor(saldo=-1_000_000, saldo_futuro=-1_000_000)
    r = motor(sit=sit)
    texto = mensajes.informe(r, CONFIG)
    assert TITULO.format("🚨", "URGENTE") in texto
    assert "➜ no empieces en negativo" in texto
    assert "<b>Saldo</b>: empezarías con -1M" in texto
    assert "URGENTE:" not in texto  # el aviso del motor no se repite
    aviso = _claves(mensajes.avisos(r))["saldo"]
    assert aviso.urgente
    assert aviso.firma[0] == 8


def test_blindar_y_clausular():
    r = motor(liga_con_fichable(), con_clausulas(), CONFIG_CLAUSULAS)
    texto = mensajes.informe(
        r, {**CONFIG_CLAUSULAS, "notificaciones": {"max_pujas": 5}}
    )
    assert "Blinda a <b>14</b> ➜ " in texto
    assert "de que te lo roben en 7 días; subiéndola, " in texto
    assert TITULO.format("💰", "CLAUSULAZOS") in texto
    assert "<b>4,5M</b> ➜ Fichable <i>(de Rival)</i>" in texto
    avisos = _claves(mensajes.avisos(r))
    assert avisos["blindar"].urgente and avisos["blindar"].firma == [14]
    assert not avisos["clausulazos"].urgente and avisos["clausulazos"].firma == [16]


def test_sin_problemas_los_avisos_se_dan_por_resueltos():
    avisos = _claves(mensajes.avisos(motor()))
    assert set(avisos) == {"saldo", "blindar", "bajas", "clausulazos"}
    assert all(a.firma is None for a in avisos.values())


def test_bajas_de_mi_plantilla_plegadas_en_avisos():
    r = motor(mini_liga(estados=[_lesion(1, "2 semanas"), _lesion(13)]))
    texto = mensajes.informe(r, CONFIG)
    assert "<blockquote expandable><b>⚠️ Avisos (" in texto
    assert "lesionado · 2 semanas" in texto
    aviso = _claves(mensajes.avisos(r))["bajas"]
    assert aviso.urgente
    assert aviso.firma == [[1, "lesion"], [13, "lesion"]]


def test_los_nombres_van_por_el_apellido_y_escapados():
    r = motor()
    r.inputs["jugadores"][r.once.capitan_id]["nombre"] = "Nombre A<b>&"
    assert "Capitán <b>A&lt;b&gt;&amp;</b>" in mensajes.informe(r, CONFIG)


def test_acortar_los_importes_de_un_texto():
    assert mensajes.acortar("Vale 1.370.000 € y sale por 460.000 €") == (
        "Vale 1,37M y sale por 460k"
    )
    assert mensajes.acortar("saldo -1.000.000 €") == "saldo -1M"


def test_aviso_de_error_lleva_la_orden_y_el_error():
    aviso = mensajes.error_bot("recoger", "TokenCaducado: <401>")
    assert aviso.clave == "error:recoger"
    assert "<code>recoger</code>" in aviso.texto
    assert "TokenCaducado: &lt;401&gt;" in aviso.texto
    assert aviso.urgente and aviso.firma == "TokenCaducado: <401>"


def test_saldo_negativo_sin_ventas_que_lo_cubran_lo_dice():
    sit = situacion_motor(saldo=-1_000_000, saldo_futuro=-1_000_000)
    r = motor(sit=sit)
    (rec,) = (x for x in r.recomendaciones if x.tipo == "saldo")
    rec.detalle["plan"]["jugadores"] = []
    texto = mensajes.informe(r, CONFIG)
    assert "Saldo negativo ➜ <b>no hay ventas que lo cubran</b>" in texto
    assert "Vende  ➜" not in texto


def test_ofertas_a_rivales_y_reserva_salen_en_el_informe():
    r = motor()
    ofrecer = Recomendacion(
        "oferta_rival",
        "ofrecer",
        77,
        8_800_000,
        1.0,
        1.0,
        (Factor("Para ti vale 12,3M", 1.0),),
        {"nombre": "Nombre Rivalez", "posicion": "MED"},
    )
    reserva = Recomendacion(
        "saldo",
        "reponer_reserva",
        None,
        1_200_000,
        1.0,
        1.0,
        (Factor("Tu saldo al empezar la jornada sería 1.200.000 €", 1.0),),
        {"urgente": False, "saldo_proyectado": 1_200_000},
    )
    r = replace(r, recomendaciones=(*r.recomendaciones, ofrecer, reserva))
    texto = mensajes.informe(r, CONFIG)
    assert "<b>8,8M</b> ➜ ofrece por Rivalez <i>MED</i>" in texto
    assert "Reserva ➜ quedarías en 1,2M" in texto
    assert "<b>Reserva</b>: Tu saldo al empezar la jornada sería 1,2M" in texto


def test_la_venta_para_pagar_las_pujas_va_en_ventas_y_no_suena():
    config = deepcopy(CONFIG)
    config["mercado"]["reserva_minima"] = 0
    config["mercado"]["financiar"]["activo"] = True
    sit = con_mercado(oferta_fichable(), saldo=1_000_000)
    r = motor(liga_con_fichable(), sit, config)
    texto = mensajes.informe(r, config)
    assert "para pagar las pujas" in texto
    assert "URGENTE" not in texto
    (saldo,) = [a for a in mensajes.avisos(r) if a.clave == "saldo"]
    assert saldo.firma is None


def test_la_puja_por_uno_que_baja_lleva_aviso():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    pujas = [
        replace(x, detalle={**x.detalle, "cambio_7d": -0.2}) if x.tipo == "puja" else x
        for x in r.recomendaciones
    ]
    texto = mensajes.informe(replace(r, recomendaciones=tuple(pujas)), CONFIG)
    assert "➜ Fichable <i>DEL</i>" in texto and " 🔻" in texto
    assert "Ojo: se espera que baje un 20 %" in texto


def test_el_semanal_dice_como_voy_y_como_han_ido_las_recomendaciones():
    from datetime import UTC
    from datetime import datetime as dt

    hoy = {
        "posicion": 3,
        "puntos": 574,
        "lider": 586,
        "valor_equipo": 40_000_000,
        "saldo": 2_000_000,
    }
    antes = {**hoy, "puntos": 540, "valor_equipo": 38_500_000}
    evaluacion = {
        "puja": {
            "total": 12,
            "jugadores": 4,
            "con_valor_7d": 5,
            "delta_7d_medio": -51_000,
            "seguidas": 1,
            "sabidas_si_seguidas": 9,
            "ganarian": 8,
            "pujas_resueltas": 9,
        },
    }
    texto = mensajes.semanal(hoy, antes, evaluacion, dt(2026, 11, 9, 8, tzinfo=UTC), 14)
    assert texto.startswith("📈 <b>SEMANA · LUN 09/11</b>")
    assert "🏆 3.º · 574 pts (+34 esta semana) · líder a 12" in texto
    assert "💼 Patrimonio 42M (+1,5M)" in texto
    assert "<b>Pujas</b> 4 jugadores (12 avisos) · seguiste 1/9 · ganabas 8/9" in texto
    assert "valor a 7 días -51k" in texto
    # Sin datos de hace una semana ni recomendaciones, no se rompe.
    vacio = mensajes.semanal(hoy, None, {}, dt(2026, 11, 9, 8, tzinfo=UTC), 14)
    assert "Aún no hay recomendaciones con resultado" in vacio


def test_el_semanal_compara_el_once_del_bot_con_el_mejor_posible():
    from datetime import UTC
    from datetime import datetime as dt

    onces = {
        "jornadas": 2,
        "bot_medio": 52.0,
        "real_medio": 47.5,
        "mejor_medio": 63.0,
        "perdidos_bot": 11.0,
        "perdidos_real": 15.5,
        "capitan_acertado": 1,
        "capitanes": 2,
    }
    texto = mensajes.semanal(
        None, None, {}, dt(2026, 11, 9, 8, tzinfo=UTC), 14, onces=onces
    )
    assert "bot 52,0 · tú 47,5 · mejor posible 63,0 pts" in texto
    assert "Capitán del bot: el mejor 1/2" in texto
    sin = mensajes.semanal(None, None, {}, dt(2026, 11, 9, 8, tzinfo=UTC), 14)
    assert "ONCE" not in sin


def test_las_secciones_del_menu_y_la_ficha():
    from datetime import UTC, timedelta
    from datetime import datetime as dt

    r = motor()
    for texto in (
        mensajes.mercado(r, CONFIG),
        mensajes.ventas(r),
        mensajes.clausulas(r, CONFIG),
        mensajes.once(r),
    ):
        assert texto and all(len(t) <= 4096 for t in trocear(texto))
    assert "ONCE" in mensajes.once(r)
    ahora = dt(2026, 11, 7, 12, tzinfo=UTC)
    ficha = {
        "nombre": "Pedri <b>",
        "posicion": "MED",
        "equipo": "Barcelona",
        "valores": [(date(2026, 10, 31), 10_000_000)]
        + [(date(2026, 11, d), 10_000_000) for d in range(1, 6)]
        + [(date(2026, 11, 6), 10_000_000), (date(2026, 11, 7), 11_000_000)],
        "puntos": [(10, 8), (11, 12)],
        "dueno": {
            "nombre": "Rival & Cía",
            "es_yo": False,
            "clausula": 16_500_000,
            "protegido_hasta": ahora + timedelta(hours=5),
        },
        "mercado": None,
    }
    texto = mensajes.ficha_jugador(ficha, {"ep": 6.2, "p_juega": 0.9}, ahora)
    assert "Pedri &lt;b&gt;" in texto and "Rival &amp; Cía" in texto
    assert "+10,0% ayer" in texto and "J10 8 · J11 12" in texto
    assert "protegida hasta" in texto and "6,2 pts esperados" in texto
    estado = mensajes.estado_bot(
        {"tipo": "informe", "fin": ahora, "estado": "ok", "error": None},
        False,
        None,
        ahora + timedelta(minutes=15),
    )
    assert "otra" in estado and "Próxima tarea" in estado


def test_la_venta_urgente_sale_en_ventas_y_no_en_clausulas():
    sit = situacion_motor(saldo=-1_000_000, saldo_futuro=-1_000_000)
    r = motor(sit=sit)
    assert "no empieces en negativo" in mensajes.ventas(r)
    assert "Saldo" not in mensajes.clausulas(r, CONFIG)


def test_las_dudas_se_dicen_sin_que_suenen():
    r = motor()
    r.inputs["jugadores"][13] |= {"estado": "duda", "p_juega": 0.65}
    texto = mensajes.informe(r, CONFIG_MOTOR)
    assert "en duda · juega al 65 %" in texto
    assert next(a for a in mensajes.avisos(r) if a.clave == "bajas").firma is None


def _con_recomendaciones(*recomendaciones, **inputs):
    r = motor()
    return dataclasses.replace(
        r, recomendaciones=recomendaciones, inputs={**r.inputs, **inputs}
    )


def _venta(jid, **detalle):
    base = {"nombre": f"J{jid}", "ya_en_mercado": False}
    return dataclasses.replace(
        rec("venta", "vender", 1_000_000, jid), detalle={**base, **detalle}
    )


def test_quien_paga_las_pujas_no_sale_dos_veces_en_ventas():
    plan = {"jugadores": [13], "ingreso": 1_000_000}
    pagar = dataclasses.replace(
        rec("saldo", "vender_para_pujar", 1_000_000, None),
        detalle={"urgente": False, "plan": plan},
    )
    texto = mensajes.ventas(_con_recomendaciones(pagar, _venta(13), _venta(14)))
    assert "a la venta para pagar las pujas" in texto
    assert "J13 ➜" not in texto and "J14 ➜ véndelo ya <i>" in texto


def test_si_te_faltaria_dinero_por_las_pujas_se_dice_sin_alarma():
    plan = {"jugadores": [13], "ingreso": 3_000_000}
    falta = dataclasses.replace(
        rec("saldo", "cubrir_saldo", -2_500_000, None),
        detalle={"urgente": False, "plan": plan, "saldo_proyectado": -2_500_000},
    )
    r = _con_recomendaciones(falta)
    texto = mensajes.informe(r, CONFIG_MOTOR)
    assert "Si ganas todas tus pujas te faltan 2,5M ➜ vende <b>" in texto
    assert "URGENTE" not in texto
    assert next(a for a in mensajes.avisos(r) if a.clave == "saldo").firma is None
    assert mensajes.veredicto(r, 13).startswith("🏷️ Véndelo si ganas")


def test_una_venta_de_quien_se_desploma_corre_prisa():
    r = _con_recomendaciones(_venta(13, cambio_7d=-0.15), _venta(14, cambio_7d=-0.05))
    texto = mensajes.ventas(r)
    assert "J13 ➜ véndelo ya hoy 🔻" in texto and "J14 ➜ véndelo ya <i>" in texto
    assert "Se espera que baje un 15 %" in texto
    # Si el motivo ya lo dice, no se repite.
    ya = Factor("Se espera que baje un 15,0 % esta semana", 1.0)
    venta = dataclasses.replace(_venta(13, cambio_7d=-0.15), factores=(ya,))
    assert mensajes.ventas(_con_recomendaciones(venta)).count("Se espera que") == 1


def test_el_veredicto_de_quien_ya_esta_a_la_venta():
    puesto = dataclasses.replace(
        _venta(13, ya_en_mercado=True), accion="poner_en_mercado"
    )
    r = _con_recomendaciones(puesto)
    assert mensajes.veredicto(r, 13).startswith("🏷️ Bien puesto a la venta")
