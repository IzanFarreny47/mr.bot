from datetime import date

from core.notifier import trocear
from logic import mensajes
from tests.builders import (
    CONFIG_CLAUSULAS,
    CONFIG_MOTOR,
    con_clausulas,
    con_mercado,
    liga_con_fichable,
    mini_liga,
    motor,
    oferta_fichable,
    situacion_motor,
)

CONFIG = {**CONFIG_MOTOR, "notificaciones": {"max_pujas": 5}}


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


def test_informe_con_puja_saldo_y_avisos():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    texto = mensajes.informe_mercado(r, CONFIG)
    assert texto.startswith("📊 <b>Informe de mercado</b> · 18/10")
    assert "Saldo 30.000.000 € · al empezar la jornada" in texto
    assert "Cada punto vale" in texto
    assert "<b>Pujas</b>" in texto
    assert "<b>Fichable</b> (DEL) · salida" in texto and "→ puja <b>" in texto
    assert "<b>Avisos</b>" in texto
    assert all(len(t) <= 4096 for t in trocear(texto))


def test_informe_limita_las_pujas():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    config = {**CONFIG, "notificaciones": {"max_pujas": 0}}
    texto = mensajes.informe_mercado(r, config)
    assert "<b>Fichable</b>" not in texto
    assert "… y 1 más" in texto


def test_informe_sin_pujas_dice_hoy_no_pujes():
    texto = mensajes.informe_mercado(motor(), CONFIG)
    assert "Hoy no pujes" in texto


def test_informe_sin_datos_solo_da_el_motivo():
    r = motor(sit=situacion_motor(datos_leidos_en=None))
    texto = mensajes.informe_mercado(r, CONFIG)
    assert "Pujas" not in texto
    assert "• " in texto
    assert mensajes.alineacion(r) is None
    assert mensajes.avisos(r) == []


def test_alineacion_con_capitan_y_total():
    texto = mensajes.alineacion(motor())
    assert texto.startswith("🧩 <b>Alineación para la jornada 8</b> · ")
    assert "<b>capitán x3</b>" in texto
    assert "<code>POR</code>" in texto
    assert "Total: <b>" in texto


def test_sin_problemas_los_avisos_se_dan_por_resueltos():
    avisos = _claves(mensajes.avisos(motor()))
    assert set(avisos) == {"saldo", "blindar", "bajas", "clausulazos"}
    assert all(a.firma is None for a in avisos.values())


def test_aviso_de_saldo_negativo_con_el_plan():
    sit = situacion_motor(saldo=-1_000_000, saldo_futuro=-1_000_000)
    aviso = _claves(mensajes.avisos(motor(sit=sit)))["saldo"]
    assert aviso.urgente
    assert aviso.texto.startswith("🚨 <b>Saldo negativo</b>")
    assert "URGENTE: tu saldo al empezar la jornada sería -1.000.000 €" in aviso.texto
    assert "Para cubrirlo: vende " in aviso.texto
    assert aviso.firma[0] == 8


def test_avisos_de_blindar_y_clausulazo():
    r = motor(liga_con_fichable(), con_clausulas(), CONFIG_CLAUSULAS)
    avisos = _claves(mensajes.avisos(r))
    blindar, clausulazo = avisos["blindar"], avisos["clausulazos"]
    assert blindar.urgente and "<b>Jugador 14</b>: riesgo de robo" in blindar.texto
    assert blindar.firma == [14]
    assert not clausulazo.urgente
    assert clausulazo.texto.startswith("💰 <b>Oportunidad de clausulazo</b>")
    assert "<b>Fichable</b> (de Rival) · cláusula 4.500.000 €" in clausulazo.texto


def test_aviso_de_bajas_en_mi_plantilla():
    r = motor(mini_liga(estados=[_lesion(1, "2 semanas"), _lesion(13)]))
    aviso = _claves(mensajes.avisos(r))["bajas"]
    assert aviso.texto.startswith("🚨 <b>Bajas en tu plantilla</b>")
    assert "lesionado (vuelta: 2 semanas) · fuera del once" in aviso.texto
    assert aviso.firma == [[1, "lesion"], [13, "lesion"]]


def test_los_nombres_se_escapan():
    r = motor()
    r.inputs["jugadores"][r.once.capitan_id]["nombre"] = "A<b>&"
    assert "A&lt;b&gt;&amp;" in mensajes.alineacion(r)


def test_aviso_de_error_lleva_la_orden_y_el_error():
    aviso = mensajes.error_bot("recoger", "TokenCaducado: <401>")
    assert aviso.clave == "error:recoger"
    assert "<code>recoger</code>" in aviso.texto
    assert "TokenCaducado: &lt;401&gt;" in aviso.texto
    assert aviso.urgente and aviso.firma == "TokenCaducado: <401>"
