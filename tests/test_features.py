import ast
import dataclasses
import statistics
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from core.database import BaseDatos
from logic import features
from logic.features import (
    DatosMotor,
    Features,
    FeaturesJugador,
    MediaPosicion,
    PartidoFuturo,
    calcular_features,
    cargar_datos,
    factor_local,
    fuerza_rivales,
    medias_por_posicion,
)
from tests.builders import CONFIG, CORTE, fin, inicio, poblar


def _calcular(bd: BaseDatos, corte: datetime = CORTE) -> Features:
    return calcular_features(cargar_datos(bd, corte), CONFIG, corte)


@pytest.fixture
def f(bd) -> Features:
    poblar(bd)
    return _calcular(bd)


@pytest.fixture
def a(f) -> FeaturesJugador:
    return f.jugadores[1]


# --- Rendimiento -----------------------------------------------------------------


def test_rendimiento_calculado_a_mano(a):
    # Puntos por jornada del equipo: [4, 0, 6, 2, 8, 10, 6] (la 2 no jugó).
    assert (a.jornadas_equipo, a.partidos, a.titularidades) == (7, 6, 5)
    assert a.media_jornada == pytest.approx(36 / 7)
    assert a.media_partido == pytest.approx(6.0)
    assert a.media_ult_n == pytest.approx({3: 8.0, 5: 6.4})
    # EWMA con α = 0,5: 4, 2, 4, 3, 5,5, 7,75, 6,875.
    assert a.ewma == pytest.approx(6.875)
    assert a.desviacion == pytest.approx(8**0.5)  # jugados [4, 6, 2, 8, 10, 6]
    assert a.tendencia == pytest.approx(0.8)  # últimas 5: [6, 2, 8, 10, 6]
    assert a.puntos_ultima == 6


def test_rol_y_minutos(a):
    assert a.pct_jugo_ult == pytest.approx(1.0)  # jornadas 3 a 7
    assert a.pct_titular_ult == pytest.approx(0.8)  # titular salvo la 4
    assert a.minutos_media_ult == pytest.approx(74.0)  # 80, 20, 90, 90, 90
    assert a.pct_minutos_ult == pytest.approx(74 / 90)
    assert a.puntos_por_90 == pytest.approx(36 / 460 * 90)
    assert a.jornadas_desde_lesion == 5  # lesionado en la 2; terminadas 3 a 7
    assert a.jornadas_lesionado == 1  # solo la jornada 2


def test_nota_local_visitante_y_estadisticas_por_90(a):
    assert a.nota_media == pytest.approx(44.5 / 6)
    assert a.nota_ult == pytest.approx(37.5 / 5)  # últimas 5 jornadas jugadas
    assert a.media_local == pytest.approx(16 / 3)  # jornadas 1, 4, 6
    assert a.media_visitante == pytest.approx(20 / 3)  # jornadas 3, 5, 7
    # La 4 no trae keyPass (cuenta 0); saves no aparece nunca.
    assert a.estadisticas_por_90 == pytest.approx(
        {"keyPass": 10 / 460 * 90, "saves": 0}
    )


def test_valor_deltas_racha_y_extremos(a):
    assert a.valor == 2_800_000
    assert (a.delta_1d, a.delta_3d, a.delta_7d) == (100_000, 400_000, 800_000)
    assert a.delta_pct_1d == pytest.approx(100 / 2700)
    assert a.delta_pct_3d == pytest.approx(1 / 6)
    assert a.delta_pct_7d == pytest.approx(0.4)
    assert a.racha == 3  # sube los días 16, 17 y 18; el 15 estuvo igual
    # Variaciones de los últimos 3 días (16, 17 y 18).
    assert a.volatilidad == pytest.approx(
        statistics.stdev([2.6 / 2.4 - 1, 2.7 / 2.6 - 1, 2.8 / 2.7 - 1])
    )
    assert a.valor_max_365 == 3_500_000  # el de 2025 queda fuera de la ventana
    assert a.valor_min_365 == 2_000_000
    assert a.dist_max == pytest.approx(0.2)
    assert a.puntos_por_millon == pytest.approx(36 / 7 / 2.8)
    assert a.valor_inicio_ultima == 3_500_000


def test_racha_bajando_y_cortada_por_un_dia_sin_dato():
    def serie(valores: dict[int, int]):
        return features._valor([(date(2026, 10, d), v) for d, v in valores.items()], 14)

    assert serie({14: 30, 15: 20, 16: 10, 17: 11, 18: 9})["racha"] == -1
    assert serie({13: 10, 14: 20, 15: 30, 16: 25, 17: 20, 18: 10})["racha"] == -3
    # Falta el día 17: no hay variación diaria el 18 y la racha es 0.
    assert serie({15: 10, 16: 20, 18: 30})["racha"] == 0
    assert serie({18: 30}) == pytest.approx(
        {"valor": 30, "racha": 0, "volatilidad": None, "valor_max_365": 30,
         "valor_min_365": 30, "dist_max": 0.0}
    )  # fmt: skip


