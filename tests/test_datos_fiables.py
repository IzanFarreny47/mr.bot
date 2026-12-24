"""Que lo guardado diga la verdad: partidos aplazados, quien no jugó, la jornada de
cada alineación probable y qué se sabía en cada momento."""

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from core.api_client import _parsear_catalogo
from core.database import BaseDatos
from core.models import AlineacionExterna, PuntosJornada
from tests.builders import _ficha
from tests.util import datos

FF = "futbolfantasy"
INICIO = datetime(2026, 10, 9, 19, tzinfo=UTC)
FIN = datetime(2026, 12, 9, 19, tzinfo=UTC)  # un partido aplazado dos meses
ANTES = datetime(2026, 11, 22, 7, tzinfo=UTC)
DESPUES = FIN + timedelta(days=2)


@pytest.fixture
def bd():
    with BaseDatos(":memory:") as base:
        yield base


def _pj(puntos, *, jornada=8, rival=14, inicio=INICIO, fin=FIN, jugo_equipo=True):
    return PuntosJornada(
        jornada_id=4041 + jornada,
        numero=jornada,
        puntos=puntos,
        equipo_jugo=jugo_equipo,
        titular=puntos is not None,
        rival_id=rival,
        inicio=inicio,
        fin=fin,
    )


def _guardar(bd, jugador_id, jornadas, leido, *, equipo=1, puntos=0):
    ficha = _ficha(jugador_id, f"J{jugador_id}", "DEF", jornadas)
    ficha = dataclasses.replace(ficha, equipo_id=equipo, puntos=puntos)
    bd.guardar_ficha(ficha, leido)


def _catalogo(**puntos):
    base = _parsear_catalogo(datos("lista_jugadores.json"))[0]
    return [
        dataclasses.replace(base, jugador_id=int(i[1:]), puntos=p)
        for i, p in puntos.items()
    ]


# --- Partidos aplazados ------------------------------------------------------------


def test_el_once_anunciado_de_un_aplazado_no_cuenta_como_jugado(bd):
    _guardar(bd, 1, [_pj(0)], ANTES)  # titular "con 0 puntos": aún no se ha jugado
    _guardar(bd, 2, [_pj(None)], ANTES)
    _guardar(bd, 3, [_pj(6, rival=9)], ANTES, equipo=3)  # otro partido, ya jugado
    _guardar(bd, 4, [_pj(None, rival=9)], ANTES, equipo=3)  # de verdad no jugó

    validos = {p["jugador_id"]: p["jugo"] for p in bd.puntos_hasta(DESPUES)}
    assert validos == {3: True, 4: False}

    _guardar(bd, 1, [_pj(0)], DESPUES)  # releída: jugó y sacó 0 de verdad
    assert {p["jugador_id"] for p in bd.puntos_hasta(DESPUES)} == {1, 3, 4}


def test_releer_a_los_companeros_no_quita_valor_a_lo_leido(bd):
    """Una jornada normal: el 0 del titular leído el sábado vale aunque a los demás
    se les relea el martes, y no se cambia por un "no jugó"."""
    sabado = SIG["fin"] - timedelta(days=2)
    martes = SIG["fin"] + timedelta(days=2)
    _guardar(bd, 1, [_pj(0, **SIG)], sabado)
    _guardar(bd, 2, [_pj(6, **SIG)], martes, puntos=6)
    assert bd.inferir_no_jugaron(_catalogo(j1=0, j2=6), martes) == 0
    assert {p["jugador_id"]: p["jugo"] for p in bd.puntos_hasta(martes)} == {
        1: True,
        2: True,
    }


def test_en_una_jornada_con_aplazado_releer_no_borra_que_se_jugo(bd):
    _guardar(bd, 4, [_pj(None)], ANTES)  # no jugó en un partido que sí se jugó
    _guardar(bd, 5, [_pj(6)], ANTES)
    assert len(bd.puntos_hasta(DESPUES)) == 2
    _guardar(bd, 5, [_pj(6)], DESPUES)
    assert len(bd.puntos_hasta(DESPUES)) == 2


