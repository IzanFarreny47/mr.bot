import sqlite3
from copy import deepcopy
from types import SimpleNamespace

import pytest

import core.tareas
import main
from logic.recommender import ejecutar_motor
from tests.builders import (
    CONFIG_CLAUSULAS,
    CONFIG_MOTOR,
    CORTE,
    con_clausulas,
    con_liga,
    con_mercado,
    liga_con_fichable,
    mini_liga,
    motor,
    oferta_fichable,
    oferta_por,
    situacion_motor,
)


def test_texto_del_resultado_en_castellano():
    texto = main.texto_resultado(motor())
    assert "Precio del punto: 375.000 €" in texto
    assert "Vas empatado en cabeza: cada punto vale más" in texto
    assert "Once recomendado para la jornada 8:" in texto
    assert "<- capitán x3" in texto
    assert "Jugador 14" in texto
    assert "Banquillo:" in texto
    assert "Alternativas:" in texto
    assert "Avisos:" in texto
    assert "juega al " in texto


def test_texto_sin_recomendacion_solo_muestra_el_aviso():
    texto = main.texto_resultado(motor(sit=situacion_motor(datos_leidos_en=None)))
    assert "Once recomendado" not in texto
    assert "Precio del punto" not in texto
    assert "No hay datos de la liga" in texto


def test_recomendar_guarda_las_recomendaciones(bd, monkeypatch):
    previsto = motor()
    monkeypatch.setattr(core.tareas, "ejecutar_motor", lambda *a, **k: previsto)
    resultado = main.recomendar(CONFIG_MOTOR, bd, CORTE)
    assert resultado is previsto
    fila = bd._con.execute("SELECT * FROM recomendaciones").fetchone()
    assert fila["tipo"] == "alineacion"
    assert fila["jugador_id"] == 14
    assert fila["fecha"] == "2026-10-18"


def test_recomendar_con_bd_vacia_avisa_y_no_guarda(bd):
    resultado = main.recomendar(CONFIG_MOTOR, bd, CORTE)
    assert resultado.recomendaciones == ()
    assert "No hay datos" in resultado.alertas[0]
    assert bd._con.execute("SELECT COUNT(*) FROM recomendaciones").fetchone()[0] == 0


def test_la_orden_recomendar_no_necesita_token(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MISTER_REFRESH_TOKEN", raising=False)
    monkeypatch.setattr(main, "cargar_config", lambda: CONFIG_MOTOR)
    assert main.main(["recomendar"]) == 0
    assert "No hay datos" in capsys.readouterr().out
    assert (tmp_path / "mister.db").exists()


def test_texto_con_pujas_muestra_la_seccion_de_mercado():
    texto = main.texto_resultado(
        motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    )
    assert "Mercado:" in texto
    assert "Fichable (DEL)" in texto
    assert "salida 5.000.000 €" in texto
    assert "puja sugerida" in texto
    assert "(máx." in texto
    assert "gana al" in texto
    assert "beneficio esperado" in texto
    assert "🟢" in texto or "🟡" in texto
    assert "pts esperados en tu once" in texto
    assert "Hoy no pujes" not in texto


def test_texto_sin_pujas_dice_hoy_no_pujes_con_el_motivo():
    texto = main.texto_resultado(motor())
    assert "Mercado:" in texto
    assert "Hoy no pujes: No hay nadie en el mercado" in texto


def test_texto_con_ofertas_descartadas_las_muestra_como_contexto():
    sit = con_mercado(oferta_fichable(), saldo=1_000_000)  # no llega ni a la reserva
    texto = main.texto_resultado(motor(liga_con_fichable(), sit))
    assert "Hoy no pujes: Sin saldo disponible" in texto
    assert "⚪ Fichable" in texto


def test_la_orden_recomendar_imprime_el_mercado(monkeypatch, tmp_path, capsys):
    previsto = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "cargar_config", lambda: CONFIG_MOTOR)
    monkeypatch.setattr(core.tareas, "ejecutar_motor", lambda *a, **k: previsto)
    assert main.main(["recomendar"]) == 0
    assert "Mercado:" in capsys.readouterr().out
    fila = (
        sqlite3.connect(tmp_path / "mister.db")
        .execute("SELECT COUNT(*) FROM recomendaciones WHERE tipo = 'puja'")
        .fetchone()
    )
    assert fila[0] == 1


# --- Ventas y saldo -------------------------------------------------------------------


