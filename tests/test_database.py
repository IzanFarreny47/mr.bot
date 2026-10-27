import dataclasses
import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

import core.database as database
from core.api_client import (
    _parsear_catalogo,
    _parsear_clasificacion,
    _parsear_feed,
    _parsear_jugador,
    _parsear_mercado,
    _parsear_plantilla,
)
from core.database import MIGRACIONES, BaseDatos, dia_madrid, tipo_traspaso
from core.models import EventoLiga, Saldo, Traspaso

FIXTURES = Path(__file__).parent / "fixtures" / "mister"
T0 = datetime(2026, 10, 27, 5, 10, tzinfo=UTC)
T1 = T0 + timedelta(hours=12)


def _texto(nombre: str) -> str:
    return (FIXTURES / nombre).read_text(encoding="utf-8")


def _datos(nombre: str):
    return json.loads(_texto(nombre))["data"]


@pytest.fixture
def bd():
    with BaseDatos(":memory:") as base:
        yield base


def _contar(bd: BaseDatos, tabla: str) -> int:
    return bd._con.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]


def _traspaso(tipo: str, origen, destino) -> Traspaso:
    return Traspaso(1, "X", origen, destino, 1000, tipo, 0)


# --- Migraciones --------------------------------------------------------------


def test_bd_nueva_tiene_todas_las_tablas(bd):
    assert bd.version == len(MIGRACIONES)
    tablas = {
        f[0]
        for f in bd._con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    esperadas = {
        "version_esquema", "jugadores", "equipos_laliga", "partidos",
        "valores_historicos", "puntos_jornada", "estado_jugador",
        "alineaciones_probables", "mercado_snapshot", "managers",
        "clasificacion_snapshot", "plantillas_snapshot", "saldo_snapshot",
        "eventos_liga", "resultados_jornada", "mis_pujas", "recomendaciones",
        "resultado_recomendaciones", "ejecuciones", "backfill_hecho",
    }  # fmt: skip
    assert esperadas <= tablas


def test_reabrir_no_cambia_nada_ni_crea_copia(tmp_path):
    ruta = tmp_path / "mister.db"
    BaseDatos(ruta).cerrar()
    with BaseDatos(ruta) as bd:
        assert bd.version == 1
    assert list(tmp_path.glob("*.bak")) == []


def test_migracion_pendiente_hace_copia_y_sube_version(tmp_path, monkeypatch):
    ruta = tmp_path / "mister.db"
    BaseDatos(ruta).cerrar()
    extra = "CREATE TABLE nueva (x INTEGER)"
    monkeypatch.setattr(database, "MIGRACIONES", [*MIGRACIONES, extra])

    with BaseDatos(ruta) as bd:
        assert bd.version == 2
        assert _contar(bd, "nueva") == 0
    assert (tmp_path / "mister.db.v1.bak").is_file()


def test_migracion_con_error_deja_la_version_como_estaba(tmp_path, monkeypatch):
    ruta = tmp_path / "mister.db"
    BaseDatos(ruta).cerrar()
    mala = "CREATE TABLE a (x INTEGER); SELEC esto_no_es_sql"
    monkeypatch.setattr(database, "MIGRACIONES", [*MIGRACIONES, mala])

    with pytest.raises(sqlite3.Error):
        BaseDatos(ruta)

    monkeypatch.undo()
    with BaseDatos(ruta) as bd:
        assert bd.version == 1
        existe = bd._con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'a'"
        ).fetchone()
        assert existe is None


# --- Fechas -------------------------------------------------------------------


def test_dia_madrid_cambia_de_dia_segun_horario():
    assert dia_madrid(datetime(2026, 1, 15, 23, 30, tzinfo=UTC)) == date(2026, 1, 16)
    assert dia_madrid(datetime(2026, 7, 15, 22, 30, tzinfo=UTC)) == date(2026, 7, 16)
    assert dia_madrid(datetime(2026, 7, 15, 21, 30, tzinfo=UTC)) == date(2026, 7, 15)


def test_fecha_sin_zona_se_rechaza(bd):
    with pytest.raises(ValueError):
        bd.guardar_mercado([], datetime(2026, 1, 1, 12, 0))  # noqa: DTZ001


# --- Jugadores y valores ------------------------------------------------------


def _catalogo_de(n: int):
    base = _parsear_catalogo(_datos("lista_jugadores.json"))[0]
    return [dataclasses.replace(base, jugador_id=1000 + i) for i in range(n)]


