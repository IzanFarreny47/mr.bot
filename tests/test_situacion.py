import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from core.api_client import _parsear_clasificacion, _parsear_mercado, _parsear_plantilla
from core.models import Saldo
from logic.features import cargar_situacion
from tests.builders import LEIDO, inicio, poblar
from tests.util import datos, texto

YO = 900008
T0 = datetime(
    2026, 10, 27, 5, 10, tzinfo=UTC
)  # el mercado de la fixture cierra a las 16:00
T1 = T0 + timedelta(hours=3)


@pytest.fixture
def liga(bd):
    """Calendario de jornadas (builders) y una lectura de la liga a las 05:10."""
    poblar(bd)
    bd.guardar_clasificacion(
        _parsear_clasificacion(texto("clasificacion.html")), YO, T0
    )
    plantilla = dataclasses.replace(
        _parsear_plantilla(datos("perfil_manager.json")),
        manager_id=YO,
        saldo=Saldo(actual=3_000_000, futuro=1_000_000, deuda_maxima=0),
    )
    bd.guardar_plantilla(plantilla, T0, proteccion_dias=1)
    bd.guardar_mercado(_parsear_mercado(texto("mercado.html")), T0)
    return bd, plantilla


def test_lee_mi_situacion(liga):
    bd, plantilla = liga
    s = cargar_situacion(bd, T1)
    assert s.mi_id == YO
    assert s.mis_jugadores == tuple(sorted(j.jugador_id for j in plantilla.jugadores))
    assert (s.saldo, s.saldo_futuro) == (3_000_000, 1_000_000)
    assert len(s.mercado) == 2
    assert {"jugador_id", "precio_salida", "valor", "vendedor_id", "fecha_cierre"} <= (
        s.mercado[0].keys()
    )
    assert (s.mis_puntos, s.puntos_lider) == (564, 574)
    assert s.datos_leidos_en == T0


def test_la_proxima_jornada_es_la_primera_que_no_ha_acabado(liga):
    bd, _ = liga
    # El 27-oct a las 08:10 UTC la jornada 9 (27-29 oct) es la primera sin acabar.
    s = cargar_situacion(bd, T1)
    assert (s.proxima_jornada.jornada_id, s.proxima_jornada.numero) == (109, 9)
    assert s.proxima_jornada.inicio == inicio(9)


def test_el_lider_solo_cuenta_managers_activos(liga):
    bd, _ = liga
    # El inactivo (900009) tiene 74 puntos; el líder es el 900005 con 574.
    assert cargar_situacion(bd, T1).puntos_lider == 574


def test_no_mira_al_futuro(liga):
    bd, plantilla = liga
    antes = cargar_situacion(bd, T1)
    reducida = dataclasses.replace(plantilla, jugadores=plantilla.jugadores[:1])
    tarde = T0 + timedelta(hours=25)  # otro día: el mismo día se sobrescribe
    bd.guardar_plantilla(
        dataclasses.replace(reducida, saldo=Saldo(1, 1, 0)), tarde, proteccion_dias=1
    )
    bd.guardar_clasificacion(
        [
            dataclasses.replace(m, puntos=9999)
            for m in _parsear_clasificacion(texto("clasificacion.html"))
        ],
        YO,
        tarde,
    )
    assert cargar_situacion(bd, T1) == antes
    despues = cargar_situacion(bd, tarde + timedelta(minutes=1))
    assert len(despues.mis_jugadores) == 1
    assert despues.saldo == 1
    assert despues.puntos_lider == 9999
    assert despues.datos_leidos_en == tarde


def test_las_ofertas_cerradas_no_cuentan(liga):
    bd, _ = liga
    cerrado = datetime(2026, 10, 27, 16, 30, tzinfo=UTC)
    assert cargar_situacion(bd, cerrado).mercado == ()


def test_sin_datos_todo_queda_vacio(bd):
    s = cargar_situacion(bd, LEIDO)
    assert s.mi_id is None
    assert s.mis_jugadores == ()
    assert s.saldo is None
    assert s.mercado == ()
    assert s.mis_puntos is None
    assert s.puntos_lider is None
    assert s.proxima_jornada is None
    assert s.datos_leidos_en is None
