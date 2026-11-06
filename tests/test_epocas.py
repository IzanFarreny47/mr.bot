from datetime import UTC, datetime, timedelta

import main
from core import epocas
from core.epocas import aviso_epoca, comprobar_reinicio, es_reinicio
from core.models import Manager

AHORA = datetime(2026, 12, 15, 9, tzinfo=UTC)


def _clasificacion(bd, puntos, momento=AHORA):
    managers = [
        Manager(i, f"M{i}", n, p, 50_000_000, 20, None, True)
        for n, (i, p) in enumerate(puntos.items(), 1)
    ]
    bd.guardar_clasificacion(managers, 1, momento)


def test_reinicio_si_bajan_mucho_los_puntos_de_todos():
    antes = {1: 700, 2: 650, 3: 600}
    assert es_reinicio(antes, {1: 0, 2: 0, 3: 0})
    assert es_reinicio(antes, {1: 40, 2: 12, 3: 30})  # ya se ha jugado algo
    assert not es_reinicio(antes, {1: 710, 2: 660, 3: 600})  # sigue el ciclo
    assert not es_reinicio(antes, {1: 0, 2: 0, 3: 600})  # no todos
    assert not es_reinicio(antes, {1: 690, 2: 640, 3: 590})  # corrección pequeña
    assert not es_reinicio({}, {1: 0, 2: 0})  # sin clasificación anterior
    assert not es_reinicio({1: 0, 2: 0}, {1: 0, 2: 0})  # empieza la temporada
    # Un manager nuevo (sin puntos antes) no cuenta.
    assert es_reinicio(antes, {1: 0, 2: 0, 3: 0, 4: 0})


def test_comprobar_reinicio_anota_la_epoca(bd):
    _clasificacion(bd, {1: 700, 2: 650}, AHORA - timedelta(days=1))
    antes = bd.puntos_clasificacion()
    _clasificacion(bd, {1: 710, 2: 655}, AHORA - timedelta(hours=12))
    assert not comprobar_reinicio(bd, antes, AHORA)
    antes = bd.puntos_clasificacion()
    _clasificacion(bd, {1: 0, 2: 0})
    assert comprobar_reinicio(bd, antes, AHORA)
    assert bd.inicio_epoca() == AHORA
    # La siguiente lectura ya compara con lo de después del reinicio.
    assert not comprobar_reinicio(bd, bd.puntos_clasificacion(), AHORA)


def test_epocas_en_la_bd(bd):
    assert bd.inicio_epoca() is None
    bd.anotar_epoca(AHORA - timedelta(days=60), "manual", AHORA)
    bd.anotar_epoca(AHORA, "detectada", AHORA)
    assert bd.inicio_epoca() == AHORA
    assert bd.inicio_epoca(AHORA - timedelta(days=1)) == AHORA - timedelta(days=60)
    assert bd.borrar_ultima_epoca() == AHORA
    assert bd.inicio_epoca() == AHORA - timedelta(days=60)


def test_el_aviso_solo_vale_unos_dias_y_su_firma_es_el_inicio(bd):
    assert aviso_epoca(bd, AHORA) is None
    bd.anotar_epoca(AHORA, "detectada", AHORA)
    aviso = aviso_epoca(bd, AHORA + timedelta(hours=1))
    assert aviso.urgente and "Reinicio" in aviso.texto
    assert aviso.firma == AHORA.isoformat()
    tarde = AHORA + timedelta(days=epocas.DIAS_AVISO, hours=1)
    assert aviso_epoca(bd, tarde) is None


def test_orden_reinicio_y_deshacer(bd):
    assert "anotado" in main._reinicio(bd, AHORA, False)
    assert bd.inicio_epoca() == AHORA
    assert "Quitado" in main._reinicio(bd, AHORA, True)
    assert bd.inicio_epoca() is None
    assert "ningún" in main._reinicio(bd, AHORA, True)