def test_las_estadisticas_de_un_aplazado_se_vuelven_a_pedir_una_vez(bd):
    _guardar(bd, 1, [_pj(0)], ANTES)
    bd.marcar_sin_estadisticas(1, 4049, ANTES)
    assert bd.estadisticas_pendientes() == []  # la ficha sigue siendo la de antes
    _guardar(bd, 1, [_pj(5)], DESPUES)
    assert bd.estadisticas_pendientes() == [(1, 4049)]
    bd.marcar_sin_estadisticas(1, 4049, DESPUES)
    assert bd.estadisticas_pendientes() == []


# --- Lo que se sabía en cada momento -------------------------------------------------


def test_puntos_hasta_solo_ve_lo_leido_y_releer_no_cambia_cuando_se_supo(bd):
    leido = FIN + timedelta(days=3)
    _guardar(bd, 1, [_pj(None, jugo_equipo=False)], INICIO)  # ya se le seguía
    _guardar(bd, 1, [_pj(5)], leido)
    assert bd.puntos_hasta(FIN + timedelta(days=1)) == []
    _guardar(bd, 1, [_pj(5)], leido + timedelta(days=30))
    assert len(bd.puntos_hasta(leido)) == 1
    _guardar(bd, 1, [_pj(7)], leido + timedelta(days=31))  # Mister corrige los puntos
    assert bd.puntos_hasta(leido) == []


def test_la_primera_lectura_de_una_ficha_no_dice_cuando_se_supo(bd):
    # Un backfill trae la temporada entera: el backtesting necesita ese historial.
    futura = _pj(None, jugo_equipo=False, **SIG)
    _guardar(bd, 1, [_pj(5), futura], DESPUES)
    assert len(bd.puntos_hasta(FIN)) == 1
    _guardar(bd, 1, [_pj(5), _pj(3, **SIG)], LUEGO)  # la siguiente ya sí se sabe
    assert [p["numero"] for p in bd.puntos_hasta(SIG["fin"])] == [8]
    assert [p["numero"] for p in bd.puntos_hasta(LUEGO)] == [8, 9]


def test_las_filas_anteriores_a_la_migracion_cuentan_siempre(bd):
    _guardar(bd, 1, [_pj(5)], DESPUES)
    with bd._con:
        bd._con.execute("UPDATE puntos_jornada SET visto_en = NULL")
    assert len(bd.puntos_hasta(FIN)) == 1
    _guardar(bd, 1, [_pj(5)], DESPUES)
    assert len(bd.puntos_hasta(FIN)) == 1


# --- Quien no jugó sin que se relea su ficha -----------------------------------------

SIG = {"jornada": 9, "inicio": FIN + timedelta(days=5), "fin": FIN + timedelta(days=8)}
LUEGO = SIG["fin"] + timedelta(days=1)


def _dos_companeros(bd):
    """El 1 y el 2 (mismo equipo) leídos antes de la 9; después solo se relee el 1."""
    for jid in (1, 2):
        _guardar(bd, jid, [_pj(4), _pj(None, jugo_equipo=False, **SIG)], DESPUES,
                 puntos=4)  # fmt: skip
    _guardar(bd, 1, [_pj(4), _pj(6, **SIG)], LUEGO, puntos=10)


def test_puntos_sin_cambios_y_equipo_que_jugo_es_que_no_jugo(bd):
    _dos_companeros(bd)
    assert bd.inferir_no_jugaron(_catalogo(j1=10, j2=4), LUEGO) == 1
    novena = {p["jugador_id"]: p for p in bd.puntos_hasta(LUEGO) if p["numero"] == 9}
    assert (novena[2]["jugo"], novena[2]["puntos"]) == (False, None)
    assert novena[1]["puntos"] == 6
    assert bd.inferir_no_jugaron(_catalogo(j1=10, j2=4), LUEGO) == 0  # idempotente

    _guardar(bd, 2, [_pj(4), _pj(0, **SIG)], LUEGO, puntos=4)  # la ficha manda
    novena = {p["jugador_id"]: p for p in bd.puntos_hasta(LUEGO) if p["numero"] == 9}
    assert novena[2]["jugo"]


@pytest.mark.parametrize(
    ("puntos_2", "momento"),
    [
        (9, LUEGO),  # sus puntos han cambiado: jugó, hay que leer la ficha
        (None, LUEGO),  # no sale en el catálogo
        (4, SIG["fin"] + timedelta(hours=1)),  # Mister aún puede estar cerrándola
    ],
)
def test_no_se_deduce_nada_si_hay_dudas(bd, puntos_2, momento):
    _dos_companeros(bd)
    catalogo = _catalogo(j1=10) if puntos_2 is None else _catalogo(j1=10, j2=puntos_2)
    assert bd.inferir_no_jugaron(catalogo, momento) == 0


