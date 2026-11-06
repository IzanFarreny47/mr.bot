from datetime import UTC, datetime, timedelta

import main
from core.epocas import aviso_epoca, comprobar_reinicio, deshacer_epoca, es_reinicio
from core.models import Manager

AHORA = datetime(2026, 12, 15, 9, tzinfo=UTC)
CONFIG = {"epocas": {"fraccion_reinicio": 0.5, "dias_aviso": 7}}


def _clasificacion(bd, puntos, momento=AHORA):
    managers = [
        Manager(i, f"M{i}", n, p, 50_000_000, 20, None, True)
        for n, (i, p) in enumerate(puntos.items(), 1)
    ]
    bd.guardar_clasificacion(managers, 1, momento)


def test_reinicio_si_la_suma_de_puntos_cae_por_debajo_de_la_mitad():
    def reinicio(antes, ahora):
        return es_reinicio(antes, ahora, 0.5)

    antes = {1: 700, 2: 650, 3: 600}
    assert reinicio(antes, {1: 0, 2: 0, 3: 0})
    assert reinicio(antes, {1: 40, 2: 12, 3: 30})  # ya se ha jugado algo
    # Visto tarde: uno que entró tarde (pocos puntos) ya tiene más que antes.
    assert reinicio({1: 700, 2: 650, 3: 20}, {1: 30, 2: 25, 3: 28})
    assert not reinicio(antes, {1: 710, 2: 660, 3: 600})  # sigue el ciclo
    assert not reinicio(antes, {1: 690, 2: 640, 3: 590})  # corrección pequeña
    assert not reinicio(antes, {1: 0, 2: 650, 3: 600})  # corrección de uno
    assert not reinicio({}, {1: 0, 2: 0})  # sin clasificación anterior
    assert not reinicio({1: 0, 2: 0}, {1: 0, 2: 0})  # empieza la temporada
    assert reinicio(antes, {1: 0, 2: 0, 3: 0, 4: 0})  # uno nuevo no cuenta


def test_comprobar_reinicio_anota_la_epoca(bd):
    _clasificacion(bd, {1: 700, 2: 650}, AHORA - timedelta(days=1))
    antes = bd.puntos_clasificacion()
    _clasificacion(bd, {1: 710, 2: 655}, AHORA - timedelta(hours=12))
    assert not comprobar_reinicio(bd, antes, AHORA, CONFIG)
    antes = bd.puntos_clasificacion()
    _clasificacion(bd, {1: 0, 2: 0})
    assert comprobar_reinicio(bd, antes, AHORA, CONFIG)
    assert bd.inicio_epoca() == AHORA
    # La siguiente lectura ya compara con lo de después del reinicio.
    assert not comprobar_reinicio(bd, bd.puntos_clasificacion(), AHORA, CONFIG)


def test_epocas_en_la_bd(bd):
    assert bd.inicio_epoca() is None
    bd.anotar_epoca(AHORA - timedelta(days=60), "manual", AHORA)
    bd.anotar_epoca(AHORA, "detectada", AHORA)
    assert bd.inicio_epoca() == AHORA
    assert bd.inicio_epoca(AHORA - timedelta(days=1)) == AHORA - timedelta(days=60)
    assert bd.borrar_ultima_epoca() == AHORA
    assert bd.inicio_epoca() == AHORA - timedelta(days=60)


def test_el_aviso_solo_vale_unos_dias_y_su_firma_es_el_inicio(bd):
    assert aviso_epoca(bd, AHORA, CONFIG) is None
    bd.anotar_epoca(AHORA, "detectada", AHORA)
    aviso = aviso_epoca(bd, AHORA + timedelta(hours=1), CONFIG)
    assert aviso.urgente and "Reinicio" in aviso.texto
    assert aviso.firma == AHORA.isoformat()
    assert aviso_epoca(bd, AHORA + timedelta(days=7, hours=1), CONFIG) is None


def test_deshacer_no_vuelve_a_avisar_de_la_epoca_anterior(bd):
    bd.anotar_epoca(AHORA - timedelta(days=2), "detectada", AHORA - timedelta(days=2))
    bd.anotar_epoca(AHORA, "detectada", AHORA)  # falsa
    assert deshacer_epoca(bd, AHORA, CONFIG) == AHORA
    anterior = aviso_epoca(bd, AHORA, CONFIG)
    assert anterior.firma == (AHORA - timedelta(days=2)).isoformat()
    assert bd.firma_aviso("epoca") is not None  # dada por avisada


def test_orden_reinicio_y_deshacer(bd):
    assert "anotado" in main._reinicio(bd, AHORA, CONFIG, False)
    assert bd.inicio_epoca() == AHORA
    assert "Quitado" in main._reinicio(bd, AHORA, CONFIG, True)
    assert bd.inicio_epoca() is None
    assert "ningún" in main._reinicio(bd, AHORA, CONFIG, True)


def test_las_recomendaciones_de_antes_del_reinicio_no_se_reevaluan(bd, monkeypatch):
    from core import evaluacion

    corte = AHORA - timedelta(days=3)
    recs = [
        {"id": 1, "fecha_corte": corte, "fecha": corte.date(), "jugador_id": None},
        {"id": 2, "fecha_corte": AHORA, "fecha": AHORA.date(), "jugador_id": None},
    ]
    monkeypatch.setattr(bd, "recomendaciones_desde", lambda desde: recs)
    vistas = []
    monkeypatch.setattr(evaluacion, "evaluar", lambda r, d, a: vistas.extend(r) or [])
    bd.anotar_epoca(AHORA - timedelta(days=1), "detectada", AHORA)
    evaluacion.evaluar_recomendaciones(bd, AHORA)
    assert [r["id"] for r in vistas] == [2]


def test_config_antigua_con_reinicio_jornada():
    from core.config import actualizar_config

    assert actualizar_config({"liga": {"reinicio_jornada": 16}}) == {
        "liga": {"fin_ciclo": 15}
    }
    assert actualizar_config({"liga": {"reinicio_jornada": None}}) == {
        "liga": {"fin_ciclo": None}
    }
    propia = {"liga": {"reinicio_jornada": 16, "fin_ciclo": 14}}
    assert actualizar_config(propia) == {"liga": {"fin_ciclo": 14}}
