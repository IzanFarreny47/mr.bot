from datetime import UTC, datetime, timedelta

from core import scheduler
from core.scheduler import pendientes, siguiente, tareas_entre, ultimo_mercado_antes
from tests.builders import CONFIG_MODELOS as CONFIG


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


# Viernes 30/10/2026, 21:00 en Madrid (CET, UTC+1): la jornada 11.
INICIO = utc(2026, 10, 30, 20)
JORNADAS = [(4052, INICIO)]


def de_tipo(tareas, tipo):
    return [t for t in tareas if t.tipo == tipo]


def test_el_informe_es_a_las_8_de_madrid_y_sirve_hasta_el_siguiente():
    tareas = tareas_entre(utc(2026, 10, 28), utc(2026, 10, 28, 23), [], CONFIG)
    (informe,) = de_tipo(tareas, "informe")
    assert informe.clave == "informe:2026-10-28"
    assert informe.momento == utc(2026, 10, 28, 7)  # CET
    assert informe.caduca == utc(2026, 10, 29, 7)


def test_las_horas_siguen_el_cambio_de_hora():
    # El 25/10/2026 Madrid pasa de CEST (UTC+2) a CET (UTC+1).
    tareas = tareas_entre(utc(2026, 10, 24), utc(2026, 10, 25, 23), [], CONFIG)
    momentos = [t.momento for t in de_tipo(tareas, "informe")]
    assert momentos == [utc(2026, 10, 24, 6), utc(2026, 10, 25, 7)]


def test_cada_vigilancia_sirve_hasta_la_siguiente():
    tareas = tareas_entre(utc(2026, 10, 28), utc(2026, 10, 28, 23), [], CONFIG)
    vigilar = de_tipo(tareas, "vigilar")
    assert [t.momento.hour for t in vigilar] == [12, 16, 20]  # 13:00, 17:15, 21:00
    assert vigilar[0].caduca == vigilar[1].momento
    # La última del día, hasta la primera del siguiente.
    assert vigilar[-1].caduca == utc(2026, 10, 29, 12)
    assert vigilar[1].clave == "vigilar:2026-10-28T16:15+00:00"


def test_prejornada_tras_el_ultimo_mercado_y_repaso_2_h_antes():
    tareas = tareas_entre(utc(2026, 10, 30), utc(2026, 10, 30, 23), JORNADAS, CONFIG)
    (pre,) = de_tipo(tareas, "prejornada")
    (cambios,) = de_tipo(tareas, "prejornada_cambios")
    # Último mercado: 17:00 de Madrid (16:00 UTC), y 15 min después.
    assert pre.momento == utc(2026, 10, 30, 16, 15)
    assert (pre.clave, pre.jornada_id, pre.caduca) == ("prejornada:4052", 4052, INICIO)
    assert cambios.momento == utc(2026, 10, 30, 18)
    assert cambios.caduca == INICIO


def test_si_la_jornada_empieza_por_la_manana_el_ultimo_mercado_es_el_de_las_5():
    inicio = utc(2026, 10, 31, 13)  # sábado 14:00 en Madrid
    assert ultimo_mercado_antes(inicio, CONFIG) == utc(2026, 10, 31, 4)
    # Justo a la hora de un mercado, ese no cuenta (aún no ha pasado).
    assert ultimo_mercado_antes(utc(2026, 10, 31, 4), CONFIG) == utc(2026, 10, 30, 16)


def test_sin_repaso_si_caeria_antes_que_la_prejornada():
    # Empieza a las 18:30 de Madrid: prejornada a las 17:15, repaso a las 16:30.
    inicio = utc(2026, 10, 30, 17, 30)
    tareas = tareas_entre(
        utc(2026, 10, 30), utc(2026, 10, 30, 23), [(1, inicio)], CONFIG
    )
    assert de_tipo(tareas, "prejornada")
    assert not de_tipo(tareas, "prejornada_cambios")


def test_sin_prejornada_si_el_partido_empieza_antes_de_que_toque():
    # 17:10 de Madrid: la prejornada (17:15) llegaría tarde; queda el repaso.
    inicio = utc(2026, 10, 30, 16, 10)
    tareas = tareas_entre(
        utc(2026, 10, 30), utc(2026, 10, 30, 23), [(1, inicio)], CONFIG
    )
    assert not de_tipo(tareas, "prejornada")
    (cambios,) = de_tipo(tareas, "prejornada_cambios")
    assert cambios.momento == utc(2026, 10, 30, 14, 10)


def test_al_encender_se_hace_lo_que_aun_sirve_y_de_cada_tipo_solo_lo_ultimo():
    # Apagado desde ayer por la mañana; se enciende hoy a las 14:00 de Madrid.
    ahora = utc(2026, 10, 28, 13)
    tareas = pendientes(ahora, [], set(), CONFIG)
    assert [t.clave for t in tareas] == [
        "semanal:2026-10-26",  # el del lunes sirve toda la semana
        "copia:2026-10-28",  # la de las 03:00
        "informe:2026-10-28",
        "vigilar:2026-10-28T12:00+00:00",
    ]


def test_lo_hecho_no_se_repite():
    ahora = utc(2026, 10, 28, 13)
    hechas = {
        "semanal:2026-10-26",
        "copia:2026-10-28",
        "informe:2026-10-28",
        "vigilar:2026-10-28T12:00+00:00",
    }
    assert pendientes(ahora, [], hechas, CONFIG) == []


def test_la_prejornada_caduca_al_empezar_la_jornada():
    antes = pendientes(utc(2026, 10, 30, 19), JORNADAS, set(), CONFIG)
    assert {t.tipo for t in antes} >= {"prejornada", "prejornada_cambios"}
    despues = pendientes(INICIO + timedelta(minutes=1), JORNADAS, set(), CONFIG)
    assert not {t.tipo for t in despues} & {"prejornada", "prejornada_cambios"}


def test_siguiente_da_la_proxima_tarea():
    assert siguiente(utc(2026, 10, 28, 7, 30), [], CONFIG) == utc(2026, 10, 28, 12)
    assert siguiente(utc(2026, 10, 30, 16, 20), JORNADAS, CONFIG) == utc(
        2026, 10, 30, 18
    )


def test_los_tipos_estan_todos():
    assert set(scheduler.TIPOS) == {
        "informe",
        "vigilar",
        "prejornada",
        "prejornada_cambios",
        "semanal",
        "recordatorio",
        "copia",
    }


def test_el_semanal_es_los_lunes_a_las_9_y_sirve_una_semana():
    # Del miércoles 28-oct al miércoles 4-nov: un solo lunes, el 2-nov (CET).
    tareas = tareas_entre(utc(2026, 10, 28), utc(2026, 11, 4), [], CONFIG)
    (semanal,) = de_tipo(tareas, "semanal")
    assert semanal.clave == "semanal:2026-11-02"
    assert semanal.momento == utc(2026, 11, 2, 8)
    assert semanal.caduca == utc(2026, 11, 9, 8)
