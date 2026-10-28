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


def test_informe_empieza_por_lo_que_hay_que_hacer():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    texto = mensajes.informe(r, CONFIG)
    assert texto.startswith("📊 <b>Mister · dom 18/10</b> · jornada 8")
    assert "💶 Saldo 30M → " in texto
    assert texto.index("✅ <b>Qué hacer hoy</b>") < texto.index("🧩 <b>Once")
    assert "1. 🛒 Puja <b>" in texto and "</b> por <b>Fichable</b> (DEL)" in texto
    assert "    <i>Sale por " in texto
    assert all(len(t) <= 4096 for t in trocear(texto))


def test_informe_limita_las_pujas():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    texto = mensajes.informe(r, {**CONFIG, "notificaciones": {"max_pujas": 0}})
    assert "<b>Fichable</b>" not in texto
    assert "… y 1 pujas más" in texto


def test_informe_sin_pujas_dice_hoy_no_pujes_con_el_motivo():
    texto = mensajes.informe(motor(), CONFIG)
    assert "🛒 Hoy no pujes" in texto


def test_informe_sin_datos_solo_da_el_motivo():
    r = motor(sit=situacion_motor(datos_leidos_en=None))
    texto = mensajes.informe(r, CONFIG)
    assert "Qué hacer hoy" not in texto
    assert "• " in texto
    assert mensajes.avisos(r) == []


def test_once_por_lineas_con_el_capitan():
    texto = mensajes.informe(motor(), CONFIG)
    assert "🧩 <b>Once " in texto and " pts esperados" in texto
    assert "<code>POR</code> " in texto
    assert "(C x3)</b>" in texto


def test_saldo_negativo_es_la_primera_accion():
    sit = situacion_motor(saldo=-1_000_000, saldo_futuro=-1_000_000)
    r = motor(sit=sit)
    texto = mensajes.informe(r, CONFIG)
    assert "1. 🚨 Vende " in texto and "para no empezar la jornada en negativo" in texto
    assert "URGENTE" not in texto  # no se repite en los avisos
    aviso = _claves(mensajes.avisos(r))["saldo"]
    assert aviso.urgente and aviso.texto.startswith("🚨 <b>Saldo negativo</b>")
    assert "-1M" in aviso.texto
    assert aviso.firma[0] == 8


def test_blindar_y_clausular_en_acciones_y_avisos():
    r = motor(liga_con_fichable(), con_clausulas(), CONFIG_CLAUSULAS)
    texto = mensajes.informe(r, CONFIG)
    assert "🚨 Sube la cláusula de <b>Jugador 14</b> a " in texto
    assert "💰 Clausula a <b>Fichable</b> (Rival) por 4,5M" in texto
    avisos = _claves(mensajes.avisos(r))
    assert avisos["blindar"].urgente and avisos["blindar"].firma == [14]
    assert not avisos["clausulazos"].urgente
    assert avisos["clausulazos"].texto.startswith("💰 <b>Oportunidad de clausulazo")


def test_sin_problemas_los_avisos_se_dan_por_resueltos():
    avisos = _claves(mensajes.avisos(motor()))
    assert set(avisos) == {"saldo", "blindar", "bajas", "clausulazos"}
    assert all(a.firma is None for a in avisos.values())


def test_bajas_de_mi_plantilla_en_avisos():
    r = motor(mini_liga(estados=[_lesion(1, "2 semanas"), _lesion(13)]))
    texto = mensajes.informe(r, CONFIG)
    assert "⚠️ <b>Avisos</b>" in texto
    assert "lesionado · 2 semanas" in texto
    aviso = _claves(mensajes.avisos(r))["bajas"]
    assert aviso.texto.startswith("🚨 <b>Bajas en tu plantilla</b>")
    assert aviso.firma == [[1, "lesion"], [13, "lesion"]]


def test_los_nombres_se_escapan():
    r = motor()
    r.inputs["jugadores"][r.once.capitan_id]["nombre"] = "A<b>&"
    assert "A&lt;b&gt;&amp;" in mensajes.informe(r, CONFIG)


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