def test_calendario_proximos(f, a):
    # Horizonte 4: jornadas 8 a 11. Solo se sabe quién es local en la próxima.
    assert [p.numero for p in a.proximos] == [8, 9, 10, 11]
    assert a.proximos[0] == PartidoFuturo(108, 8, 28, True, inicio(8))
    assert a.proximos[1].local is None
    assert [p.rival_id for p in a.proximos] == [28, 29, 30, 31]


def test_externos_toman_el_ultimo_dia_y_descartan_los_no_emparejados(f, a, bd):
    assert (a.estado_externo, a.prob_disponible_externa) == ("duda", 0.5)
    assert a.vuelta_externa == "2 semanas"
    assert (a.rol_alineacion, a.prob_titular_externa) == ("titular", 0.9)
    assert f.fecha_datos_externos == date(2026, 10, 17)
    # El jugador "x" de la fuente no está emparejado: no hay fila ni jugador.
    assert [e["jugador_id"] for e in bd.estados_externos_en(CORTE)] == [1]
    assert [e["jugador_id"] for e in bd.alineaciones_externas_en(CORTE)] == [1, 3]


def test_jugador_con_pocos_datos(f):
    c = f.jugadores[3]
    assert (c.jornadas_equipo, c.partidos, c.titularidades) == (2, 1, 0)
    assert c.media_jornada == 2.5
    assert c.media_partido == 5.0
    assert c.ewma == pytest.approx(2.5)
    assert c.desviacion is None  # un solo partido
    assert c.tendencia is None  # menos de 3 jornadas
    assert c.minutos_media_ult == pytest.approx(22.5)  # 0 y 45
    assert c.puntos_por_90 is None  # menos de 90 minutos
    assert c.estadisticas_por_90 == {}
    assert c.nota_media == 6.0
    assert (c.estado_externo, c.rol_alineacion, c.prob_titular_externa) == (
        None,
        "suplente",
        0.2,
    )
    assert c.valor is None
    assert c.puntos_por_millon is None


def test_jugador_sin_ningun_dato_no_falla(f):
    assert f.jugadores[2] == FeaturesJugador(2, "Portero B", "POR", 11)


def test_sin_datos_externos_la_fecha_es_none(bd):
    poblar(bd)
    assert _calcular(bd, datetime(2026, 10, 5, tzinfo=UTC)).fecha_datos_externos is None
    with BaseDatos(":memory:") as vacio:
        resultado = _calcular(vacio)
    assert resultado.jugadores == {}
    assert resultado.fecha_datos_externos is None


def test_ultima_jornada_fin(bd):
    poblar(bd)
    assert _calcular(bd).ultima_jornada_fin == fin(7)
    assert _calcular(bd).ultima_jornada_id == 107
    assert _calcular(bd, datetime(2026, 9, 1, tzinfo=UTC)).ultima_jornada_fin is None


def test_la_ultima_jornada_no_es_una_vieja_con_un_aplazado():
    def jornada(numero, desde, hasta):
        return {"jornada_id": 100 + numero, "numero": numero,
                "inicio": datetime(2026, *desde, 19, tzinfo=UTC),
                "fin": datetime(2026, *hasta, 20, tzinfo=UTC)}  # fmt: skip

    jornadas = [
        jornada(8, (10, 9), (12, 9)),  # su aplazado se juega después de la 15
        jornada(15, (12, 4), (12, 7)),
        jornada(16, (12, 11), (12, 14)),
    ]
    corte = datetime(2026, 12, 10, 8, tzinfo=UTC)
    f = calcular_features(DatosMotor(jornadas=jornadas), CONFIG, corte)
    assert (f.ultima_jornada_id, f.ultima_jornada_fin.day) == (115, 7)


def test_la_ultima_jornada_es_de_esta_temporada():
    def jornada(jid, numero, inicio):
        fin = inicio + timedelta(days=3)
        return {"jornada_id": jid, "numero": numero, "inicio": inicio, "fin": fin}

    jornadas = [
        jornada(138, 38, datetime(2027, 5, 22, tzinfo=UTC)),
        jornada(201, 1, datetime(2027, 8, 14, tzinfo=UTC)),
    ]
    corte = datetime(2027, 8, 18, tzinfo=UTC)
    f = calcular_features(DatosMotor(jornadas=jornadas), CONFIG, corte)
    assert f.ultima_jornada_id == 201