def test_texto_muestra_ventas_y_saldo():
    texto = main.texto_resultado(motor())
    assert "Ventas:" in texto
    assert "Poner en el mercado: Jugador 1 (POR)" in texto
    assert "precio esperado 6.000.000 €" in texto
    assert "No entra en tu once" in texto
    assert "Puedes esperar a mañana" in texto or "Véndelo antes" in texto
    assert "Saldo:" in texto
    assert "Saldo actual: 5.000.000 €" in texto
    assert "Pujas recomendadas: 0 €" in texto
    assert "Saldo proyectado al empezar la jornada: 5.000.000 €" in texto


def test_texto_sin_ventas_dice_nada_que_vender():
    otra = deepcopy(CONFIG_MOTOR)
    otra["venta"]["liquidez_permanente"] = False
    texto = main.texto_resultado(motor(config=otra))
    assert "Ventas:\n  Nada que vender" in texto


def test_texto_con_saldo_negativo_muestra_la_alerta_y_el_plan():
    sit = situacion_motor(saldo=-1_000_000, saldo_futuro=-1_000_000)
    texto = main.texto_resultado(motor(sit=sit))
    assert "! URGENTE: tu saldo al empezar la jornada sería -1.000.000 €" in texto
    assert "Plan de venta: Jugador 1 · ingresas 6.000.000 €" in texto


def test_texto_del_plan_de_venta():
    r = ejecutar_motor(
        mini_liga(), None, situacion_motor(), CONFIG_MOTOR, CORTE, 8_000_000
    )
    texto = main.texto_plan_venta(r, 8_000_000)
    assert "Vender para conseguir 8.000.000 €:" in texto
    assert "Plan recomendado: Jugador 1 · ingresas 6.000.000 €" in texto
    assert "Ingresas 6,0M (te faltaban 3,0M)" in texto


def test_texto_del_plan_cuando_el_saldo_ya_llega_o_es_imposible():
    llega = ejecutar_motor(
        mini_liga(), None, situacion_motor(), CONFIG_MOTOR, CORTE, 1_000_000
    )
    assert "ya llega" in main.texto_plan_venta(llega, 1_000_000)
    imposible = ejecutar_motor(
        mini_liga(), None, situacion_motor(), CONFIG_MOTOR, CORTE, 90_000_000
    )
    assert "No se llega a 90,0M" in main.texto_plan_venta(imposible, 90_000_000)


def test_texto_del_plan_sin_datos_frescos_muestra_el_aviso():
    r = ejecutar_motor(
        mini_liga(),
        None,
        situacion_motor(datos_leidos_en=None),
        CONFIG_MOTOR,
        CORTE,
        5_000_000,
    )
    texto = main.texto_plan_venta(r, 5_000_000)
    assert "No se puede calcular el plan para 5.000.000 €" in texto
    assert "No hay datos" in texto


def test_la_orden_vender_imprime_el_plan_y_no_guarda(monkeypatch, tmp_path, capsys):
    previsto = ejecutar_motor(
        mini_liga(), None, situacion_motor(), CONFIG_MOTOR, CORTE, 8_000_000
    )
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "cargar_config", lambda: CONFIG_MOTOR)
    monkeypatch.setattr(core.tareas, "ejecutar_motor", lambda *a, **k: previsto)
    assert main.main(["vender", "8000000"]) == 0
    assert "Plan recomendado: Jugador 1" in capsys.readouterr().out
    fila = sqlite3.connect(tmp_path / "mister.db").execute(
        "SELECT COUNT(*) FROM recomendaciones"
    )
    assert fila.fetchone()[0] == 0


def test_la_orden_vender_pasa_el_importe_al_motor(monkeypatch, tmp_path):
    recibido = {}

    def falso(datos, ayer, situacion, config, ahora, objetivo=None):
        recibido["objetivo"] = objetivo
        return motor(sit=situacion_sin_datos())

    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "cargar_config", lambda: CONFIG_MOTOR)
    monkeypatch.setattr(core.tareas, "ejecutar_motor", falso)
    assert main.main(["vender", "12000000"]) == 0
    assert recibido["objetivo"] == 12_000_000


def test_vender_sin_importe_es_un_error_de_uso(capsys):
    with pytest.raises(SystemExit) as salida:
        main.main(["vender"])
    assert salida.value.code == 2
    assert "importe" in capsys.readouterr().err


