import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from core.api_client import _parsear_clasificacion, _parsear_mercado, _parsear_plantilla
from core.models import EventoLiga, JugadorCatalogo, OfertaRecibida, Saldo, Traspaso
from logic.features import cargar_situacion, proxima_jornada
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
    assert s.distancia_cabeza == 10
    assert s.datos_leidos_en == T0


def test_lee_la_liga_y_los_rivales(liga):
    bd, plantilla = liga
    ids = [j.jugador_id for j in plantilla.jugadores]
    bd.guardar_jugadores(
        [JugadorCatalogo(ids[0], "A", "DEL", 1, 1, 1, 0, 0.0, None, None, None)], LEIDO
    )
    bd.guardar_plantilla(
        dataclasses.replace(plantilla, manager_id=900005, saldo=None),
        T0,
        proteccion_dias=1,
    )
    compra = Traspaso(7, "X", None, 900005, 1_500_000, "normal", 0)
    antes = T0 - timedelta(days=1)
    despues = T1 + timedelta(days=1)
    bd.guardar_eventos(
        [
            EventoLiga(1, "transfer", antes, antes, traspasos=(compra,)),
            EventoLiga(2, "transfer", despues, despues, traspasos=(compra,)),
        ]
    )
    s = cargar_situacion(bd, T1)
    assert [m["id"] for m in s.liga.managers] == [900005, 900008]
    assert [(e["evento_id"], e["tipo"]) for e in s.liga.eventos] == [(1, "compra")]
    assert s.liga.resultados == ()
    assert s.liga.plantillas_rivales == {900005: ("DEL",)}
    assert s.liga.puntos == {900005: 574, 900008: 564}


def test_lee_las_ofertas_pendientes_y_los_jugadores_de_los_rivales(liga):
    bd, plantilla = liga
    mia = OfertaRecibida(7, plantilla.jugadores[0].jugador_id, 900005, 5_000_000,
                         "normal", 0, (3,), "pending", False, None)  # fmt: skip
    bd.guardar_ofertas_recibidas([mia], T0)
    bd.guardar_plantilla(
        dataclasses.replace(plantilla, manager_id=900005, saldo=None),
        T0,
        proteccion_dias=1,
    )
    s = cargar_situacion(bd, T1)
    (oferta,) = s.ofertas_recibidas
    assert (oferta["oferta_id"], oferta["importe"], oferta["trueque"]) == (
        7,
        5_000_000,
        (3,),
    )
    assert cargar_situacion(bd, T0 - timedelta(hours=1)).ofertas_recibidas == ()
    jugadores = s.liga.jugadores_rivales[900005]
    assert {j["jugador_id"] for j in jugadores} == {
        j.jugador_id for j in plantilla.jugadores
    }
    primero = plantilla.jugadores[0]
    protegido = next(
        j["protegido_hasta"] for j in jugadores if j["jugador_id"] == primero.jugador_id
    )
    assert protegido == primero.fecha_compra + timedelta(days=1)


def test_lee_mis_clausulas_y_las_de_los_rivales(liga):
    bd, plantilla = liga
    bd.guardar_plantilla(
        dataclasses.replace(plantilla, manager_id=900005, saldo=None),
        T0,
        proteccion_dias=1,
    )
    s = cargar_situacion(bd, T1)
    por_id = {j.jugador_id: j for j in plantilla.jugadores}
    assert {d["jugador_id"] for d in s.mis_clausulas} == set(por_id)
    for d in s.mis_clausulas:
        j = por_id[d["jugador_id"]]
        assert (d["clausula"], d["clausula_floor"], d["clausula_paso"]) == (
            j.clausula,
            j.clausula_floor,
            j.clausula_paso,
        )
        assert d["escudo"] is False
        assert d["protegido_hasta"] == j.fecha_compra + timedelta(days=1)
    for d in s.liga.jugadores_rivales[900005]:
        assert d["clausula"] == por_id[d["jugador_id"]].clausula
        assert d["clausula_floor"] == por_id[d["jugador_id"]].clausula_floor
    assert cargar_situacion(bd, T0 - timedelta(hours=1)).mis_clausulas == ()