# --- No mirar al futuro ----------------------------------------------------------


def test_datos_posteriores_al_corte_no_cambian_nada(bd):
    poblar(bd)
    antes = _calcular(bd)
    with BaseDatos(":memory:") as con_futuro:
        poblar(con_futuro, con_futuro=True)
        despues = _calcular(con_futuro)
        # Sanity: los datos añadidos existen y sí cambian el resultado más tarde.
        tarde = _calcular(con_futuro, CORTE + timedelta(days=7))
        assert tarde.jugadores[1].partidos == 7
        assert tarde.jugadores[1].valor == 9_000_000
        assert tarde.fecha_datos_externos == date(2026, 10, 19)
    assert despues == antes


def _sin_externos(f: Features) -> Features:
    anulados = {
        j: dataclasses.replace(
            fj,
            estado_externo=None,
            prob_disponible_externa=None,
            vuelta_externa=None,
            rol_alineacion=None,
            prob_titular_externa=None,
        )
        for j, fj in f.jugadores.items()
    }
    return dataclasses.replace(f, jugadores=anulados, fecha_datos_externos=None)


def test_calcular_filtra_aunque_los_datos_traigan_el_futuro(bd):
    poblar(bd, con_futuro=True)
    datos_tarde = cargar_datos(bd, CORTE + timedelta(days=7))
    filtrado = calcular_features(datos_tarde, CONFIG, CORTE)
    with BaseDatos(":memory:") as limpia:
        poblar(limpia)
        esperado = _calcular(limpia)
    assert filtrado == _sin_externos(esperado)


# --- Contexto ---------------------------------------------------------------------


def test_medias_por_posicion_en_la_mini_liga(f):
    assert f.medias_posicion == {
        "DEL": MediaPosicion(
            media=6.0, desviacion=pytest.approx(8**0.5), jugadores=1, partidos=6
        )
    }  # el MED tiene un solo partido y el POR ninguno


def _fila(jugador, jugo, puntos, rival=50, local=None):
    return {
        "jugador_id": jugador,
        "jugo": jugo,
        "puntos": puntos,
        "rival_id": rival,
        "local": local,
    }


def _jugadores(**posiciones):
    return [{"jugador_id": int(k[1:]), "posicion": p} for k, p in posiciones.items()]


def test_medias_por_posicion_agrupa_y_exige_minimo_de_partidos():
    jugadores = _jugadores(j1="DEL", j2="DEL", j3="DEL", j4="POR")
    puntos = [_fila(1, True, p) for p in (2, 4, 6)]
    puntos += [_fila(2, True, p) for p in (8, 10, 12)]
    puntos += [_fila(3, True, 100), _fila(4, True, 1), _fila(4, True, 1)]
    puntos += [_fila(1, False, None)]  # no jugó: no es un partido
    medias = medias_por_posicion(puntos, jugadores, 3)
    assert medias == {
        "DEL": MediaPosicion(
            media=7.0, desviacion=pytest.approx(14**0.5), jugadores=2, partidos=6
        )
    }


def test_fuerza_rivales_suaviza_hacia_la_media_de_la_posicion():
    jugadores = _jugadores(j1="DEL", j2="POR")
    medias = {"DEL": MediaPosicion(7.0, 1.0, 5, 50)}
    puntos = [_fila(1, True, 7, rival=50)] * 2  # justo la media
    puntos += [_fila(1, True, 14, rival=51)] * 2  # pocos partidos
    puntos += [_fila(1, True, 14, rival=52)] * 100  # muchos partidos
    puntos += [_fila(1, False, None, rival=53)]  # no jugó
    puntos += [_fila(2, True, 9, rival=50)]  # posición sin media
    fuerza = fuerza_rivales(puntos, jugadores, medias, 20)
    assert fuerza == pytest.approx(
        {
            (50, "DEL"): 1.0,
            (51, "DEL"): (28 + 20 * 7) / 22 / 7,  # 1,0909: casi un rival medio
            (52, "DEL"): (1400 + 20 * 7) / 120 / 7,  # 1,8333: ya manda el dato
        }
    )