def test_guardar_jugadores_es_idempotente_y_desactiva_los_que_faltan(bd):
    catalogo = _catalogo_de(10)
    bd.guardar_jugadores(catalogo, T0)
    bd.guardar_jugadores(catalogo, T0)
    assert _contar(bd, "jugadores") == 10

    bd.guardar_jugadores(catalogo[:9], T1)  # uno deja LaLiga
    activos = {
        f["id"]: f["activo"]
        for f in bd._con.execute("SELECT id, activo FROM jugadores")
    }
    assert activos[1000] == 1
    assert activos[1009] == 0

    bd.guardar_jugadores(catalogo, T1)
    assert bd._con.execute("SELECT SUM(activo) FROM jugadores").fetchone()[0] == 10


def test_un_catalogo_recortado_no_desactiva_a_nadie(bd):
    catalogo = _catalogo_de(10)
    bd.guardar_jugadores(catalogo, T0)
    bd.guardar_jugadores(catalogo[:3], T1)  # respuesta sospechosa de Mister
    assert bd._con.execute("SELECT SUM(activo) FROM jugadores").fetchone()[0] == 10


def test_guardar_jugadores_no_toca_puntos_ficha(bd):
    catalogo = _parsear_catalogo(_datos("lista_jugadores.json"))
    ficha = _parsear_jugador(_datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    bd.guardar_jugadores(
        [dataclasses.replace(catalogo[0], jugador_id=ficha.jugador_id)], T1
    )
    fila = bd._con.execute(
        "SELECT puntos_ficha FROM jugadores WHERE id = ?", (ficha.jugador_id,)
    ).fetchone()
    assert fila[0] == 59


def test_valores_catalogo_idempotentes_y_leido_en_es_la_primera_lectura(bd):
    catalogo = _parsear_catalogo(_datos("lista_jugadores.json"))
    bd.guardar_valores_catalogo(catalogo, T0)
    bd.guardar_valores_catalogo(catalogo, T1)
    assert _contar(bd, "valores_historicos") == 3

    jid = catalogo[0].jugador_id
    fila = bd._con.execute(
        "SELECT * FROM valores_historicos WHERE jugador_id = ?", (jid,)
    ).fetchone()
    assert fila["fecha"] == "2026-10-27"
    assert fila["valor"] == 11994000
    assert fila["fuente"] == "catalogo"
    assert fila["leido_en"] == "2026-10-27T05:10:00+00:00"

    cambiado = [dataclasses.replace(catalogo[0], valor=12000000)]
    bd.guardar_valores_catalogo(cambiado, T1)
    fila = bd._con.execute(
        "SELECT * FROM valores_historicos WHERE jugador_id = ?", (jid,)
    ).fetchone()
    assert fila["valor"] == 12000000
    assert fila["leido_en"] == "2026-10-27T17:10:00+00:00"


def test_guardar_ficha_guarda_valores_puntos_y_marca_backfill(bd):
    ficha = _parsear_jugador(_datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    bd.guardar_ficha(ficha, T1)

    assert _contar(bd, "valores_historicos") == 5
    assert _contar(bd, "puntos_jornada") == 1  # solo la jornada con puntos
    assert _contar(bd, "backfill_hecho") == 1
    assert bd.historico_valor(ficha.jugador_id)[-1] == (date(2026, 10, 26), 14661000)
    assert bd.puntos_ultimas(ficha.jugador_id, 5) == [(9, 14)]
    fila = bd._con.execute(
        "SELECT fuente, leido_en FROM valores_historicos LIMIT 1"
    ).fetchone()
    assert fila["fuente"] == "ficha"
    assert (
        fila["leido_en"] == "2026-10-27T05:10:00+00:00"
    )  # no cambia con el mismo valor


def test_historico_valor_ordenado_y_filtrado_por_dias(bd):
    ficha = _parsear_jugador(_datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    hoy = date(2026, 10, 26)

    todo = bd.historico_valor(ficha.jugador_id)
    assert [f for f, _ in todo] == sorted(f for f, _ in todo)
    assert len(todo) == 5

    ultimos = bd.historico_valor(ficha.jugador_id, dias=2, hoy=hoy)
    assert ultimos == [(date(2026, 10, 25), 14800000), (date(2026, 10, 26), 14661000)]


def test_puntos_ultimas_devuelve_las_n_ultimas_en_orden(bd):
    ficha = _parsear_jugador(_datos("ficha_jugador.json"))
    from core.models import PuntosJornada

    jornadas = tuple(PuntosJornada(4000 + i, i, i * 2) for i in range(1, 6))
    bd.guardar_ficha(dataclasses.replace(ficha, puntos_jornadas=jornadas), T0)
    assert bd.puntos_ultimas(ficha.jugador_id, 3) == [(3, 6), (4, 8), (5, 10)]


def test_jugadores_sin_backfill_respeta_el_orden(bd):
    ficha = _parsear_jugador(_datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    assert bd.jugadores_sin_backfill([5, ficha.jugador_id, 3]) == [5, 3]


def test_jugadores_con_puntos_nuevos(bd):
    catalogo = _parsear_catalogo(_datos("lista_jugadores.json"))
    assert bd.jugadores_con_puntos_nuevos(catalogo) == [j.jugador_id for j in catalogo]

    ficha = _parsear_jugador(_datos("ficha_jugador.json"))
    bd.guardar_jugadores(catalogo, T0)
    for j in catalogo[:2]:
        bd.guardar_ficha(
            dataclasses.replace(ficha, jugador_id=j.jugador_id, puntos=j.puntos), T0
        )
    assert bd.jugadores_con_puntos_nuevos(catalogo) == [catalogo[2].jugador_id]

    subido = [
        dataclasses.replace(catalogo[0], puntos=catalogo[0].puntos + 3),
        *catalogo[1:],
    ]
    # Primero el que nunca tuvo ficha; después, por antigüedad de la ficha.
    assert bd.jugadores_con_puntos_nuevos(subido) == [
        catalogo[2].jugador_id,
        catalogo[0].jugador_id,
    ]


# --- Mercado, clasificación y plantillas --------------------------------------


def test_guardar_mercado_idempotente(bd):
    ofertas = _parsear_mercado(_texto("mercado.html"))
    bd.guardar_mercado(ofertas, T0)
    bd.guardar_mercado(ofertas, T1)
    assert _contar(bd, "mercado_snapshot") == 2
    fila = bd._con.execute(
        "SELECT * FROM mercado_snapshot WHERE jugador_id = 69889"
    ).fetchone()
    assert fila["fecha"] == "2026-10-27"
    assert fila["fecha_cierre"] == "2026-10-27T16:00:00+00:00"
    assert fila["precio_salida"] == 8783800
    assert fila["vendedor_id"] == 900007


def test_guardar_clasificacion_idempotente_y_marca_es_yo(bd):
    managers = _parsear_clasificacion(_texto("clasificacion.html"))
    bd.guardar_clasificacion(managers, 900008, T0)
    bd.guardar_clasificacion(managers, 900008, T1)
    assert _contar(bd, "managers") == 3
    assert _contar(bd, "clasificacion_snapshot") == 3

    yo = bd._con.execute("SELECT id FROM managers WHERE es_yo = 1").fetchall()
    assert [f["id"] for f in yo] == [900008]
    inactivo = bd._con.execute(
        "SELECT activo FROM managers WHERE id = 900009"
    ).fetchone()
    assert inactivo["activo"] == 0
    fila = bd._con.execute(
        "SELECT * FROM clasificacion_snapshot WHERE manager_id = 900005"
    ).fetchone()
    assert (fila["posicion"], fila["puntos_totales"], fila["puntos_jornada"]) == (
        1,
        574,
        75,
    )


def test_guardar_plantilla_rehace_el_dia_y_calcula_proteccion(bd):
    plantilla = _parsear_plantilla(_datos("perfil_manager.json"))
    bd.guardar_plantilla(plantilla, T0, proteccion_dias=1)
    assert _contar(bd, "plantillas_snapshot") == 2
    assert _contar(bd, "saldo_snapshot") == 0

    quitado = plantilla.jugadores[1].jugador_id
    reducida = dataclasses.replace(plantilla, jugadores=plantilla.jugadores[:1])
    bd.guardar_plantilla(reducida, T1, proteccion_dias=1)
    ids = [
        f["jugador_id"]
        for f in bd._con.execute("SELECT jugador_id FROM plantillas_snapshot")
    ]
    assert ids == [plantilla.jugadores[0].jugador_id]
    assert quitado not in ids

    fila = bd._con.execute("SELECT * FROM plantillas_snapshot").fetchone()
    comprado = plantilla.jugadores[0].fecha_compra
    assert fila["fecha_compra"] == comprado.isoformat(timespec="seconds")
    assert fila["protegido_hasta"] == (comprado + timedelta(days=1)).isoformat(
        timespec="seconds"
    )
    assert fila["en_venta"] == 0


def test_guardar_plantilla_con_saldo_guarda_saldo_snapshot(bd):
    plantilla = dataclasses.replace(
        _parsear_plantilla(_datos("perfil_manager.json")),
        saldo=Saldo(actual=3000000, futuro=2500000, deuda_maxima=25000000),
    )
    bd.guardar_plantilla(plantilla, T0, proteccion_dias=1)
    bd.guardar_plantilla(plantilla, T1, proteccion_dias=1)
    assert _contar(bd, "saldo_snapshot") == 1
    fila = bd._con.execute("SELECT * FROM saldo_snapshot").fetchone()
    assert (fila["saldo"], fila["saldo_futuro"], fila["es_estimado"]) == (
        3000000,
        2500000,
        0,
    )
    assert fila["manager_id"] == plantilla.manager_id


# --- Eventos ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tipo", "origen", "destino", "esperado"),
    [
        ("clause", 1, 2, "clausulazo"),
        ("loan", 1, 2, "cesion"),
        ("loan_back", 1, 2, "vuelta_cesion"),
        ("normal", None, 2, "compra"),
        ("normal", 1, None, "venta"),
        ("normal", 1, 2, "traspaso"),
        ("raro", 1, 2, "raro"),
    ],
)
def test_tipo_traspaso(tipo, origen, destino, esperado):
    assert tipo_traspaso(_traspaso(tipo, origen, destino)) == esperado


def test_guardar_eventos_idempotente_con_traspasos_y_resultados(bd):
    eventos = _parsear_feed(_datos("feed_pagina.json"))
    bd.guardar_eventos(eventos)
    bd.guardar_eventos(eventos)
    assert _contar(bd, "eventos_liga") == 1
    assert _contar(bd, "resultados_jornada") == 2

    fila = bd._con.execute("SELECT * FROM eventos_liga").fetchone()
    assert (fila["jugador_id"], fila["tipo"], fila["precio"]) == (
        609,
        "traspaso",
        10543257,
    )
    assert (fila["comprador_id"], fila["vendedor_id"]) == (900001, 900008)
    res = bd._con.execute(
        "SELECT * FROM resultados_jornada WHERE manager_id = 900006"
    ).fetchone()
    assert (res["jornada_id"], res["posicion"], res["puntos"], res["cobro"]) == (
        4050,
        1,
        66,
        6700000,
    )
    assert res["saldo_negativo"] == 0
    assert bd.ultima_fecha_evento() == datetime(2026, 10, 21, 15, 24, 57, tzinfo=UTC)


def test_guardar_eventos_usa_fecha_final_si_existe(bd):
    creado = datetime(2026, 10, 20, 10, 0, tzinfo=UTC)
    final = datetime(2026, 10, 21, 5, 0, tzinfo=UTC)
    evento = EventoLiga(
        1, "transfer", creado, final, traspasos=(_traspaso("clause", 1, 2),)
    )
    bd.guardar_eventos([evento])
    assert bd.ultima_fecha_evento() == final


def test_ultima_fecha_evento_sin_eventos(bd):
    assert bd.ultima_fecha_evento() is None


# --- Ejecuciones --------------------------------------------------------------


def test_ejecucion_se_inicia_y_se_termina(bd):
    ejecucion = bd.iniciar_ejecucion("recoger", T0)
    fila = bd._con.execute(
        "SELECT * FROM ejecuciones WHERE id = ?", (ejecucion,)
    ).fetchone()
    assert fila["estado"] == "en_curso"

    bd.terminar_ejecucion(ejecucion, T1, "error", 7, "TokenCaducado: x")
    fila = bd._con.execute(
        "SELECT * FROM ejecuciones WHERE id = ?", (ejecucion,)
    ).fetchone()
    assert (fila["estado"], fila["peticiones"], fila["error"]) == (
        "error",
        7,
        "TokenCaducado: x",
    )
    assert fila["fin"] == "2026-10-27T17:10:00+00:00"
