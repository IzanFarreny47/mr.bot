import json
from datetime import UTC, datetime

import pytest
import requests

from core.notifier import LIMITE, Aviso, ErrorTelegram, Notifier, en_silencio, trocear

NOCHE = datetime(2026, 10, 28, 2, tzinfo=UTC)  # 03:00 en Madrid
DIA = datetime(2026, 10, 28, 10, tzinfo=UTC)  # 11:00 en Madrid


class _Respuesta:
    def __init__(self, status=200, json=None):
        self.status_code = status
        self._json = {"ok": True} if json is None else json

    def json(self):
        return self._json


class _Sesion:
    """Hace de la API de Telegram: guarda lo que se le manda."""

    def __init__(self, respuesta=None, error=None):
        self.enviados: list[dict] = []
        self.urls: list[str] = []
        self._respuesta = respuesta or _Respuesta()
        self._error = error

    def post(self, url, data, timeout):
        if self._error:
            raise self._error
        self.urls.append(url)
        self.enviados.append(data)
        return self._respuesta


def notifier(sesion, ahora=DIA, pausas=None):
    return Notifier(
        "TOKEN-SECRETO",
        "42",
        ["00:00", "08:00"],
        sesion=sesion,
        dormir=(pausas.append if pausas is not None else lambda s: None),
        ahora=lambda: ahora,
    )


def test_trocear_un_texto_corto_lo_deja_igual():
    assert trocear("hola\nadiós") == ["hola\nadiós"]


def test_trocear_parte_por_lineas_sin_pasar_del_limite():
    texto = "\n".join(["x" * 9] * 10)  # 10 líneas de 9 + 9 saltos = 99
    trozos = trocear(texto, limite=30)
    assert all(len(t) <= 30 for t in trozos)
    assert "\n".join(trozos) == texto
    assert trozos[0] == "\n".join(["x" * 9] * 3)


def test_trocear_corta_una_linea_mas_larga_que_el_limite():
    trozos = trocear("ab\n" + "y" * 25, limite=10)
    assert trozos == ["ab", "y" * 10, "y" * 10, "y" * 5]


def test_trocear_con_el_limite_de_telegram():
    trozos = trocear("\n".join(["z" * 100] * 100))
    assert len(trozos) == 3
    assert all(len(t) <= LIMITE for t in trozos)


@pytest.mark.parametrize(
    ("ahora", "ventana", "silencio"),
    [
        (NOCHE, ["00:00", "08:00"], True),
        (DIA, ["00:00", "08:00"], False),
        (datetime(2026, 10, 28, 7, tzinfo=UTC), ["00:00", "08:00"], False),  # 08:00
        (datetime(2026, 10, 27, 22, 30, tzinfo=UTC), ["23:00", "08:00"], True),
        (DIA, ["23:00", "08:00"], False),
    ],
)
def test_en_silencio_en_hora_de_madrid(ahora, ventana, silencio):
    assert en_silencio(ahora, ventana) is silencio


def test_enviar_manda_html_al_chat():
    sesion = _Sesion()
    assert notifier(sesion).enviar("<b>hola</b>") == 1
    (datos,) = sesion.enviados
    assert datos["chat_id"] == "42"
    assert datos["text"] == "<b>hola</b>"
    assert datos["parse_mode"] == "HTML"
    assert datos["disable_notification"] is False


def test_de_noche_los_informes_llegan_sin_sonido_y_los_urgentes_con_sonido():
    sesion = _Sesion()
    n = notifier(sesion, ahora=NOCHE)
    n.enviar("informe")
    n.enviar("urgente", urgente=True)
    assert [d["disable_notification"] for d in sesion.enviados] == [True, False]


def test_entre_mensajes_hay_pausa():
    sesion, pausas = _Sesion(), []
    n = notifier(sesion, pausas=pausas)
    n.enviar("\n".join(["z" * 100] * 100))  # 3 trozos
    n.enviar("otro")
    assert len(sesion.enviados) == 4
    assert pausas == [1.0, 1.0, 1.0]


def test_un_rechazo_de_telegram_da_su_motivo():
    respuesta = _Respuesta(400, {"ok": False, "description": "chat not found"})
    with pytest.raises(ErrorTelegram, match="chat not found"):
        notifier(_Sesion(respuesta)).enviar("hola")


def test_un_fallo_de_conexion_no_muestra_el_token():
    error = requests.ConnectionError("https://api.telegram.org/botTOKEN-SECRETO/x")
    with pytest.raises(ErrorTelegram) as info:
        notifier(_Sesion(error=error)).enviar("hola")
    assert "TOKEN-SECRETO" not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_desde_entorno_sin_variables_no_hay_notifier(monkeypatch):
    config = {"notificaciones": {"silencio_nocturno": ["00:00", "08:00"]}}
    assert Notifier.desde_entorno(config) is None
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    assert isinstance(Notifier.desde_entorno(config), Notifier)


def test_un_aviso_no_se_repite_mientras_no_cambie(bd):
    sesion = _Sesion()
    n = notifier(sesion)
    assert n.avisar(bd, Aviso("bajas", "J1 lesionado", [[1, "lesion"]]))
    assert not n.avisar(
        bd, Aviso("bajas", "J1 lesionado (otro texto)", [[1, "lesion"]])
    )
    assert n.avisar(bd, Aviso("bajas", "J1 y J2", [[1, "lesion"], [2, "lesion"]]))
    assert len(sesion.enviados) == 2


