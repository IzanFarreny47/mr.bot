"""Una jornada con partidos sueltos (la 23: cuatro equipos la jugaron en diciembre y
los demás en febrero): lo ya jugado no puede dar puntos ni dinero otra vez."""

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from core.models import PuntosJornada
from logic.expected_points import predecir
from logic.features import (
    PartidoFuturo,
    _minutos,
    calcular_features,
    cargar_datos,
    completar_locales,
)
from logic.recommender import ejecutar_motor
from logic.valuation import (
    PerfilJugador,
    candidatos_jornada,
    mejor_once,
    perfil_jugador,
)
from tests.builders import (
    CONFIG_MODELOS,
    CONFIG_MOTOR,
    CORTE,
    _ficha,
    contexto,
    disponibilidad,
    features_jugador,
    mini_liga,
    situacion_motor,
)

DICIEMBRE = datetime(2026, 12, 2, 19, tzinfo=UTC)
FEBRERO = datetime(2027, 2, 8, 19, tzinfo=UTC)
HOY = datetime(2026, 12, 24, 9, tzinfo=UTC)
CFG_MINUTOS = {"minutos_titular": 82, "minutos_suplente": 22}


def _jornada(numero, inicio, fin, puntos=None, rival=2):
    return PuntosJornada(
        jornada_id=4000 + numero,
        numero=numero,
        puntos=puntos,
        equipo_jugo=puntos is not None,
        titular=puntos is not None,
        rival_id=rival,
        inicio=inicio,
        fin=fin,
    )


def _guardar(bd, jid, equipo, rival, puntos_23, leido=HOY):
    enero = datetime(2027, 1, 30, 19, tzinfo=UTC)
    jornadas = [
        _jornada(22, enero, enero + timedelta(days=3), rival=rival + 10),
        _jornada(23, DICIEMBRE, FEBRERO, puntos_23, rival),
        _jornada(24, FEBRERO + timedelta(days=6), FEBRERO + timedelta(days=9)),
    ]
    ficha = dataclasses.replace(
        _ficha(jid, f"J{jid}", "DEL", jornadas), equipo_id=equipo
    )
    bd.guardar_ficha(ficha, leido)


def test_solo_estan_jugados_los_partidos_de_quien_ya_tiene_puntos(bd):
    _guardar(bd, 1, 1, 2, 8)  # el 1 y el 2 ya jugaron entre ellos
    _guardar(bd, 3, 3, 4, None)
    assert set(bd.partidos_jugados_antes(HOY)) == {(4023, 1), (4023, 2)}
    assert bd.partidos_jugados_antes(DICIEMBRE) == {}  # entonces aún no se sabía
    assert cargar_datos(bd, HOY).adelantados == {(4023, 1), (4023, 2)}


def test_lo_jugado_con_su_jornada_en_marcha_no_es_un_adelanto(bd):
    """El viernes de la jornada 23 de verdad, los del partido del viernes no son
    "adelantados": el motor sigue decidiendo para la jornada entera."""
    sabado = FEBRERO - timedelta(days=1)
    _guardar(bd, 3, 3, 4, 5, leido=sabado)
    assert cargar_datos(bd, sabado).adelantados == set()


def test_el_partido_jugado_da_cero_y_no_descoloca_las_siguientes():
    datos = mini_liga()
    datos.adelantados = {(109, 10)}  # la segunda del horizonte (8, 9, 10, 11)
    f = calcular_features(datos, CONFIG_MOTOR, CORTE)
    j = f.jugadores[13]
    assert [(p.numero, p.jugado) for p in j.proximos] == [
        (8, False),
        (9, True),
        (10, False),
        (11, False),
    ]
    p = predecir(j, disponibilidad(13), f, CONFIG_MOTOR)
    assert [e.ep > 0 for e in p.ep_jornadas] == [True, False, True, True]


def test_si_ya_jugo_la_proxima_no_entra_en_el_once_y_se_avisa():
    datos = mini_liga()
    datos.adelantados = {(108, 10)}
    r = ejecutar_motor(datos, None, situacion_motor(), CONFIG_MOTOR, CORTE)
    assert any("ya jugó su partido" in a for a in r.alertas)
    assert r.once is None or r.once.ep_total == 0


def test_lo_que_se_cobro_en_diciembre_cuenta_desde_diciembre(bd):
    _guardar(bd, 1, 1, 2, 8)
    with bd._con:
        bd._con.execute(
            "INSERT INTO resultados_jornada VALUES (4023, 900001, 1, 30, 1000, 0, 7)"
        )
    (cobro,) = bd.resultados_jornada_hasta(HOY)
    assert (cobro["cobro"], cobro["fin"]) == (7, DICIEMBRE + timedelta(days=4))
    assert bd.resultados_jornada_hasta(DICIEMBRE + timedelta(days=3)) == []


def test_explica_que_ya_jugo():
    j = features_jugador(proximos=(PartidoFuturo(1, 8, 2, True, None, jugado=True),))
    p = predecir(j, disponibilidad(1), contexto([j]), CONFIG_MODELOS)
    assert (p.ep_proxima, p.p20, p.p80) == (0.0, 0.0, 0.0)
    assert any("ya se jugó" in f.descripcion for f in p.factores)
    assert not any("Probabilidad de jugar" in f.descripcion for f in p.factores)