def test_no_se_deduce_nada_si_no_consta_que_su_equipo_jugara(bd):
    for jid in (1, 2):
        _guardar(bd, jid, [_pj(4), _pj(None, jugo_equipo=False, **SIG)], DESPUES,
                 puntos=4)  # fmt: skip
    assert bd.inferir_no_jugaron(_catalogo(j1=4, j2=4), LUEGO) == 0


# --- La jornada de cada alineación probable ------------------------------------------


def _alineacion(bd, partido, equipos, leido, prob=0.9):
    bd.guardar_alineaciones_externas(
        [
            AlineacionExterna(FF, partido, f"jug-{e}", e, "titular", prob)
            for e in equipos
        ],
        leido,
    )


@pytest.fixture
def con_calendario(bd):
    bd.guardar_mapeo_equipos(
        FF, {"uno": (1, "manual"), "catorce": (14, "manual")}, DESPUES
    )
    bd.guardar_mapeo_jugadores(FF, {"jug-uno": (1, "manual", 1.0)}, DESPUES)
    vuelta = {
        "jornada": 27,
        "inicio": datetime(2027, 3, 7, tzinfo=UTC),
        "fin": datetime(2027, 3, 9, tzinfo=UTC),
    }
    siguiente = {**SIG, "rival": 20}
    futuras = [_pj(None, jugo_equipo=False, **c) for c in ({}, siguiente, vuelta)]
    _guardar(bd, 1, futuras, INICIO)
    return bd


def test_la_jornada_sale_del_calendario_y_distingue_ida_y_vuelta(con_calendario):
    bd = con_calendario
    _alineacion(bd, "1-ida", ("uno", "catorce"), INICIO - timedelta(days=1))
    _alineacion(bd, "2-vuelta", ("uno", "catorce"), datetime(2027, 3, 5, tzinfo=UTC))
    _alineacion(bd, "3-raro", ("uno", "sin-emparejar"), INICIO)
    assert bd.completar_jornada_alineaciones() == 2
    filas = bd._con.execute(
        "SELECT DISTINCT partido_externo, jornada "
        "FROM alineaciones_probables ORDER BY 1"
    )
    assert [tuple(f) for f in filas] == [
        ("1-ida", 8),
        ("2-vuelta", 27),
        ("3-raro", None),
    ]


def test_se_usan_las_de_la_jornada_pedida_aunque_haya_otras_mas_nuevas(con_calendario):
    bd = con_calendario
    dia = INICIO - timedelta(days=1)
    _alineacion(bd, "1-esta", ("uno", "catorce"), dia, prob=0.9)
    bd.completar_jornada_alineaciones()
    _alineacion(bd, "2-otra", ("uno", "catorce"), INICIO + timedelta(days=1), prob=0.2)
    with bd._con:
        bd._con.execute(
            "UPDATE alineaciones_probables SET jornada = 9 WHERE jornada IS NULL"
        )
    corte = INICIO + timedelta(days=2)

    def prob(jornada):
        return [a["probabilidad"] for a in bd.alineaciones_externas_en(corte, jornada)]

    assert (prob(8), prob(9), prob(None)) == ([0.9], [0.2], [0.2])
    assert prob(10) == []  # solo hay de otras jornadas: mejor ninguna

    # Un partido sin averiguar leído después no tapa las de la jornada pedida.
    _alineacion(bd, "3-raro", ("uno",), INICIO + timedelta(days=1, hours=9), prob=0.1)
    with bd._con:
        bd._con.execute("DELETE FROM alineaciones_probables WHERE jornada = 9")
    assert (prob(8), prob(10)) == ([0.9], [0.1])


def test_una_vuelta_sin_fecha_de_fin_no_se_queda_con_la_ida(con_calendario):
    bd = con_calendario
    with bd._con:
        bd._con.execute("UPDATE jornadas SET fin = NULL WHERE numero = 27")
    _alineacion(bd, "1-ida", ("uno", "catorce"), INICIO - timedelta(days=1))
    bd.completar_jornada_alineaciones()
    fila = bd._con.execute("SELECT jornada FROM alineaciones_probables").fetchone()
    assert fila["jornada"] == 8
