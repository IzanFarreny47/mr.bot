"""Vuelta de los lesionados, estado de reserva de Mister y dinero para clausulazos."""

import dataclasses
from datetime import UTC, date, datetime, timedelta

import pytest

from core.api_client import _parsear_catalogo
from logic.availability import _parte_de_sano, predecir
from logic.expected_points import predecir as predecir_puntos
from logic.features import PartidoFuturo, _proximos, _sancion_despues, cargar_datos
from logic.risk import _lesion
from logic.valuation import ep_marginal
from logic.vueltas import (
    jornada_de_baja,
    jornada_de_sancion,
    partidos_de_sancion,
    plazo_vuelta,
)
from tests.builders import (
    CONFIG_MODELOS,
    contexto,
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
    assert (plazo_vuelta(texto, HOY) or [None])[0] == esperada


@pytest.mark.parametrize(
    ("texto", "desde", "esperada"),
    [
        # Un cruzado: vuelve el verano que viene, no volvió el pasado.
        ("Baja hasta julio", "Desde 04/12 (20 días)", date(2027, 7, 1)),
        ("Baja hasta agosto", "Desde 15/10 (70 días)", date(2027, 8, 1)),
        ("Baja hasta mediados de septiembre", "Desde 21/12", date(2027, 9, 15)),
        ("Baja hasta octubre", "Desde 21/12 (3 días)", date(2027, 10, 1)),
        # Una lesión vieja cuya vuelta ya debía haber pasado.
        ("Baja hasta octubre", "Desde 15/05 (223 días)", date(2026, 10, 1)),
        ("Baja hasta enero", "Desde 25/12 (364 días)", date(2026, 1, 1)),
        ("Baja hasta finales de diciembre", "Desde 21/12", date(2026, 12, 25)),
        ("Baja hasta septiembre", None, date(2027, 9, 1)),
        # El mes en que se lesionó: el del año que viene.
        ("Baja hasta mayo", "Desde 15/05 (223 días)", date(2027, 5, 1)),
        ("Baja hasta septiembre", "Desde 31/02", date(2027, 9, 1)),
    ],
)
def test_la_vuelta_se_cuenta_desde_que_se_lesiono(texto, desde, esperada):
    assert (plazo_vuelta(texto, HOY, desde) or [None])[0] == esperada


@pytest.mark.parametrize(
    ("detalle", "partidos"),
    [
        ("Sanción disciplinaria (3/4)", 1),
        ("Sanción disciplinaria (1/4)", 3),
        ("Sanción disciplinaria (4/4)", 0),
        ("Roja directa", 0),
        (None, 0),
    ],
)
def test_partidos_que_le_quedan_de_sancion(detalle, partidos):
    assert partidos_de_sancion(detalle) == partidos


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
        # Ya tenía que haber vuelto y sigue de baja: no cuenta como sano.
        ("Baja hasta noviembre", 20, 10, 0.4),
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


def _disp(*, en_curso=False, **cambios):
    proximos = tuple(PartidoFuturo(i, 13 + i, 2, True, None) for i in range(4))
    j = features_jugador(proximos=proximos, **cambios)
    feats = contexto([j], jornada_en_curso=en_curso)
    p = predecir(j, feats, CONFIG_MODELOS)
    ep = predecir_puntos(j, p, feats, CONFIG_MODELOS)
    return [round(e.p_juega, 2) for e in ep.ep_jornadas[:4]]


def test_una_sancion_de_varios_partidos_dura_lo_que_dura():
    uno = _disp(estado_externo="sancion")
    dos = _disp(estado_externo="sancion", sancion_despues=1)
    assert uno[0] == 0 and min(uno[1:]) > 0.5
    assert dos[:2] == [0, 0] and dos[2:] == uno[2:]


def test_la_duda_para_la_jornada_siguiente_no_se_queda_en_la_que_se_juega():
    duda = {"estado_externo": "duda", "vuelta_externa": "Duda para la jornada 14"}
    antes, durante = _disp(**duda), _disp(**duda, en_curso=True)
    assert durante[1] < antes[1] and durante[2:] == antes[2:]
    vieja = {**duda, "vuelta_externa": "Duda para la jornada 13"}
    assert _disp(**vieja, en_curso=True)[1] == antes[1]


@pytest.mark.parametrize(
    ("visto", "sin_ella", "empezada", "partidos"),
    [
        (22, 20, 20, 1),  # no salía justo antes de empezar: es para la siguiente
        (19, 18, 20, 0),  # ya salía: es la de la jornada que se juega
        (22, 10, 20, 0),  # días sin leer la fuente: no se sabe
        (22, 20, None, 0),  # sin jornada en curso, la próxima
    ],
)
def test_para_que_jornada_es_una_sancion(visto, sin_ella, empezada, partidos):
    estado = {
        "detalle": "Roja directa",
        "visto_desde": date(2026, 11, visto),
        "sin_ella": date(2026, 11, sin_ella),
    }
    dia = date(2026, 11, empezada) if empezada else None
    assert _sancion_despues(estado, dia) == partidos


def test_un_partido_por_jugar_de_una_jornada_adelantada_es_en_su_fecha():
    dic, feb = datetime(2026, 12, 2, tzinfo=UTC), datetime(2027, 2, 5, tzinfo=UTC)
    fila = {"jornada_id": 23, "rival_id": 9, "local": 1, "inicio": dic}
    calendario = [{**fila, "equipo_id": 1}, {**fila, "equipo_id": 2}]
    r = _proximos(calendario, {23: {"numero": 23}}, 8, {(23, 2)}, {23: (feb, feb)})
    assert r[1][0].inicio == feb and r[2][0].inicio == dic


def test_una_sancion_no_es_un_riesgo_de_lesion():
    j = features_jugador(estado_externo="sancion", jornadas_lesionado=1)
    disp = predecir(j, contexto([j]), CONFIG_MODELOS)
    assert _lesion(j, disp) == 0.1
    herido = dataclasses.replace(j, estado_externo="lesion")
    assert _lesion(herido, predecir(herido, contexto([j]), CONFIG_MODELOS)) == 1


@pytest.mark.parametrize(
    ("texto", "hoy", "vencida"),
    [
        ("Baja hasta enero", date(2027, 1, 2), False),  # queda casi todo el mes
        ("Baja hasta enero", date(2027, 2, 1), True),
        ("Baja hasta principios de enero", date(2027, 1, 10), False),
        ("Baja hasta principios de enero", date(2027, 1, 11), True),
        ("Baja hasta finales de diciembre", date(2027, 1, 1), True),
        ("Duda para la jornada 18", date(2027, 1, 2), False),
        (None, date(2027, 1, 2), False),
    ],
)
def test_cuando_ya_tenia_que_haber_vuelto(texto, hoy, vencida):
    plazo = plazo_vuelta(texto, hoy, "Desde 15/12 (9 días)")
    assert (plazo is not None and hoy > plazo[1]) is vencida


def test_el_dos_de_enero_hasta_enero_no_es_un_retraso():
    j = features_jugador(
        estado_externo="lesion",
        vuelta_externa="Baja hasta enero",
        desde_externa="Desde 01/11 (62 días)",
    )
    partido = PartidoFuturo(1, 20, 2, None, datetime(2027, 1, 17, 19, tzinfo=UTC))
    assert _parte_de_sano(j, partido, date(2027, 1, 2), CFG) == 1.0
    partido = PartidoFuturo(1, 23, 2, None, datetime(2027, 2, 7, 19, tzinfo=UTC))
    assert _parte_de_sano(j, partido, date(2027, 2, 2), CFG) == 0.4


def test_la_jornada_de_una_sancion_por_tarjetas_la_dice_la_fuente():
    detalle = "Acumulación de tarjetas 1r ciclo J17 J13 J10 J8 J2"
    assert jornada_de_sancion(detalle) == 18
    assert jornada_de_sancion("Roja directa") is None
    # Vista tras días sin leer la fuente, que antes no se sabía de cuál era.
    estado = {
        "detalle": detalle,
        "visto_desde": date(2026, 12, 20),
        "sin_ella": date(2026, 12, 8),
    }
    assert _sancion_despues(estado, date(2026, 12, 19), 17) == 1
    assert _sancion_despues(estado, date(2027, 1, 2), 18) == 0
