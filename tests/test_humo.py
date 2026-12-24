"""Pruebas de humo: piezas que se usan con la BD de verdad y no tenían ningún test."""

import json
import subprocess
import sys
from datetime import timedelta

import pytest

import main
from core import recalibracion
from core.config import cargar_config
from core.paths import RAIZ
from logic.features import calcular_features, cargar_datos
from logic.tipos import Factor, Recomendacion
from tests.builders import CORTE, poblar


def test_las_tareas_y_el_menu_no_cargan_pandas():
    """Son 50 MB y un segundo en cada orden: solo los usan la revisión semanal y
    `calibrar`."""
    codigo = "import sys, main, core.escucha; sys.exit('pandas' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ).returncode == 0


@pytest.mark.parametrize(
    ("texto", "ids"),
    [("delan", [1]), ("PORTERO b", [2]), ("nadie", []), ("  ", []), ("%", [])],
)
def test_buscar_jugadores(bd, texto, ids):
    poblar(bd)
    assert [j["id"] for j in bd.buscar_jugadores(texto)] == ids


def test_ficha_de_un_jugador(bd):
    poblar(bd)
    ficha = bd.ficha_jugador(1, CORTE)
    assert (ficha["nombre"], ficha["dueno"], ficha["mercado"]) == (
        "Delantero A",
        None,
        None,
    )
    assert ficha["valores"] and ficha["puntos"]
    assert bd.ficha_jugador(999, CORTE) is None


def test_revisar_proponer_y_calibrar_con_pocos_datos_no_se_rompen(bd):
    poblar(bd)
    config = cargar_config()
    revisiones, cambios = recalibracion.proponer(bd, config, CORTE)
    assert cambios == {}
    assert {r.modelo for r in revisiones} >= {"M3", "M5", "M1-M2", "Sesgos"}
    assert set(main._calibrar(config, bd, CORTE)) >= {"valor", "rivales", "puntos"}


def test_los_valores_ya_leidos_dan_lo_mismo(bd):
    """`cargar_datos` con los valores de otro corte posterior: no se cuela nada."""
    poblar(bd, con_futuro=True)
    config = cargar_config()
    ayer = CORTE - timedelta(days=1)
    de_hoy = cargar_datos(bd, CORTE + timedelta(days=5)).valores
    solo = calcular_features(cargar_datos(bd, ayer), config, ayer)
    con_los_de_hoy = calcular_features(cargar_datos(bd, ayer, de_hoy), config, ayer)
    assert solo.jugadores == con_los_de_hoy.jugadores


def test_lo_usado_para_decidir_se_guarda_una_vez_por_tanda(bd):
    def rec(tipo, jid):
        return Recomendacion(tipo, "x", jid, 1, 1.0, 1.0, (Factor("f", 1.0),), {})

    inputs = {"fecha_corte": CORTE.isoformat(), "jornada": 8, "jugadores": {"1": {}}}
    bd.guardar_recomendaciones([rec("puja", 1), rec("venta", 2)], CORTE, inputs)
    filas = bd._con.execute("SELECT inputs_json FROM recomendaciones ORDER BY id")
    primera, segunda = (json.loads(f["inputs_json"]) for f in filas)
    assert primera == inputs
    assert segunda == {"fecha_corte": CORTE.isoformat(), "jornada": 8}
    assert all(
        r["fecha_corte"] == CORTE for r in bd.recomendaciones_desde(CORTE.date())
    )


class _Entorno:
    notifier, bd = None, None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def ahora(self):
        return CORTE


def test_las_ordenes_de_tareas(monkeypatch, tmp_path, capsys):
    """`pendientes` hace lo que toca y lo dice; con otro proceso trabajando, nada."""
    monkeypatch.setattr(main, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(main, "_entorno", lambda *a: _Entorno())
    monkeypatch.setattr(main, "latir", lambda n: None)
    monkeypatch.setattr(main, "hacer_pendientes", lambda e, no_antes: [])
    assert main._tareas("pendientes", "t", None) == 0
    assert "Nada pendiente" in capsys.readouterr().out

    monkeypatch.setattr(main, "_tarea_ahora", lambda *a: None)
    assert main._tareas("prejornada", "t", None) == 1

    with main.candado(tmp_path / "tareas.lock") as mio:
        assert mio
        assert main._tareas("pendientes", "t", None) == 0
        assert main._tareas("informe", "t", None) == 1


def test_el_servicio_relee_el_token_en_cada_vuelta(monkeypatch, tmp_path):
    usados = []
    tokens = iter(["nuevo", None])
    monkeypatch.setattr(main, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(main, "_token_actual", lambda: next(tokens))
    monkeypatch.setattr(main, "_entorno", lambda token, n: usados.append(token))
    monkeypatch.setattr(main, "servicio", lambda abrir, ruta: (abrir(), abrir()))
    assert main._tareas("servicio", "viejo", None) == 0
    assert usados == ["nuevo", "viejo"]