def test_factor_local_por_posicion():
    jugadores = _jugadores(j1="DEL", j2="POR", j3="MED")
    est = [
        _fila(1, True, 10, local=True),
        _fila(1, True, 6, local=True),
        _fila(1, True, 4, local=False),
        _fila(1, True, 4, local=False),
        _fila(2, True, 3, local=False),  # portero sin partidos en casa
        _fila(3, True, None, local=True),  # sin puntos: no cuenta
    ]
    assert factor_local(est, jugadores) == pytest.approx({"DEL": 8 / 6, "POR": 1.0})
    assert factor_local([], jugadores) == {}
    # Con un puñado de partidos, casi nada; con muchos, lo que digan.
    assert factor_local(est, jugadores, 100)["DEL"] == pytest.approx(1, abs=0.01)
    assert factor_local(est * 1000, jugadores, 100)["DEL"] == pytest.approx(
        8 / 6, abs=0.02
    )


def test_fuerza_y_factor_local_en_la_mini_liga(f):
    # Jornada 1 (rival 21): 4 puntos del DEL, media de la posición 6.
    assert f.fuerza_rival[(21, "DEL")] == pytest.approx((4 + 20 * 6) / 21 / 6)
    assert (22, "DEL") not in f.fuerza_rival  # la jornada 2 no jugó
    assert (27, "MED") not in f.fuerza_rival  # el MED no tiene media de posición
    assert f.factor_local["DEL"] == pytest.approx((16 / 3) / 6)
    assert f.factor_local["MED"] == 1.0


# --- Estructura -------------------------------------------------------------------


def test_features_no_importa_red_ni_cliente_api():
    fuente = Path(features.__file__).read_text(encoding="utf-8")
    importados = set()
    for nodo in ast.walk(ast.parse(fuente)):
        if isinstance(nodo, ast.Import):
            importados |= {n.name for n in nodo.names}
        elif isinstance(nodo, ast.ImportFrom):
            importados.add(nodo.module)
    assert not {m for m in importados if m.startswith(("requests", "core.api_client"))}
    assert "datetime.now" not in fuente.replace(" ", "")


def test_datos_motor_se_puede_montar_a_mano():
    datos = DatosMotor(
        jugadores=[
            {"jugador_id": 9, "nombre": "X", "posicion": "DEF", "equipo_id": 1},
        ]
    )
    resultado = calcular_features(datos, CONFIG, CORTE)
    assert resultado.jugadores[9] == FeaturesJugador(9, "X", "DEF", 1)


def test_una_jornada_vieja_con_un_aplazado_no_es_el_proximo_partido():
    # La 5 tiene un partido aplazado a dentro de un mes: sigue "abierta", pero el
    # próximo partido es el de la 8 (antes se colaba la 5 y el once usaba su rival).
    import dataclasses

    from tests.builders import CORTE, mini_liga
    from tests.builders import inicio as ini

    datos = mini_liga()
    jornadas = [
        {**j, "fin": ini(12)} if j["numero"] == 5 else j for j in datos.jornadas
    ]
    calendario = [
        *datos.calendario,
        {
            "jornada_id": 105,
            "equipo_id": 10,
            "rival_id": 99,
            "inicio": ini(5),
            "local": False,
        },
    ]
    datos = dataclasses.replace(datos, jornadas=jornadas, calendario=calendario)
    f = calcular_features(datos, CONFIG, CORTE)
    j = next(iter(f.jugadores.values()))
    assert [p.numero for p in j.proximos] == [8, 9, 10, 11]


def test_los_puntos_tras_el_fin_del_ciclo_no_cuentan():
    from copy import deepcopy

    from logic import availability, expected_points
    from tests.builders import CONFIG_MOTOR, CORTE, mini_liga

    config = deepcopy(CONFIG_MOTOR)
    f = calcular_features(mini_liga(), config, CORTE)
    j = next(iter(f.jugadores.values()))
    disp = availability.predecir(j, f, config)
    con_todo = expected_points.predecir(j, disp, f, config)
    config["liga"]["fin_ciclo"] = 9  # la 10 y la 11 son de después de un reinicio
    cortado = expected_points.predecir(j, disp, f, config)
    assert len(con_todo.ep_jornadas) == 4
    assert [x.numero for x in cortado.ep_jornadas] == [8, 9]


def test_con_la_jornada_empezada_las_compras_no_cuentan_sus_puntos():
    from datetime import timedelta as td

    from logic.valuation import jornadas_que_cuentan
    from tests.builders import CONFIG_MOTOR, mini_liga
    from tests.builders import inicio as ini

    antes = calcular_features(mini_liga(), CONFIG_MOTOR, ini(8) - td(hours=1))
    durante = calcular_features(mini_liga(), CONFIG_MOTOR, ini(8) + td(hours=1))
    assert not antes.jornada_en_curso and durante.jornada_en_curso
    assert jornadas_que_cuentan(antes, CONFIG_MOTOR) is None
    assert list(jornadas_que_cuentan(durante, CONFIG_MOTOR)) == [1, 2, 3]