def test_un_aviso_resuelto_se_olvida_y_si_vuelve_se_repite(bd):
    sesion = _Sesion()
    n = notifier(sesion)
    aviso = Aviso("saldo", "Saldo negativo", [8, 1])
    assert n.avisar(bd, aviso)
    assert not n.avisar(bd, Aviso("saldo"))  # ya no se da
    assert bd.firma_aviso("saldo") is None
    assert n.avisar(bd, aviso)
    assert len(sesion.enviados) == 2


def test_un_aviso_que_falla_al_enviarse_se_intenta_otra_vez(bd):
    respuesta = _Respuesta(500, {"ok": False, "description": "caído"})
    with pytest.raises(ErrorTelegram):
        notifier(_Sesion(respuesta)).avisar(bd, Aviso("bajas", "x", [1]))
    assert bd.firma_aviso("bajas") is None


def test_trocear_no_parte_un_bloque_plegable():
    plegable = "<blockquote expandable><b>Por qué</b>\n" + "\n".join(["p" * 9] * 3)
    plegable += "</blockquote>"
    trozos = trocear("a" * 20 + "\n" + plegable, limite=100)  # el bloque mide 80
    assert trozos == ["a" * 20, plegable]


def test_trocear_un_plegable_enorme_lo_parte_en_varios_cerrados():
    lineas = "\n".join(["p" * 9] * 10)
    plegable = f"<blockquote expandable>{lineas}</blockquote>"
    trozos = trocear(plegable, limite=60)
    assert len(trozos) > 1
    for t in trozos:
        assert len(t) <= 60
        assert t.startswith("<blockquote expandable>") and t.endswith("</blockquote>")


def test_si_falla_un_trozo_dice_cuantos_llegaron():
    class _FallaEnElSegundo(_Sesion):
        def post(self, url, data, timeout):
            if self.enviados:
                return _Respuesta(500, {"ok": False, "description": "caído"})
            return super().post(url, data, timeout)

    with pytest.raises(ErrorTelegram) as info:
        notifier(_FallaEnElSegundo()).enviar("\n".join(["z" * 100] * 100))
    assert info.value.enviados == 1


def test_mandar_con_botones_editar_y_escuchar():
    sesion = _Sesion(_Respuesta(json={"ok": True, "result": {"message_id": 9}}))
    n = notifier(sesion)
    botones = [[{"text": "🏠 Menú", "callback_data": "m"}]]
    assert n.mandar("hola", botones) == 9
    assert json.loads(sesion.enviados[-1]["reply_markup"]) == {
        "inline_keyboard": botones
    }
    n.editar(9, "adiós")
    assert sesion.enviados[-1]["message_id"] == 9
    assert sesion.urls[-1].endswith("/editMessageText")
    n.actualizaciones(5, 50)
    assert sesion.enviados[-1]["offset"] == 5 and sesion.enviados[-1]["timeout"] == 50


def test_editar_con_el_mismo_texto_no_es_un_fallo():
    cuerpo = {"ok": False, "description": "Bad Request: message is not modified"}
    n = notifier(_Sesion(_Respuesta(400, cuerpo)))
    n.editar(9, "igual")  # no lanza
    otro = notifier(_Sesion(_Respuesta(400, {"ok": False, "description": "otro"})))
    with pytest.raises(ErrorTelegram):
        otro.editar(9, "x")


def test_responder_boton_con_aviso():
    sesion = _Sesion()
    n = notifier(sesion)
    n.responder_boton("b1")
    assert "text" not in sesion.enviados[-1]
    n.responder_boton("b1", "🔒 Primero termina la configuración")
    assert sesion.enviados[-1]["text"].startswith("🔒")


def test_silenciado_todo_llega_sin_sonido_tambien_lo_urgente():
    sesion = _Sesion()
    n = Notifier(
        "TOKEN-SECRETO",
        "42",
        ["00:00", "08:00"],
        sesion=sesion,
        dormir=lambda s: None,
        ahora=lambda: DIA,
        silenciar_hasta="2026-10-28T12:00+00:00",
    )
    n.enviar("🚨 urgente", urgente=True)
    assert sesion.enviados[-1]["disable_notification"] is True
    n._silenciar_hasta = "2026-10-28T09:00+00:00"  # ya pasó
    n.enviar("🚨 urgente", urgente=True)
    assert sesion.enviados[-1]["disable_notification"] is False


def test_si_telegram_no_entiende_el_formato_va_sin_el():
    class Quisquillosa(_Sesion):
        def post(self, url, data, timeout):
            super().post(url, data, timeout)
            if "parse_mode" in data:
                error = "Bad Request: can't parse entities: unclosed tag"
                return _Respuesta(400, {"ok": False, "description": error})
            return _Respuesta()

    sesion = Quisquillosa()
    assert notifier(sesion).enviar("<b>Vende</b> a A &amp; B <i>ya") == 1
    assert sesion.enviados[-1]["text"] == "Vende a A & B ya"
    assert sesion.enviados[-1]["chat_id"] == "42"
