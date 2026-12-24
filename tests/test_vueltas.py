"""Vuelta de los lesionados, estado de reserva de Mister y dinero para clausulazos."""

import dataclasses
from datetime import UTC, date, datetime, timedelta

import pytest

from core.api_client import _parsear_catalogo
from logic.availability import _parte_de_sano
from logic.features import PartidoFuturo, cargar_datos
from logic.valuation import ep_marginal
from logic.vueltas import fecha_vuelta, jornada_de_baja
from tests.builders import (
    CONFIG_MODELOS,
    features_jugador,
    mi_plantilla,
    mini_liga,
    motor,
    perfil,
)
from tests.util import datos

HOY = date(2026, 12, 24)
CFG = {
    "vuelta_lesion": {
        "dias_cerca": 21,
        "lejos": 0.05,
        "cerca": 0.4,
        "jornada_siguiente": 0.55,
    }
}


@pytest.mark.parametrize(
    ("texto", "esperada"),
    [
        ("Baja hasta enero", date(2027, 1, 1)),
        ("Baja hasta mediados de enero", date(2027, 1, 15)),
        ("Baja hasta finales de diciembre", date(2026, 12, 25)),
        ("Baja hasta noviembre", date(2026, 11, 1)),
        ("Baja hasta febrero-marzo", date(2027, 2, 1)),
        ("Baja hasta mayo 2027", date(2027, 5, 1)),
        ("Baja confirmada para la jornada 17", None),
        (None, None),
    ],
)
def test_fecha_de_vuelta(texto, esperada):
    assert fecha_vuelta(texto, HOY) == esperada


def test_jornada_de_baja():
    assert jornada_de_baja("Baja confirmada para la jornada 17") == 17
    assert jornada_de_baja("Baja hasta enero") is None


@pytest.mark.parametrize(
    ("texto", "numero", "dia", "parte"),
    [
        ("Baja hasta enero", 20, 10, 1.0),
        ("Baja hasta finales de enero", 20, 10, 0.4),
        ("Baja hasta abril", 20, 10, 0.05),
        ("Baja confirmada para la jornada 19", 19, 10, 0.0),
        ("Baja confirmada para la jornada 19", 20, 10, 0.55),
        ("Baja confirmada para la jornada 19", 21, 10, 1.0),
        ("Lesión de rodilla", 20, 10, 0.0),
    ],
)
def test_cuanto_jugara_un_lesionado_segun_cuando_vuelve(texto, numero, dia, parte):
    j = features_jugador(estado_externo="lesion", vuelta_externa=texto)
    partido = PartidoFuturo(1, numero, 2, None, datetime(2027, 1, dia, 19, tzinfo=UTC))
    assert _parte_de_sano(j, partido, HOY, CFG) == parte


def test_el_catalogo_solo_guarda_cambios_y_su_estado_es_la_reserva(bd):
    ahora = datetime(2026, 12, 24, 9, tzinfo=UTC)
    base = _parsear_catalogo(datos("lista_jugadores.json"))[0]
    sano = dataclasses.replace(base, estado=None, puntos=10)
    herido = dataclasses.replace(sano, estado="injury")
    assert bd.guardar_cambios_catalogo([sano], ahora) == 1
    assert bd.guardar_cambios_catalogo([sano], ahora + timedelta(hours=1)) == 0
    assert bd.guardar_cambios_catalogo([herido], ahora + timedelta(hours=2)) == 1
    assert cargar_datos(bd, ahora + timedelta(hours=1)).estados == []
    (estado,) = cargar_datos(bd, ahora + timedelta(hours=3)).estados
    assert (estado["fuente"], estado["estado"]) == ("mister", "lesion")


def test_quien_vuelve_pronto_entra_en_los_onces_de_despues():
    """Sancionado o lesionado para la próxima, pero no para las siguientes: antes no
    contaba en ninguna y salía como prescindible."""
    mios = mi_plantilla()
    vuelve = dataclasses.replace(
        perfil(50, "DEL", 8.0), p_juega=0.0, eps=(0.0, 8.0, 8.0, 8.0)
    )
    nunca = ep_marginal(vuelve, mios, CONFIG_MODELOS)
    vuelve = dataclasses.replace(vuelve, p_juega_ks=(0.0, 0.9, 0.9, 0.9))
    assert nunca == 0
    assert ep_marginal(vuelve, mios, CONFIG_MODELOS) > 5
    assert ep_marginal(vuelve, mios, CONFIG_MODELOS, range(1)) == 0


def test_un_sancionado_una_jornada_puntua_en_las_siguientes():
    sancion = {
        "jugador_id": 13,
        "fuente": "f",
        "fecha": date(2026, 10, 18),
        "estado": "sancion",
        "probabilidad": None,
        "vuelta": None,
    }
    sano, r = motor(), motor(mini_liga(estados=[sancion]))
    assert 13 in sano.once.titulares and 13 not in r.once.titulares
    ventas = {x.jugador_id for x in r.recomendaciones if x.tipo == "venta"}
    assert 13 not in ventas  # es mi mejor delantero y vuelve en una semana