def test_la_proxima_jornada_es_la_primera_que_no_ha_acabado(liga):
    bd, _ = liga
    # El 27-oct a las 08:10 UTC la jornada 9 (27-29 oct) es la primera sin acabar.
    s = cargar_situacion(bd, T1)
    assert (s.proxima_jornada.jornada_id, s.proxima_jornada.numero) == (109, 9)
    assert s.proxima_jornada.inicio == inicio(9)


def _jornada(jid, numero, inicio, fin):
    return {"jornada_id": jid, "numero": numero, "inicio": inicio, "fin": fin}


def d(mes, dia):
    return datetime(2026, mes, dia, 19, tzinfo=UTC)


def test_un_partido_aplazado_no_deja_viva_una_jornada_vieja():
    # Como la 8 de verdad: empezó el 9-oct y acaba el 9-dic por un aplazado.
    jornadas = [
        _jornada(4049, 8, d(10, 9), d(12, 9)),
        _jornada(4052, 11, d(10, 30), d(11, 2)),
        _jornada(4053, 12, d(11, 6), d(11, 8)),
        _jornada(4054, 13, d(11, 20), d(11, 23)),
    ]
    # Entre jornadas, la siguiente en empezar.
    assert proxima_jornada(jornadas, d(11, 5))["numero"] == 12
    # Con la 12 en juego, la 12.
    assert proxima_jornada(jornadas, d(11, 7))["numero"] == 12
    # Acabada la 12, la 13 (aunque la 8 siga "abierta").
    assert proxima_jornada(jornadas, d(11, 10))["numero"] == 13
    # La 8 mientras era la última empezada y no había acabado.
    assert proxima_jornada(jornadas, d(10, 10))["numero"] == 8


def test_la_ultima_empezada_sin_fin_conocido_sigue_en_juego():
    jornadas = [
        _jornada(4049, 8, d(10, 9), d(12, 9)),
        _jornada(4053, 12, d(11, 6), None),
        _jornada(4054, 13, d(11, 20), d(11, 23)),
    ]
    assert proxima_jornada(jornadas, d(11, 7))["numero"] == 12


def test_acabada_la_ultima_no_vuelve_la_del_aplazado():
    jornadas = [
        _jornada(4049, 8, d(10, 9), d(12, 9)),
        _jornada(4053, 12, d(11, 6), d(11, 8)),
    ]
    assert proxima_jornada(jornadas, d(11, 10)) is None


def test_la_siguiente_sin_fecha_de_inicio_todavia_cuenta():
    jornadas = [
        _jornada(4049, 8, d(10, 9), d(12, 9)),
        _jornada(4053, 12, d(11, 6), d(11, 8)),
        _jornada(4054, 13, None, None),
    ]
    assert proxima_jornada(jornadas, d(11, 10))["numero"] == 13


def test_los_inicios_de_jornada_son_solo_los_que_no_han_empezado(liga):
    bd, _ = liga
    s = cargar_situacion(bd, T1)
    assert s.inicios_jornadas == tuple(sorted(s.inicios_jornadas))
    assert all(i > T1 for i in s.inicios_jornadas)


def test_sin_jornadas_no_hay_proxima():
    assert proxima_jornada([], datetime(2026, 11, 6, tzinfo=UTC)) is None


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


def _puntos(bd, yo, rival, cuando):
    tabla = _parsear_clasificacion(texto("clasificacion.html"))
    bd.guardar_clasificacion(
        [
            dataclasses.replace(m, puntos=yo if m.manager_id == YO else rival)
            for m in tabla
        ],
        YO,
        cuando,
    )


def test_de_lider_la_distancia_es_mi_ventaja(liga):
    bd, _ = liga
    _puntos(bd, 700, 580, T0 + timedelta(minutes=5))
    assert cargar_situacion(bd, T1).distancia_cabeza == -120