def test_el_capitan_x3_deja_de_serlo_cuando_su_valor_pasa_de_5m():
    def jugador(jid, posicion, **extra):
        return PerfilJugador(
            jid, posicion, 4_900_000, 0, 1.0, 1.0, (4.0,) * 4, 4_900_000, **extra
        )

    plantilla = [jugador(1, "POR")]
    plantilla += [jugador(2 + i, "DEF") for i in range(4)]
    plantilla += [jugador(6 + i, "MED") for i in range(4)]
    plantilla += [jugador(10, "DEL")]
    sube = dataclasses.replace(
        jugador(11, "DEL"), eps=(6.0,) * 4, valores_despues=(5_200_000, 5_600_000)
    )
    config = CONFIG_MODELOS
    assert mejor_once([*plantilla, sube], 0, config).multiplicador == 3
    c = {k: candidatos_jornada([sube], k)[0].valor_inicio for k in range(4)}
    assert c == {0: 4_900_000, 1: 5_200_000, 2: 5_600_000, 3: 5_600_000}
    # Con él a ×2 (6 × 2) compensa más otro a ×3 (4 × 3 + 6 − 4 = lo mismo o más).
    despues = mejor_once([*plantilla, sube], 1, config)
    assert (despues.capitan_id == 11) == (despues.multiplicador == 2)


def test_el_perfil_sabe_que_jornadas_ya_jugo():
    j = features_jugador(
        proximos=(
            PartidoFuturo(1, 8, 2, True, None),
            PartidoFuturo(2, 9, 3, None, None, jugado=True),
        )
    )
    pts = predecir(j, disponibilidad(1), contexto([j]), CONFIG_MODELOS)
    valor = type("V", (), {"valor": 5_000_000, "delta_7d": 0})()
    p = perfil_jugador(j, disponibilidad(1), pts, valor, 5_000_000)
    assert p.p_en(0) > 0 and p.p_en(1) == 0
    assert candidatos_jornada([p], 1)[0].p_juega == 0


def test_la_segunda_vuelta_se_juega_en_el_campo_contrario():
    def fila(jornada, equipo, rival, local=None):
        return {
            "jornada_id": jornada,
            "equipo_id": equipo,
            "rival_id": rival,
            "inicio": None,
            "local": local,
        }

    calendario = [
        fila(1, 10, 20), fila(1, 20, 10),  # ida, sin local: se sabe por estadísticas
        fila(2, 10, 30, True), fila(2, 30, 10, False),
        fila(21, 10, 20), fila(21, 20, 10),
        fila(22, 10, 30), fila(22, 30, 10),
        fila(23, 10, 40), fila(23, 40, 10),  # la ida aún no se ha jugado
    ]  # fmt: skip
    estadisticas = [{"jornada_id": 1, "rival_id": 20, "local": True}]
    locales = {
        (c["jornada_id"], c["equipo_id"]): c["local"]
        for c in completar_locales(calendario, estadisticas)
    }
    assert locales == {
        (1, 10): True, (1, 20): False, (2, 10): True, (2, 30): False,
        (21, 10): False, (21, 20): True, (22, 10): False, (22, 30): True,
        (23, 10): None, (23, 40): None,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("con_datos", "esperado"),
    [({1}, (90 + 82 + 0 + 22) / 4), (set(), None)],
)
def test_un_partido_sin_estadistica_cuenta_los_minutos_tipicos(con_datos, esperado):
    filas = [
        {"jornada_id": 1, "jugo": True, "titular": True},
        {"jornada_id": 2, "jugo": True, "titular": True},
        {"jornada_id": 3, "jugo": False, "titular": False},
        {"jornada_id": 4, "jugo": True, "titular": False},
    ]
    stats = [{"jornada_id": i, "minutos": 90} for i in con_datos]
    assert _minutos(filas, stats, 5, CFG_MINUTOS).get("minutos_media_ult") == esperado


def test_el_inicio_de_verdad_sale_del_proximo_partido(bd):
    """Cuando las fichas ya dan el partido de febrero, la jornada empieza ese día y no
    unos días antes del último."""
    from core.models import PartidoProximo
    from logic.features import fechas_efectivas

    _guardar(bd, 1, 1, 2, None)
    (j,) = [j for j in bd.jornadas_todas() if j["numero"] == 23]
    assert fechas_efectivas(bd.jornadas_todas())[4023][0] == FEBRERO - timedelta(days=3)
    assert j["partidos"] == []
    viernes = FEBRERO - timedelta(days=2)
    ficha = dataclasses.replace(
        _ficha(2, "J2", "DEL", [_jornada(23, DICIEMBRE, FEBRERO, rival=4)]),
        equipo_id=3,
        proximo_partido=PartidoProximo(4023, 3, 4, viernes),
    )
    bd.guardar_ficha(ficha, HOY)
    assert fechas_efectivas(bd.jornadas_todas())[4023] == (viernes, FEBRERO)