def situacion_sin_datos():
    return situacion_motor(datos_leidos_en=None)


# --- Ofertas ------------------------------------------------------------------------


def motor_con_ofertas():
    sit = con_liga(
        puntos_rival=300,
        rival_posee=(16,),
        saldo=30_000_000,
        saldo_futuro=30_000_000,
        ofertas_recibidas=(oferta_por(1, 7_000_000, 1), oferta_por(14, 7_000_000, 2)),
    )
    return motor(liga_con_fichable(), sit)


def test_texto_muestra_las_dos_secciones_de_ofertas():
    texto = main.texto_resultado(motor_con_ofertas())
    assert "Ofertas recibidas:" in texto
    assert "✅ Aceptar: Jugador 1 · ofrecen 7.000.000 € · margen 1.000.000 €" in texto
    assert "Te ofrecen 7,0M y para ti vale 6,0M: 1,0M más" in texto
    assert "❌ Rechazar: Jugador 14 · ofrecen 7.000.000 €" in texto
    assert "Ofertas que podrías hacer:" in texto
    assert "Ofrecer 6.600.000 € por Fichable (DEL) · beneficio esperado" in texto
    assert "(un +10 % sobre su valor)" in texto
    assert "Ofertas recibidas que aceptarías: 7.000.000 €" in texto


def test_texto_sin_ofertas_lo_dice():
    texto = main.texto_resultado(motor())
    assert "Ofertas recibidas:\n  Ninguna pendiente" in texto
    assert "Ofertas que podrías hacer:\n  Ninguna que merezca la pena" in texto
    assert "Ofertas recibidas que aceptarías" not in texto


def test_recomendar_guarda_las_ofertas_en_recomendaciones(bd, monkeypatch):
    previsto = motor_con_ofertas()
    monkeypatch.setattr(core.tareas, "ejecutar_motor", lambda *a, **k: previsto)
    main.recomendar(CONFIG_MOTOR, bd, CORTE)
    filas = bd._con.execute(
        "SELECT tipo, accion, jugador_id, importe FROM recomendaciones "
        "WHERE tipo LIKE 'oferta%' ORDER BY tipo, jugador_id"
    ).fetchall()
    assert [tuple(f) for f in filas] == [
        ("oferta_recibida", "aceptar", 1, 7_000_000),
        ("oferta_recibida", "rechazar", 14, 7_000_000),
        ("oferta_rival", "ofrecer", 16, 6_600_000),
    ]


def test_la_orden_recomendar_imprime_las_ofertas(monkeypatch, tmp_path, capsys):
    previsto = motor_con_ofertas()
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "cargar_config", lambda: CONFIG_MOTOR)
    monkeypatch.setattr(core.tareas, "ejecutar_motor", lambda *a, **k: previsto)
    assert main.main(["recomendar"]) == 0
    salida = capsys.readouterr().out
    assert "Ofertas recibidas:" in salida
    assert "Ofertas que podrías hacer:" in salida


# --- Cláusulas y riesgo ---------------------------------------------------------------


def motor_con_clausulas(**cambios):
    return motor(liga_con_fichable(), con_clausulas(**cambios), CONFIG_CLAUSULAS)


def test_texto_sin_nada_que_hacer_con_las_clausulas_lo_dice():
    texto = main.texto_resultado(motor())
    assert "Cláusulas:" in texto
    assert "Nada que blindar" in texto
    assert "Ningún clausulazo que merezca la pena" in texto
    assert "Cláusulas recomendadas" not in texto


def test_texto_muestra_blindar_y_clausular_con_sus_factores():
    texto = main.texto_resultado(motor_con_clausulas())
    assert "Blindar: Jugador 14 · sube" in texto
    assert "la cláusula (4.500.000 € → " in texto
    assert "Subir " in texto and "Riesgo de clausulazo" in texto
    assert "Clausular: Fichable (de Rival) · cláusula 4.500.000 € · beneficio" in texto
    assert "Habría que blindarlo después (~0,9M)" in texto
    assert "Cláusulas recomendadas (clausulazos y blindajes): " in texto
    assert "Nada que blindar" not in texto


def test_texto_si_hoy_te_han_clausulado_explica_por_que_no_blinda():
    texto = main.texto_resultado(motor_con_clausulas(hoy_me_clausulan=True))
    assert "Nada que blindar (Hoy ya te han clausulado: nadie más puede" in texto
    assert "Clausular: Fichable" in texto