def test_a_media_jornada_cuenta_la_distancia_de_antes_de_empezar(liga):
    bd, _ = liga
    empieza = min(cargar_situacion(bd, T1).inicios_jornadas)
    _puntos(bd, 600, 595, empieza - timedelta(hours=3))
    _puntos(bd, 640, 600, empieza + timedelta(days=1))  # los míos ya han jugado
    durante = cargar_situacion(bd, empieza + timedelta(days=1, hours=1))
    assert durante.proxima_jornada.inicio == empieza
    assert durante.distancia_cabeza == -5
    assert durante.mis_puntos == 640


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
    assert s.mis_clausulas == ()
    assert s.mis_puntos is None
    assert s.puntos_lider is None
    assert s.distancia_cabeza is None
    assert s.proxima_jornada is None
    assert s.datos_leidos_en is None
    assert s.liga.managers == ()
    assert s.liga.eventos == ()
    assert s.liga.puntos == {}


def test_un_partido_adelantado_no_se_cuela_y_la_15_si_llega():
    # Como la temporada de verdad: la 23 tiene un partido adelantado al 2-dic (y
    # acaba en febrero) y la 15-16 tienen fechas provisionales (inicio = fin).
    jornadas = [
        _jornada(4056, 14, d(11, 27), d(11, 30)),
        _jornada(4057, 15, d(12, 6), d(12, 6)),
        _jornada(4058, 16, d(12, 13), d(12, 13)),
        _jornada(4064, 22, datetime(2027, 1, 30, 19, tzinfo=UTC), None),
        _jornada(4065, 23, d(12, 2), datetime(2027, 2, 7, 19, tzinfo=UTC)),
        _jornada(4066, 24, datetime(2027, 2, 13, 19, tzinfo=UTC), None),
    ]
    # Antes salía la 23 del 30-nov al 6-dic y luego la 16: la 15 nunca.
    assert proxima_jornada(jornadas, d(12, 1))["numero"] == 15
    assert proxima_jornada(jornadas, d(12, 3))["numero"] == 15
    # La 15, con fechas provisionales, dura un fin de semana normal.
    assert proxima_jornada(jornadas, d(12, 7))["numero"] == 15
    assert proxima_jornada(jornadas, d(12, 10))["numero"] == 16


def test_fechas_efectivas_de_aplazados_adelantados_y_provisionales():
    from logic.features import fechas_efectivas

    jornadas = [
        _jornada(1, 7, d(10, 2), d(10, 5)),
        _jornada(2, 8, d(10, 9), d(12, 9)),  # aplazado: el suelto es el del final
        _jornada(3, 9, d(10, 16), d(10, 19)),
        _jornada(4, 22, datetime(2027, 1, 30, 19, tzinfo=UTC), None),
        _jornada(5, 23, d(12, 2), datetime(2027, 2, 7, 19, tzinfo=UTC)),
        _jornada(6, 15, d(12, 6), d(12, 6)),  # provisional
    ]
    ef = fechas_efectivas(jornadas)
    assert ef[2] == (d(10, 9), d(10, 9) + timedelta(days=3))
    assert ef[5][0] == datetime(2027, 2, 4, 19, tzinfo=UTC)  # el grueso, en febrero
    assert ef[6] == (d(12, 6), d(12, 6) + timedelta(days=3))
    assert ef[1] == (d(10, 2), d(10, 5))  # una normal, igual


def test_aplazado_seguido_de_adelantado_y_la_situacion_usa_el_inicio_efectivo():
    from logic.features import fechas_efectivas

    # La 15 tiene un aplazado (acaba en enero) y la 16 un adelantado (empieza antes
    # que la 15): la 15 no debe tomarse por adelantada.
    jornadas = [
        _jornada(14, 14, d(12, 6), d(12, 8)),
        _jornada(15, 15, d(12, 13), datetime(2027, 1, 20, 19, tzinfo=UTC)),
        _jornada(16, 16, d(12, 10), datetime(2027, 1, 10, 19, tzinfo=UTC)),
        _jornada(17, 17, datetime(2027, 1, 7, 19, tzinfo=UTC), None),
    ]
    ef = fechas_efectivas(jornadas)
    assert ef[15][0] == d(12, 13)
    assert proxima_jornada(jornadas, d(12, 11))["numero"] == 15
