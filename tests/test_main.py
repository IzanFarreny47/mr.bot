import main
from tests.builders import CORTE
from tests.test_recommender import (
    CONFIG_MOTOR,
    con_mercado,
    liga_con_fichable,
    motor,
    oferta_fichable,
    situacion,
)


def test_texto_del_resultado_en_castellano():
    texto = main.texto_resultado(motor())
    assert "Precio del punto: 375.000 €" in texto
    assert "Vas a 12 pts del líder: cada punto vale más" in texto
    assert "Once recomendado para la jornada 8:" in texto
    assert "<- capitán x3" in texto
    assert "Jugador 14" in texto
    assert "Banquillo:" in texto
    assert "Alternativas:" in texto
    assert "Avisos:" in texto
    assert "juega al 100 %" in texto


def test_texto_sin_recomendacion_solo_muestra_el_aviso():
    texto = main.texto_resultado(motor(sit=situacion(datos_leidos_en=None)))
    assert "Once recomendado" not in texto
    assert "Precio del punto" not in texto
    assert "No hay datos de la liga" in texto


def test_recomendar_guarda_las_recomendaciones(bd, monkeypatch):
    previsto = motor()
    monkeypatch.setattr(main, "ejecutar_motor", lambda *a, **k: previsto)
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
    assert "Hoy no pujes: No hay jugadores de otros managers en el mercado" in texto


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
    monkeypatch.setattr(main, "ejecutar_motor", lambda *a, **k: previsto)
    assert main.main(["recomendar"]) == 0
    assert "Mercado:" in capsys.readouterr().out
    import sqlite3

    fila = (
        sqlite3.connect(tmp_path / "mister.db")
        .execute("SELECT COUNT(*) FROM recomendaciones WHERE tipo = 'puja'")
        .fetchone()
    )
    assert fila[0] == 1
