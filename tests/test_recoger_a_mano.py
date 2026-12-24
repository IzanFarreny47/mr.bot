import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import core.tareas as tareas
from core.api_client import MisterNoDisponible, TokenCaducado
from core.copias import SubidaFallida
from core.tareas import Entorno, candado, recoger_a_mano, soltar_candado
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.test_tareas import NotifierFalso

AHORA = datetime(2026, 12, 24, 13, tzinfo=UTC)
RESUMEN = SimpleNamespace(
    mercado=20,
    plantillas=8,
    fichas=60,
    fichas_pendientes=5,
    estadisticas_pendientes=0,
    completo=True,
)


@pytest.fixture
def entorno(monkeypatch, bd):
    cliente = SimpleNamespace(peticiones=0)
    e = Entorno(CONFIG, bd, NotifierFalso(), lambda: cliente, lambda: AHORA)
    monkeypatch.setattr(tareas, "recoger", lambda *a, **k: RESUMEN)
    return e


def test_recoge_y_no_repite_hasta_pasados_15_minutos(entorno, tmp_path):
    ruta = tmp_path / "x.lock"
    assert recoger_a_mano(entorno, ruta).startswith("✅ Datos al día: 20 ofertas")
    assert "15 min" in recoger_a_mano(entorno, ruta)
    entorno.ahora = lambda: AHORA + timedelta(minutes=14, seconds=10)
    assert "en 1 min" in recoger_a_mano(entorno, ruta)
    entorno.ahora = lambda: AHORA + timedelta(minutes=15)
    assert recoger_a_mano(entorno, ruta).startswith("✅")


def test_no_se_cruza_con_las_tareas_programadas(entorno, tmp_path):
    ruta = tmp_path / "x.lock"
    entorno.ahora = lambda: datetime.now(UTC)  # el candado se mide con la hora real
    with candado(ruta) as mio:
        assert mio and "haciendo sus tareas" in recoger_a_mano(entorno, ruta)
    assert entorno.bd.ultima_ejecucion() is None


@pytest.mark.parametrize(
    ("error", "texto"),
    [(TokenCaducado("x"), "sesión de Mister"), (MisterNoDisponible("x"), "Mister")],
)
def test_un_fallo_de_mister_se_explica(entorno, tmp_path, monkeypatch, error, texto):
    def falla(*a, **k):
        raise error

    monkeypatch.setattr(tareas, "recoger", falla)
    respuesta = recoger_a_mano(entorno, tmp_path / "x.lock")
    assert texto in respuesta and not respuesta.startswith("✅")
    assert not (tmp_path / "x.lock").exists()
    # Tras un fallo no se dice "acabo de recoger", y se puede repetir antes.
    assert "ha fallado" in recoger_a_mano(entorno, tmp_path / "x.lock")
    monkeypatch.setattr(tareas, "recoger", lambda *a, **k: RESUMEN)
    entorno.ahora = lambda: AHORA + timedelta(minutes=2)
    assert recoger_a_mano(entorno, tmp_path / "x.lock").startswith("✅")


def test_al_cerrarse_solo_suelta_su_candado(tmp_path):
    ruta = tmp_path / "x.lock"
    soltar_candado(ruta)  # no hay: no pasa nada
    ruta.write_text("1", encoding="utf-8")
    soltar_candado(ruta)
    assert ruta.exists()  # es de otro proceso
    ruta.write_text(str(os.getpid()), encoding="utf-8")
    soltar_candado(ruta)
    assert not ruta.exists()


def test_si_la_copia_no_sube_se_avisa_una_vez_y_la_tarea_vale(
    entorno, tmp_path, monkeypatch
):
    horas = []

    def falla(ruta, config):
        horas.append(1)
        raise SubidaFallida(f"0{len(horas)}:00 sin sitio", "sin sitio")

    monkeypatch.setattr(tareas.copias, "copia_ahora", lambda *a: tmp_path / "c.gz")
    monkeypatch.setattr(tareas.copias, "subir", falla)
    assert tareas._copia(None, entorno) == "hecha_sin_subir"
    assert tareas._copia(None, entorno) == "hecha_sin_subir"
    assert len(entorno.notifier.enviados) == 1
    monkeypatch.setattr(tareas.copias, "subir", lambda *a: "nube:x")
    assert tareas._copia(None, entorno) == "hecha"