def test_texto_lista_los_protegidos_que_serian_interesantes():
    r = motor_con_clausulas()
    r.inputs["clausulas"]["ataque"]["protegidos"].append(
        {"nombre": "Otro", "clausula": 5_000_000, "disponible_texto": "con escudo"}
    )
    assert "Otro · cláusula 5.000.000 € · con escudo" in main.texto_resultado(r)


def test_texto_de_la_puja_muestra_el_recorte_por_riesgo():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    (puja,) = (x for x in r.recomendaciones if x.tipo == "puja")
    puja.detalle["texto_riesgo"] = "Riesgo alto (lesión, rol): puja máxima −15 %"
    assert "· Riesgo alto (lesión, rol): puja máxima −15 %" in main.texto_resultado(r)


def test_recomendar_guarda_las_recomendaciones_de_clausula(bd, monkeypatch):
    previsto = motor_con_clausulas()
    monkeypatch.setattr(core.tareas, "ejecutar_motor", lambda *a, **k: previsto)
    main.recomendar(CONFIG_MOTOR, bd, CORTE)
    filas = bd._con.execute(
        "SELECT accion, jugador_id FROM recomendaciones WHERE tipo = 'clausula' "
        "ORDER BY accion"
    ).fetchall()
    assert [tuple(f) for f in filas] == [("blindar", 14), ("clausular", 16)]


# --- Telegram -------------------------------------------------------------------------


class NotifierFalso:
    def __init__(self, falla=False):
        self.enviados: list[tuple[str, bool]] = []
        self.falla = falla

    def enviar(self, texto, *, urgente=False):
        if self.falla:
            raise main.ErrorTelegram("Telegram rechaza el mensaje: chat not found")
        self.enviados.append((texto, urgente))
        return 1

    def avisar(self, bd, aviso):
        if aviso.firma is None:
            return False
        self.enviar(aviso.texto, urgente=aviso.urgente)
        return True

    es_nuevo = staticmethod(main.Notifier.es_nuevo)

    def anotar(self, bd, aviso):
        main.Notifier.anotar(self, bd, aviso)

    def _ahora(self):
        return CORTE


CONFIG_TELEGRAM = {
    **CONFIG_MOTOR,
    "notificaciones": {
        "silencio_nocturno": ["00:00", "08:00"],
        "max_pujas": 5,
        "repetida_tras_dias": 3,
        "callar_venta_dias": 14,
    },
}


def _orden_telegram(monkeypatch, tmp_path, previsto, notifier):
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main, "cargar_config", lambda: CONFIG_TELEGRAM)
    monkeypatch.setattr(core.tareas, "ejecutar_motor", lambda *a, **k: previsto)
    monkeypatch.setattr(main.Notifier, "desde_entorno", lambda config: notifier)


def test_recomendar_por_telegram_manda_un_solo_informe_y_anota_los_avisos(
    monkeypatch, tmp_path, capsys
):
    previsto = motor(liga_con_fichable(), con_clausulas(), CONFIG_CLAUSULAS)
    notifier = NotifierFalso()
    _orden_telegram(monkeypatch, tmp_path, previsto, notifier)
    assert main.main(["recomendar", "--telegram"]) == 0
    ((texto, urgente),) = notifier.enviados
    assert texto.startswith("⚽") and "Blinda a <b>14</b>" in texto
    assert urgente  # trae un aviso urgente nuevo
    assert "Informe enviado por Telegram" in capsys.readouterr().out

    assert main.main(["recomendar", "--telegram"]) == 0
    assert notifier.enviados[1][1] is False  # el mismo aviso ya no hace sonar


def test_recomendar_por_telegram_sin_configurar_avisa(monkeypatch, tmp_path, capsys):
    _orden_telegram(monkeypatch, tmp_path, motor(), None)
    assert main.main(["recomendar", "--telegram"]) == 1
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_recomendar_por_telegram_si_falla_lo_dice(monkeypatch, tmp_path, capsys):
    _orden_telegram(monkeypatch, tmp_path, motor(), NotifierFalso(falla=True))
    assert main.main(["recomendar", "--telegram"]) == 1
    assert "chat not found" in capsys.readouterr().err


def test_telegram_solo_con_recomendar(capsys):
    with pytest.raises(SystemExit):
        main.main(["rivales", "--telegram"])
    assert "--telegram solo sirve con recomendar" in capsys.readouterr().err


def test_un_error_de_la_orden_se_avisa_y_al_arreglarse_se_olvida(bd):
    notifier = NotifierFalso()
    main._avisar_error(notifier, bd, "recoger", "TokenCaducado: caducado")
    assert notifier.enviados[0][0].startswith("⚠️ <b>Error del bot</b>")
    assert notifier.enviados[0][1] is True
    main._avisar_error(notifier, bd, "recoger", None)
    assert len(notifier.enviados) == 1
    main._avisar_error(None, bd, "recoger", "otro")  # sin Telegram no pasa nada


def test_si_telegram_falla_al_avisar_del_error_no_tapa_la_orden(bd):
    main._avisar_error(NotifierFalso(falla=True), bd, "recoger", "error")


def test_recomendar_por_telegram_si_el_motor_falla_avisa_del_error(
    monkeypatch, tmp_path
):
    notifier = NotifierFalso()
    _orden_telegram(monkeypatch, tmp_path, motor(), notifier)

    def falla(*a, **k):
        raise KeyError("detalle")

    monkeypatch.setattr(core.tareas, "ejecutar_motor", falla)
    with pytest.raises(KeyError):
        main.main(["recomendar", "--telegram"])
    ((texto, urgente),) = notifier.enviados
    assert texto.startswith("⚠️ <b>Error del bot</b> en <code>recomendar</code>")
    assert urgente


# --- backfill y recoger ---------------------------------------------------------------


@pytest.fixture
def bajadas(monkeypatch, tmp_path):
    """Las órdenes que bajan datos, sin Mister: devuelve lo que se ha llamado."""
    llamadas = []
    config = {**CONFIG_TELEGRAM, "backfill": {"estadisticas": False}}
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MISTER_REFRESH_TOKEN", "x")
    monkeypatch.setattr(main, "cargar_config", lambda: config)
    monkeypatch.setattr(main.Notifier, "desde_entorno", lambda config: None)
    monkeypatch.setattr(main, "avisar_epoca", lambda *a: None)
    monkeypatch.setattr(
        main, "_crear_cliente", lambda c, t, orden: SimpleNamespace(peticiones=1)
    )

    def backfill(cliente, bd, *, con_estadisticas):
        llamadas.append(("backfill", con_estadisticas))
        return main.ResumenBackfill(548, 0)

    def recoger(cliente, bd, config):
        llamadas.append("recoger")
        return SimpleNamespace(completo=True)

    monkeypatch.setattr(main, "backfill", backfill)
    monkeypatch.setattr(main, "recoger", recoger)
    return llamadas


def test_backfill_acaba_recogiendo_la_liga(bajadas, tmp_path, capsys):
    assert main.main(["backfill"]) == 0
    assert bajadas == [("backfill", False), "recoger"]
    assert "548 fichas bajadas. Completo." in capsys.readouterr().out
    with main.BaseDatos(tmp_path / "mister.db") as bd:
        assert bd.ultima_recogida_buena() is not None


def test_si_el_backfill_falla_no_sigue(bajadas, monkeypatch, capsys):
    def falla(*a, **k):
        raise main.TokenCaducado("x")

    monkeypatch.setattr(main, "backfill", falla)
    assert main.main(["backfill"]) == 2
    assert bajadas == [] and "sesión de Mister" in capsys.readouterr().err


def test_no_baja_datos_a_la_vez_que_las_tareas(bajadas, tmp_path, capsys):
    with main.candado(tmp_path / "tareas.lock") as mio:
        assert mio and main.main(["recoger"]) == 1
    assert bajadas == [] and "ya está recogiendo" in capsys.readouterr().err


def test_un_backfill_a_medias_dice_como_seguir():
    texto = main.texto_backfill(main.ResumenBackfill(300, 248))
    assert "Quedan 248" in texto and "backfill" in texto


def test_el_menu_tiene_su_propio_log(monkeypatch, tmp_path):
    import logging

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    raiz = logging.getLogger()
    for comando, nombre in (("escuchar", "menu.log"), ("pendientes", "bot.log")):
        with monkeypatch.context() as m:
            m.setattr(raiz, "handlers", [])
            m.setattr(raiz, "level", raiz.level)
            main._configurar_log(comando)
            (_, archivo) = raiz.handlers
            archivo.close()
            assert archivo.baseFilename.endswith(nombre)
