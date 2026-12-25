import dataclasses
import json
import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest

import core.database as database
from core.api_client import (
    _parsear_catalogo,
    _parsear_clasificacion,
    _parsear_estadisticas_jornada,
    _parsear_feed,
    _parsear_jugador,
    _parsear_mercado,
    _parsear_plantilla,
)
from core.database import MIGRACIONES, BaseDatos, tipo_traspaso
from core.models import (
    AlineacionExterna,
    EquipoLaLiga,
    EstadoExterno,
    EventoLiga,
    JugadorCatalogo,
    OfertaRecibida,
    ResultadoJornada,
    Saldo,
    Traspaso,
)
from core.tiempo import dia_madrid
from logic.tipos import Factor, Recomendacion
from tests.util import contar, datos, texto

T0 = datetime(2026, 10, 27, 5, 10, tzinfo=UTC)
T1 = T0 + timedelta(hours=12)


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
        "jugadores", "equipos_laliga", "partidos",
        "valores_historicos", "puntos_jornada", "estado_jugador",
        "alineaciones_probables", "mercado_snapshot", "managers",
        "clasificacion_snapshot", "plantillas_snapshot", "saldo_snapshot",
        "eventos_liga", "resultados_jornada", "mis_pujas", "recomendaciones",
        "resultado_recomendaciones", "ejecuciones", "mapeo_equipos",
        "mapeo_jugadores", "calendario", "jornadas", "estadisticas_jornada",
        "ofertas_recibidas",
    }  # fmt: skip
    assert esperadas <= tablas
    assert not {"version_esquema", "backfill_hecho"} & tablas


def test_reabrir_no_cambia_nada_ni_crea_copia(tmp_path):
    ruta = tmp_path / "mister.db"
    BaseDatos(ruta).cerrar()
    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
    assert list(tmp_path.glob("*.bak")) == []


def test_migracion_pendiente_hace_copia_y_sube_version(tmp_path, monkeypatch):
    ruta = tmp_path / "mister.db"
    BaseDatos(ruta).cerrar()
    extra = "CREATE TABLE nueva (x INTEGER)"
    monkeypatch.setattr(database, "MIGRACIONES", [*MIGRACIONES, extra])

    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES) + 1
        assert contar(bd, "nueva") == 0
    assert (tmp_path / f"mister.db.v{len(MIGRACIONES)}.bak").is_file()


def test_migracion_con_error_deja_la_version_como_estaba(tmp_path, monkeypatch):
    ruta = tmp_path / "mister.db"
    BaseDatos(ruta).cerrar()
    mala = "CREATE TABLE a (x INTEGER); SELEC esto_no_es_sql"
    monkeypatch.setattr(database, "MIGRACIONES", [*MIGRACIONES, mala])

    with pytest.raises(sqlite3.Error):
        BaseDatos(ruta)

    monkeypatch.undo()
    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
        existe = bd._con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'a'"
        ).fetchone()
        assert existe is None


def test_migracion_2_conserva_los_datos_y_pide_otra_vez_las_fichas(
    tmp_path, monkeypatch
):
    ruta = tmp_path / "mister.db"
    monkeypatch.setattr(database, "MIGRACIONES", MIGRACIONES[:1])
    with BaseDatos(ruta) as bd, bd._con:  # filas como las dejaba la versión 1
        bd._con.execute(
            "INSERT INTO jugadores (id, nombre, posicion, puntos_ficha, "
            "ficha_leida_en, actualizado_en) VALUES (59415, 'X', 'MED', 59, 'a', 'a')"
        )
        bd._con.execute(
            "INSERT INTO puntos_jornada (jugador_id, jornada_id, jornada, puntos, "
            "leido_en) VALUES (59415, 4050, 9, 14, 'a')"
        )
    monkeypatch.undo()

    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
        fila = bd._con.execute("SELECT jornada, puntos FROM puntos_jornada").fetchone()
        assert tuple(fila) == (9, 14)
        leida = bd._con.execute("SELECT ficha_leida_en FROM jugadores").fetchone()[0]
        assert leida is None  # el próximo backfill la vuelve a bajar
    assert (tmp_path / "mister.db.v1.bak").is_file()


def test_migracion_3_recrea_las_tablas_externas_y_conserva_los_datos(
    tmp_path, monkeypatch
):
    ruta = tmp_path / "mister.db"
    monkeypatch.setattr(database, "MIGRACIONES", MIGRACIONES[:2])
    with BaseDatos(ruta) as bd, bd._con:  # filas como las dejaba la versión 2
        bd._con.execute(
            "INSERT INTO jugadores (id, nombre, posicion, puntos_ficha, "
            "ficha_leida_en, actualizado_en) VALUES (59415, 'X', 'MED', 59, 'a', 'a')"
        )
        bd._con.execute(
            "INSERT INTO equipos_laliga (id, nombre) VALUES (3, 'Barcelona')"
        )
    monkeypatch.undo()

    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
        assert contar(bd, "jugadores") == 1
        assert bd.equipos() == [EquipoLaLiga(3, "Barcelona", False)]  # activo nulo
        columnas = {
            f["name"] for f in bd._con.execute("PRAGMA table_info(estado_jugador)")
        }
        assert {"fuente", "id_externo", "probabilidad", "vuelta"} <= columnas
        assert "jugador_id" not in columnas
        assert contar(bd, "calendario") == 0
    assert (tmp_path / "mister.db.v2.bak").is_file()


def test_migracion_4_crea_las_tablas_de_estadisticas_y_conserva_los_datos(
    tmp_path, monkeypatch
):
    ruta = tmp_path / "mister.db"
    monkeypatch.setattr(database, "MIGRACIONES", MIGRACIONES[:3])
    with BaseDatos(ruta) as bd, bd._con:  # filas como las dejaba la versión 3
        assert bd.version == 3
        bd._con.execute(
            "INSERT INTO jugadores (id, nombre, posicion, puntos_ficha, "
            "ficha_leida_en, actualizado_en) VALUES (59415, 'X', 'MED', 59, 'a', 'a')"
        )
    monkeypatch.undo()

    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
        assert contar(bd, "jugadores") == 1
        assert contar(bd, "jornadas") == 0
        assert contar(bd, "estadisticas_jornada") == 0
        assert bd.faltan_jornadas()
    assert (tmp_path / "mister.db.v3.bak").is_file()


def test_migracion_5_crea_ofertas_recibidas_y_conserva_los_datos(tmp_path, monkeypatch):
    ruta = tmp_path / "mister.db"
    monkeypatch.setattr(database, "MIGRACIONES", MIGRACIONES[:4])
    with BaseDatos(ruta) as bd, bd._con:  # filas como las dejaba la versión 4
        assert bd.version == 4
        bd._con.execute(
            "INSERT INTO jugadores (id, nombre, posicion, puntos_ficha, "
            "ficha_leida_en, actualizado_en) VALUES (59415, 'X', 'MED', 59, 'a', 'a')"
        )
    monkeypatch.undo()

    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
        assert contar(bd, "jugadores") == 1
        assert contar(bd, "ofertas_recibidas") == 0
        columnas = {
            f["name"] for f in bd._con.execute("PRAGMA table_info(ofertas_recibidas)")
        }
        assert columnas == {
            "oferta_id", "jugador_id", "ofertante_id", "importe", "tipo",
            "dias_cesion", "trueque", "estado", "publica", "caduca", "vista_en",
            "actualizada_en",
        }  # fmt: skip
    assert (tmp_path / "mister.db.v4.bak").is_file()


def test_migracion_6_anade_los_datos_de_clausula_y_conserva_las_filas(
    tmp_path, monkeypatch
):
    ruta = tmp_path / "mister.db"
    monkeypatch.setattr(database, "MIGRACIONES", MIGRACIONES[:5])
    with BaseDatos(ruta) as bd, bd._con:  # una fila como la dejaba la versión 5
        assert bd.version == 5
        bd._con.execute(
            "INSERT INTO plantillas_snapshot (fecha, manager_id, jugador_id, valor, "
            "clausula, fecha_compra, protegido_hasta, origen, en_venta, leido_en) "
            "VALUES ('2026-10-01', 1, 7, 5, 9, 'a', '2026-10-02T00:00:00+00:00', "
            "NULL, 0, 'a')"
        )
    monkeypatch.undo()

    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
        fila = bd._con.execute("SELECT * FROM plantillas_snapshot").fetchone()
        assert (fila["jugador_id"], fila["clausula"]) == (7, 9)
        assert fila["clausula_floor"] is None
        assert fila["clausula_multiplicador"] is None
        assert fila["clausula_paso"] is None
        assert fila["escudo"] is None
    assert (tmp_path / "mister.db.v5.bak").is_file()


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
    base = _parsear_catalogo(datos("lista_jugadores.json"))[0]
    return [dataclasses.replace(base, jugador_id=1000 + i) for i in range(n)]


def test_guardar_jugadores_es_idempotente_y_desactiva_los_que_faltan(bd):
    catalogo = _catalogo_de(10)
    bd.guardar_jugadores(catalogo, T0)
    bd.guardar_jugadores(catalogo, T0)
    assert contar(bd, "jugadores") == 10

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
    catalogo = _parsear_catalogo(datos("lista_jugadores.json"))
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    bd.guardar_jugadores(
        [dataclasses.replace(catalogo[0], jugador_id=ficha.jugador_id)], T1
    )
    fila = bd._con.execute(
        "SELECT puntos_ficha FROM jugadores WHERE id = ?", (ficha.jugador_id,)
    ).fetchone()
    assert fila[0] == 59


def test_valores_catalogo_idempotentes_y_leido_en_es_la_primera_lectura(bd):
    catalogo = _parsear_catalogo(datos("lista_jugadores.json"))
    bd.guardar_valores_catalogo(catalogo, T0)
    bd.guardar_valores_catalogo(catalogo, T1)
    assert contar(bd, "valores_historicos") == 6  # los de hoy y los de ayer

    jid = catalogo[0].jugador_id
    de_hoy = (
        "SELECT * FROM valores_historicos WHERE jugador_id = ? AND fecha = '2026-10-27'"
    )
    fila = bd._con.execute(de_hoy, (jid,)).fetchone()
    assert fila["fecha"] == "2026-10-27"
    assert fila["valor"] == 11994000
    assert fila["fuente"] == "catalogo"
    assert fila["leido_en"] == "2026-10-27T05:10:00+00:00"

    cambiado = [dataclasses.replace(catalogo[0], valor=12000000)]
    bd.guardar_valores_catalogo(cambiado, T1)
    fila = bd._con.execute(de_hoy, (jid,)).fetchone()
    assert fila["valor"] == 12000000
    assert fila["leido_en"] == "2026-10-27T17:10:00+00:00"


def test_el_valor_de_ayer_solo_rellena_el_hueco(bd):
    j = _parsear_catalogo(datos("lista_jugadores.json"))[0]
    hoy = T0.date()

    def leer(valor, anterior, cuando):
        leido = dataclasses.replace(j, valor=valor, valor_anterior=anterior)
        bd.guardar_valores_catalogo([leido], cuando)

    dia = timedelta(days=1)
    leer(100, 90, T0 - 3 * dia)
    # Dos días apagado; a las 5:10 Mister aún no ha actualizado: "ayer" es anteayer.
    leer(120, 110, T0)
    leer(130, 120, T1)
    assert [v for _, v in bd.historico_valor(j.jugador_id, 9, hoy)] == [
        90,
        100,
        120,
        130,
    ]
    # Lo leído de verdad no se toca, y sustituye a lo rellenado.
    leer(140, 999, T0 + dia)
    assert (hoy, 130) in bd.historico_valor(j.jugador_id, 9, hoy + dia)
    ficha = dataclasses.replace(
        _parsear_jugador(datos("ficha_jugador.json")),
        jugador_id=j.jugador_id,
        historico_valor=((hoy - dia, 121),),
    )
    bd.guardar_ficha(ficha, T1)
    assert (hoy - dia, 121) in bd.historico_valor(j.jugador_id, 9, hoy)


def test_sin_valor_de_ayer_no_se_inventa(bd):
    j = _parsear_catalogo(datos("lista_jugadores.json"))[0]
    bd.guardar_valores_catalogo([dataclasses.replace(j, valor_anterior=None)], T0)
    assert contar(bd, "valores_historicos") == 1


def test_guardar_ficha_guarda_valores_puntos_y_marca_la_lectura(bd):
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    bd.guardar_ficha(ficha, T1)

    assert contar(bd, "valores_historicos") == 5
    # J9 (jugó) y J10 (su equipo jugó y él no); J11 aún no se ha jugado.
    assert contar(bd, "puntos_jornada") == 2
    j9, j10 = bd._con.execute(
        "SELECT puntos, jugo, titular, goles, eventos, rival_id, lesionado "
        "FROM puntos_jornada ORDER BY jornada_id"
    ).fetchall()
    assert tuple(j9) == (14, 1, 0, 1, "sub_in,goal", 4, 0)
    assert (j10["puntos"], j10["jugo"], j10["lesionado"]) == (None, 0, 1)
    fila = bd._con.execute("SELECT ficha_leida_en FROM jugadores").fetchone()
    assert fila[0] == "2026-10-27T17:10:00+00:00"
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
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    hoy = date(2026, 10, 26)

    todo = bd.historico_valor(ficha.jugador_id)
    assert [f for f, _ in todo] == sorted(f for f, _ in todo)
    assert len(todo) == 5

    ultimos = bd.historico_valor(ficha.jugador_id, dias=2, hoy=hoy)
    assert ultimos == [(date(2026, 10, 25), 14800000), (date(2026, 10, 26), 14661000)]


def test_puntos_ultimas_devuelve_las_n_ultimas_en_orden(bd):
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    from core.models import PuntosJornada

    jornadas = tuple(PuntosJornada(4000 + i, i, i * 2) for i in range(1, 6))
    bd.guardar_ficha(dataclasses.replace(ficha, puntos_jornadas=jornadas), T0)
    assert bd.puntos_ultimas(ficha.jugador_id, 3) == [(3, 6), (4, 8), (5, 10)]


def test_la_racha_dice_cuando_no_jugo_y_que_falta_por_leer(bd):
    from core.models import PuntosJornada

    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    otra = dataclasses.replace(ficha, jugador_id=1)
    dia = timedelta(days=1)

    def jornada(n, puntos, cuando, jugo=True):
        # La 23 se adelantó: va por su fecha, no por su número.
        return PuntosJornada(
            4000 + n,
            n,
            puntos,
            equipo_jugo=jugo,
            inicio=T0 + cuando * dia,
            fin=T0 + (cuando + 1) * dia,
        )

    suyas = (jornada(8, 6, -20), jornada(23, 4, -15), jornada(9, None, -10))
    bd.guardar_ficha(dataclasses.replace(ficha, puntos_jornadas=suyas), T0 - 6 * dia)
    # Con la ficha del otro se sabe que ya ha acabado la 10; la 7 es de antes de que
    # llegara a la liga.
    futura = jornada(11, None, 5, jugo=False)
    todas = (jornada(7, 2, -30), *suyas, jornada(10, 3, -5), futura)
    bd.guardar_ficha(dataclasses.replace(otra, puntos_jornadas=todas), T0)
    racha = bd.puntos_ultimas(ficha.jugador_id, 5, T0)
    assert racha == [(8, 6), (23, 4), (9, None), (10, "?")]


def test_fichas_pendientes(bd):
    catalogo = _parsear_catalogo(datos("lista_jugadores.json"))
    assert bd.fichas_pendientes(catalogo) == [j.jugador_id for j in catalogo]

    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_jugadores(catalogo, T0)
    for j in catalogo[:2]:
        bd.guardar_ficha(
            dataclasses.replace(ficha, jugador_id=j.jugador_id, puntos=j.puntos), T0
        )
    # Las fichas al día no salen.
    assert bd.fichas_pendientes(catalogo) == [catalogo[2].jugador_id]


def test_fichas_pendientes_primero_nunca_leidas_y_despues_las_mas_antiguas(bd):
    catalogo = _parsear_catalogo(datos("lista_jugadores.json"))
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_jugadores(catalogo, T0)
    # La del segundo se leyó antes que la del primero; la del tercero, nunca.
    for j, momento in ((catalogo[1], T0), (catalogo[0], T1)):
        bd.guardar_ficha(
            dataclasses.replace(ficha, jugador_id=j.jugador_id, puntos=j.puntos),
            momento,
        )
    subido = [dataclasses.replace(j, puntos=j.puntos + 3) for j in catalogo[:2]]
    assert bd.fichas_pendientes([*subido, catalogo[2]]) == [
        catalogo[2].jugador_id,
        catalogo[1].jugador_id,
        catalogo[0].jugador_id,
    ]


def test_tras_una_jornada_se_releen_los_relevantes_aunque_no_cambien_de_puntos(bd):
    # Quien no juega no cambia de puntos: sin releerlo no quedaría que no jugó.
    catalogo = _parsear_catalogo(datos("lista_jugadores.json"))
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_jugadores(catalogo, T0)
    for j in catalogo:
        bd.guardar_ficha(
            dataclasses.replace(ficha, jugador_id=j.jugador_id, puntos=j.puntos), T0
        )
    relevantes = {catalogo[0].jugador_id, catalogo[1].jugador_id}
    # Sin jornada acabada después de leerlas, nada.
    assert bd.fichas_pendientes(catalogo, [relevantes], T0 - timedelta(hours=1)) == []
    # Acabó una jornada: solo las de los relevantes (no la del tercero).
    pendientes = bd.fichas_pendientes(catalogo, [relevantes], T0 + timedelta(hours=1))
    assert set(pendientes) == relevantes
    # Los relevantes van antes que las demás desfasadas (con el tope de fichas por
    # recogida, si no, se quedaban siempre sin leer).
    subido = dataclasses.replace(catalogo[2], puntos=catalogo[2].puntos + 1)
    orden = bd.fichas_pendientes(
        [*catalogo[:2], subido], [relevantes], T0 + timedelta(hours=1)
    )
    assert set(orden[:2]) == relevantes and orden[2] == subido.jugador_id
    # Y entre ellos, primero el primer grupo (los míos), aunque se leyera después.
    a, b = catalogo[1].jugador_id, catalogo[0].jugador_id
    for grupos in ([{a}, {b}], [{a}, {a, b}]):
        orden = bd.fichas_pendientes(catalogo, grupos, T0 + timedelta(hours=1))
        assert orden[:2] == [a, b]


# --- Mercado, clasificación y plantillas --------------------------------------


def test_ofertas_cerradas_dicen_como_se_movia_su_valor(bd):
    """Para calibrar M5: el cambio en los 7 días hasta la víspera del cierre o, si falta
    ese día (equipo apagado), hasta tres días antes."""
    catalogo = [
        dataclasses.replace(j, jugador_id=i)
        for i, j in zip((69889, 2), _catalogo_de(2), strict=True)
    ]
    bd.guardar_jugadores(catalogo, T0)
    bd.guardar_mercado(
        [o for o in _parsear_mercado(texto("mercado.html")) if o.jugador_id == 69889],
        T0,
    )
    despues = datetime(2026, 10, 28, tzinfo=UTC)

    def delta(**valores):
        bd._con.execute("DELETE FROM valores_historicos")
        bd._con.executemany(
            "INSERT INTO valores_historicos VALUES "
            "(69889, ?, ?, 'ficha', '2026-10-27T00:00:00+00:00')",
            [(f"2026-10-{d[1:]}", v) for d, v in valores.items()],
        )
        (oferta,) = bd.ofertas_cerradas(despues)
        return oferta["delta_pct_7d"]

    # Cierra el 27: la víspera es el 26 y una semana antes, el 19.
    assert delta(d26=1_100_000, d19=1_000_000) == pytest.approx(0.1)
    assert delta(d24=1_200_000, d17=1_000_000) == pytest.approx(0.2)
    assert delta(d26=1_100_000) is None
    assert bd.lecturas_mercado(T0, T0) == [T0]


def test_guardar_mercado_idempotente(bd):
    ofertas = _parsear_mercado(texto("mercado.html"))
    bd.guardar_mercado(ofertas, T0)
    bd.guardar_mercado(ofertas, T1)
    assert contar(bd, "mercado_snapshot") == 2
    fila = bd._con.execute(
        "SELECT * FROM mercado_snapshot WHERE jugador_id = 69889"
    ).fetchone()
    assert fila["fecha"] == "2026-10-27"
    assert fila["fecha_cierre"] == "2026-10-27T16:00:00+00:00"
    assert fila["precio_salida"] == 8783800
    assert fila["vendedor_id"] == 900007


def test_guardar_clasificacion_idempotente_y_marca_es_yo(bd):
    managers = _parsear_clasificacion(texto("clasificacion.html"))
    bd.guardar_clasificacion(managers, 900008, T0)
    bd.guardar_clasificacion(managers, 900008, T1)
    assert contar(bd, "managers") == 3
    assert contar(bd, "clasificacion_snapshot") == 3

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
    plantilla = _parsear_plantilla(datos("perfil_manager.json"))
    bd.guardar_plantilla(plantilla, T0, proteccion_dias=1)
    assert contar(bd, "plantillas_snapshot") == 2
    assert contar(bd, "saldo_snapshot") == 0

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
        _parsear_plantilla(datos("perfil_manager.json")),
        saldo=Saldo(actual=3000000, futuro=2500000, deuda_maxima=25000000),
    )
    bd.guardar_plantilla(plantilla, T0, proteccion_dias=1)
    bd.guardar_plantilla(plantilla, T1, proteccion_dias=1)
    assert contar(bd, "saldo_snapshot") == 1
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
    eventos = _parsear_feed(datos("feed_pagina.json"))
    bd.guardar_eventos(eventos)
    bd.guardar_eventos(eventos)
    assert contar(bd, "eventos_liga") == 1
    assert contar(bd, "resultados_jornada") == 2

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


def test_fecha_efectiva_es_final_date_o_created():
    creado = datetime(2026, 10, 20, 10, 0, tzinfo=UTC)
    final = datetime(2026, 10, 21, 5, 0, tzinfo=UTC)
    assert EventoLiga(1, "transfer", creado, final).fecha_efectiva == final
    assert EventoLiga(1, "transfer", creado, None).fecha_efectiva == creado


def test_ultima_fecha_evento_sin_eventos(bd):
    assert bd.ultima_fecha_evento() is None


# --- Lecturas de la liga y los rivales (M5) ---------------------------------------


def _liga_con_rivales(bd):
    """Managers 900005 (rival), 900008 (yo) y 900009 (inactivo), cada uno con
    plantilla; dos jugadores catalogados con su posición."""
    managers = _parsear_clasificacion(texto("clasificacion.html"))
    bd.guardar_clasificacion(managers, 900008, T0)
    plantilla = _parsear_plantilla(datos("perfil_manager.json"))
    ids = [j.jugador_id for j in plantilla.jugadores]
    bd.guardar_jugadores(
        [
            JugadorCatalogo(ids[0], "Uno", "DEL", 1, 1, 1, 0, 0.0, None, None, None),
            JugadorCatalogo(ids[1], "Dos", "POR", 1, 1, 1, 0, 0.0, None, None, None),
        ],
        T0,
    )
    for manager in (900005, 900008, 900009):
        bd.guardar_plantilla(
            dataclasses.replace(plantilla, manager_id=manager, saldo=None),
            T0,
            proteccion_dias=1,
        )
    return plantilla, ids


def test_managers_activos_incluye_al_que_soy_yo_y_no_a_los_inactivos(bd):
    _liga_con_rivales(bd)
    activos = bd.managers_activos()
    assert [(m["id"], m["es_yo"]) for m in activos] == [(900005, False), (900008, True)]
    assert all(m["nombre"] for m in activos)


def test_eventos_y_resultados_hasta_el_corte(bd):
    antes = datetime(2026, 10, 20, 5, tzinfo=UTC)
    despues = datetime(2026, 10, 22, 5, tzinfo=UTC)
    bd._con.execute(
        "INSERT INTO jornadas (jornada_id, numero, inicio, fin) VALUES "
        "(1, 1, '2026-10-17T00:00:00+00:00', '2026-10-19T00:00:00+00:00'), "
        "(2, 2, '2026-10-24T00:00:00+00:00', '2026-10-26T00:00:00+00:00')"
    )
    resultado = ResultadoJornada(900001, 1, 60, 1000, False, 700_000)
    bd.guardar_eventos(
        [
            EventoLiga(
                1, "transfer", antes, antes, 1,
                (Traspaso(7, "X", None, 900001, 1_500_000, "normal", 0),),
                (resultado,),
            ),
            EventoLiga(
                2, "transfer", despues, despues, 2,
                (Traspaso(8, "Y", 900001, None, 2_000_000, "normal", 0),),
                (dataclasses.replace(resultado, cobro=9),),
            ),
        ]
    )  # fmt: skip
    corte = datetime(2026, 10, 21, tzinfo=UTC)
    (evento,) = bd.eventos_hasta(corte)
    assert evento == {
        "evento_id": 1,
        "jugador_id": 7,
        "fecha": antes,
        "tipo": "compra",
        "comprador_id": 900001,
        "vendedor_id": None,
        "precio": 1_500_000,
        "precio_salida": None,  # sin oferta vista con que emparejar
    }
    (res,) = bd.resultados_jornada_hasta(corte)
    assert (res["jornada_id"], res["manager_id"], res["cobro"]) == (1, 900001, 700_000)
    assert res["fin"] == datetime(2026, 10, 19, tzinfo=UTC)
    assert len(bd.eventos_hasta(datetime(2026, 10, 23, tzinfo=UTC))) == 2
    assert len(bd.resultados_jornada_hasta(datetime(2026, 10, 27, tzinfo=UTC))) == 2


def test_plantillas_rivales_solo_de_activos_que_no_soy_yo(bd):
    plantilla, ids = _liga_con_rivales(bd)
    plantillas = bd.plantillas_rivales_hasta(T1)
    assert list(plantillas) == [900005]
    posiciones = {j["jugador_id"]: j["posicion"] for j in plantillas[900005]}
    assert posiciones == {ids[0]: "DEL", ids[1]: "POR"}
    compras = {j.jugador_id: j.fecha_compra for j in plantilla.jugadores}
    # Un día de protección desde la compra.
    assert all(
        j["protegido_hasta"] == compras[j["jugador_id"]] + timedelta(days=1)
        for j in plantillas[900005]
    )


def test_plantillas_rivales_usa_la_ultima_leida_y_no_mira_al_futuro(bd):
    plantilla, ids = _liga_con_rivales(bd)
    reducida = dataclasses.replace(
        plantilla, manager_id=900005, jugadores=plantilla.jugadores[:1], saldo=None
    )
    bd.guardar_plantilla(reducida, T1 + timedelta(days=1), proteccion_dias=1)
    assert len(bd.plantillas_rivales_hasta(T1)[900005]) == 2
    tarde = bd.plantillas_rivales_hasta(T1 + timedelta(days=2))
    assert [j["jugador_id"] for j in tarde[900005]] == [ids[0]]
    assert bd.plantillas_rivales_hasta(T0 - timedelta(days=1)) == {}


def test_guarda_y_lee_los_datos_de_clausula_de_mi_plantilla_y_los_rivales(bd):
    plantilla, ids = _liga_con_rivales(bd)
    # Fixture: el primero está en el paso 0 (floor 9.540.000) y el segundo en el 3.
    por_id = {j.jugador_id: j for j in plantilla.jugadores}
    mia = bd.plantilla_hasta(900008, T1)
    assert mia["jugadores"] == sorted(ids)
    detalle = {d["jugador_id"]: d for d in mia["detalle"]}
    for jid, d in detalle.items():
        j = por_id[jid]
        assert (d["valor"], d["clausula"]) == (j.valor, j.clausula)
        assert (d["clausula_floor"], d["clausula_paso"]) == (
            j.clausula_floor,
            j.clausula_paso,
        )
        assert d["clausula_multiplicador"] == j.clausula_multiplicador
        assert d["escudo"] is j.escudo
        assert d["protegido_hasta"] == j.fecha_compra + timedelta(days=1)
    assert {d["clausula_paso"] for d in detalle.values()} == {0, 3}
    rivales = bd.plantillas_rivales_hasta(T1)[900005]
    assert {j["jugador_id"]: j["clausula_paso"] for j in rivales} == {
        jid: d["clausula_paso"] for jid, d in detalle.items()
    }
    assert all(j["clausula"] > 0 and j["escudo"] is False for j in rivales)


# --- Ofertas recibidas --------------------------------------------------------


def _oferta(oferta_id=700021, **cambios) -> OfertaRecibida:
    base = OfertaRecibida(oferta_id, 48657, 900006, 21_318_000, "normal", 0, (),
                          "pending", False, None)  # fmt: skip
    return dataclasses.replace(base, **cambios)


def _filas_ofertas(bd) -> dict[int, dict]:
    filas = bd._con.execute("SELECT * FROM ofertas_recibidas")
    return {f["oferta_id"]: dict(f) for f in filas}


def test_guardar_ofertas_recibidas_guarda_todos_los_campos(bd):
    oferta = _oferta(trueque=(1, 2), tipo="loan", dias_cesion=3, publica=True,
                     caduca=T1)  # fmt: skip
    bd.guardar_ofertas_recibidas([oferta], T0)
    fila = _filas_ofertas(bd)[700021]
    assert fila == {
        "oferta_id": 700021, "jugador_id": 48657, "ofertante_id": 900006,
        "importe": 21_318_000, "tipo": "loan", "dias_cesion": 3, "trueque": "[1, 2]",
        "estado": "pending", "publica": 1, "caduca": "2026-10-27T17:10:00+00:00",
        "vista_en": "2026-10-27T05:10:00+00:00",
        "actualizada_en": "2026-10-27T05:10:00+00:00",
    }  # fmt: skip
    (leida,) = bd.ofertas_pendientes_hasta(T0)
    assert leida["trueque"] == (1, 2)
    assert (leida["publica"], leida["caduca"], leida["vista_en"]) == (True, T1, T0)


def test_ofertas_recibidas_conservan_vista_en_y_se_actualizan(bd):
    bd.guardar_ofertas_recibidas([_oferta()], T0)
    bd.guardar_ofertas_recibidas([_oferta(importe=22_000_000)], T1)
    assert contar(bd, "ofertas_recibidas") == 1  # idempotente
    fila = _filas_ofertas(bd)[700021]
    assert fila["importe"] == 22_000_000
    assert fila["vista_en"] == "2026-10-27T05:10:00+00:00"
    assert fila["actualizada_en"] == "2026-10-27T17:10:00+00:00"


def test_las_ofertas_que_ya_no_salen_pasan_a_desaparecida(bd):
    bd.guardar_ofertas_recibidas([_oferta(700021), _oferta(700022)], T0)
    bd.guardar_ofertas_recibidas([_oferta(700022)], T1)
    filas = _filas_ofertas(bd)
    assert filas[700021]["estado"] == "desaparecida"
    assert filas[700021]["actualizada_en"] == "2026-10-27T17:10:00+00:00"
    assert filas[700022]["estado"] == "pending"
    # Una lectura vacía las da por idas a todas; una ya idas no se toca más.
    bd.guardar_ofertas_recibidas([], T1 + timedelta(hours=12))
    assert {f["estado"] for f in _filas_ofertas(bd).values()} == {"desaparecida"}
    assert _filas_ofertas(bd)[700021]["actualizada_en"] == "2026-10-27T17:10:00+00:00"


def test_ofertas_pendientes_hasta_no_mira_al_futuro(bd):
    bd.guardar_ofertas_recibidas([_oferta(700021), _oferta(700022)], T0)
    bd.guardar_ofertas_recibidas([_oferta(700022), _oferta(700023)], T1)

    def ids(corte):
        return [o["oferta_id"] for o in bd.ofertas_pendientes_hasta(corte)]

    assert ids(T0 - timedelta(hours=1)) == []
    assert ids(T0) == [700021, 700022]  # la 700023 aún no se había visto
    assert ids(T1) == [700022, 700023]  # la 700021 ya no estaba pendiente
    # La 700021 desapareció en la lectura de T1: a las 10:00 aún seguía ahí.
    assert ids(T0 + timedelta(hours=5)) == [700021, 700022]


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


# --- Calendario y equipos ------------------------------------------------------


def _calendario(bd) -> dict[tuple[int, int], tuple]:
    filas = bd._con.execute(
        "SELECT jornada_id, equipo_id, jornada, rival_id, inicio, local FROM calendario"
    )
    return {(f[0], f[1]): tuple(f)[2:] for f in filas}


def test_guardar_ficha_rellena_el_calendario_con_las_jornadas_futuras(bd):
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    bd.guardar_ficha(ficha, T1)

    calendario = _calendario(bd)
    assert len(calendario) == 4
    # Su equipo (3): las tres jornadas de la ficha; local solo en el próximo partido.
    assert calendario[(4050, 3)] == (9, 4, "2026-10-16T19:00:00+00:00", None)
    assert calendario[(4051, 3)] == (10, 15, "2026-10-23T19:00:00+00:00", None)
    assert calendario[(4052, 3)] == (11, 48, "2026-10-30T20:00:00+00:00", 1)
    # El rival del próximo partido (48) queda en la lista como visitante.
    assert calendario[(4052, 48)] == (11, 3, "2026-10-30T20:00:00+00:00", 0)


def test_la_ficha_de_otro_jugador_no_borra_el_local_del_calendario(bd):
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    sin_proximo = dataclasses.replace(ficha, jugador_id=1, proximo_partido=None)
    bd.guardar_ficha(sin_proximo, T1)
    assert _calendario(bd)[(4052, 3)][-1] == 1


# --- Jornadas y estadísticas por jornada ----------------------------------------


def test_guardar_ficha_rellena_las_jornadas(bd):
    assert bd.faltan_jornadas()
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_ficha(ficha, T0)
    bd.guardar_ficha(ficha, T1)

    assert not bd.faltan_jornadas()
    filas = bd._con.execute(
        "SELECT jornada_id, numero, inicio, fin FROM jornadas ORDER BY jornada_id"
    ).fetchall()
    assert [tuple(f) for f in filas] == [
        (4050, 9, "2026-10-16T19:00:00+00:00", "2026-10-19T19:00:00+00:00"),
        (4051, 10, "2026-10-23T19:00:00+00:00", "2026-10-26T20:00:00+00:00"),
        (4052, 11, "2026-10-30T20:00:00+00:00", "2026-11-02T20:00:00+00:00"),
    ]


def _estadisticas(nombre: str = "jornada_titular.json"):
    return _parsear_estadisticas_jornada(datos(nombre))


def test_guardar_estadisticas_es_idempotente_y_se_lee(bd):
    est = _estadisticas()
    bd.guardar_estadisticas(est, T0)
    bd.guardar_estadisticas(est, T1)

    assert contar(bd, "estadisticas_jornada") == 1
    assert bd.estadisticas_de(58954) == [est]
    assert bd.estadisticas_de(1) == []


def test_estadisticas_de_viene_ordenado_y_sin_las_marcadas(bd):
    anterior = dataclasses.replace(_estadisticas(), jornada_id=4050)
    bd.guardar_estadisticas(_estadisticas(), T0)
    bd.guardar_estadisticas(anterior, T0)
    bd.marcar_sin_estadisticas(58954, 4049, T0)
    assert [e.jornada_id for e in bd.estadisticas_de(58954)] == [4050, 4051]


def _puntos(bd, jugador_id: int, *jornadas: int, jugo: int = 1) -> None:
    with bd._con:
        bd._con.executemany(
            "INSERT INTO puntos_jornada (jugador_id, jornada_id, jornada, jugo, "
            "leido_en) VALUES (?, ?, ?, ?, 'a')",
            [(jugador_id, j, j - 4040, jugo) for j in jornadas],
        )


def test_estadisticas_pendientes_orden_exclusiones_y_limite(bd):
    _puntos(bd, 2, 4049, 4050, 4051)
    _puntos(bd, 1, 4050, 4051)
    _puntos(bd, 3, 4051, jugo=0)  # no jugó: no se pide
    assert bd.estadisticas_pendientes() == [
        (1, 4051), (2, 4051), (1, 4050), (2, 4050), (2, 4049),
    ]  # fmt: skip

    bd.guardar_estadisticas(
        dataclasses.replace(_estadisticas(), jugador_id=1, jornada_id=4051), T0
    )
    bd.marcar_sin_estadisticas(2, 4051, T0)
    assert bd.estadisticas_pendientes() == [(1, 4050), (2, 4050), (2, 4049)]
    assert bd.estadisticas_pendientes(limite=2) == [(1, 4050), (2, 4050)]


def test_marcar_sin_estadisticas_es_idempotente(bd):
    bd.marcar_sin_estadisticas(5, 4051, T0)
    bd.marcar_sin_estadisticas(5, 4051, T1)
    fila = bd._con.execute("SELECT * FROM estadisticas_jornada").fetchone()
    assert contar(bd, "estadisticas_jornada") == 1
    assert (fila["sin_datos"], fila["minutos"], fila["puntos"]) == (1, 0, None)


def test_guardar_estadisticas_borra_la_marca_de_sin_datos(bd):
    bd.marcar_sin_estadisticas(58954, 4051, T0)
    bd.guardar_estadisticas(_estadisticas(), T1)
    fila = bd._con.execute("SELECT sin_datos FROM estadisticas_jornada").fetchone()
    assert fila[0] == 0


def test_guardar_equipos_es_idempotente_y_se_lee(bd):
    equipos = [EquipoLaLiga(3, "Barcelona", True), EquipoLaLiga(99, "Antiguo", False)]
    bd.guardar_equipos(equipos, T0)
    bd.guardar_equipos([EquipoLaLiga(3, "FC Barcelona", True)], T1)
    assert bd.equipos() == [
        EquipoLaLiga(3, "FC Barcelona", True),
        EquipoLaLiga(99, "Antiguo", False),
    ]


def test_equipos_sin_calendario_solo_activos_y_desde_la_jornada(bd):
    ficha = _parsear_jugador(datos("ficha_jugador.json"))
    bd.guardar_equipos(
        [
            EquipoLaLiga(3, "Barcelona", True),
            EquipoLaLiga(48, "Alavés", True),
            EquipoLaLiga(7, "Otro", True),
            EquipoLaLiga(99, "Antiguo", False),
        ],
        T0,
    )
    assert bd.equipos_sin_calendario(0) == [3, 7, 48]
    bd.guardar_ficha(ficha, T0)
    assert bd.equipos_sin_calendario(4052) == [7]
    # Desde J10 hay dos jornadas: el Alavés (48) solo tiene la que aportó la ficha
    # de su rival (el próximo partido), así que sigue incompleto.
    assert bd.equipos_sin_calendario(4051) == [7, 48]
    assert bd.equipos_sin_calendario(4053) == [3, 7, 48]
    assert bd.ultima_jornada_jugada() == 4051


def test_jugadores_por_equipo_solo_activos(bd):
    catalogo = [
        dataclasses.replace(j, equipo_id=i % 2 + 1, nombre=f"J{i}")
        for i, j in enumerate(_catalogo_de(3))
    ]
    bd.guardar_jugadores(catalogo, T0)
    bd._con.execute("UPDATE jugadores SET activo = 0 WHERE id = 1002")
    assert bd.jugadores_por_equipo() == {1: [(1000, "J0")], 2: [(1001, "J1")]}


# --- Fuentes externas -----------------------------------------------------------


def _estado(id_externo: str, estado: str = "lesion", **extra) -> EstadoExterno:
    return EstadoExterno(
        "futbolfantasy", id_externo, id_externo.title(), "barcelona", estado, **extra
    )


def test_guardar_estados_externos_idempotente_y_rehace_el_dia(bd):
    galdane = _estado("nil-galdane", "disponible", probabilidad=0.6, vuelta="octubre")
    bd.guardar_estados_externos([galdane, _estado("pedri")], T0)
    bd.guardar_estados_externos([galdane, _estado("pedri")], T0)
    assert contar(bd, "estado_jugador") == 2

    fila = bd._con.execute(
        "SELECT * FROM estado_jugador WHERE id_externo = 'nil-galdane'"
    ).fetchone()
    assert (fila["fecha"], fila["estado"], fila["probabilidad"]) == (
        "2026-10-27",
        "disponible",
        0.6,
    )
    assert fila["vuelta"] == "octubre"
    assert fila["leido_en"] == "2026-10-27T05:10:00+00:00"

    # Pedri se recupera y ya no sale en la lista del mismo día: su fila desaparece.
    bd.guardar_estados_externos([galdane], T1)
    ids = [f[0] for f in bd._con.execute("SELECT id_externo FROM estado_jugador")]
    assert ids == ["nil-galdane"]

    # Otro día: el histórico se conserva.
    bd.guardar_estados_externos([galdane], T1 + timedelta(days=1))
    assert contar(bd, "estado_jugador") == 2


def _alineacion(partido: str, id_externo: str, rol: str = "titular"):
    return AlineacionExterna(
        "futbolfantasy", partido, id_externo, "villarreal", rol, 0.9
    )


def test_guardar_alineaciones_externas_rehace_cada_partido_del_dia(bd):
    a = [_alineacion("1-a-b", "uno"), _alineacion("1-a-b", "dos", "suplente")]
    otro = [_alineacion("2-c-d", "tres")]
    bd.guardar_alineaciones_externas([*a, *otro], T0)
    bd.guardar_alineaciones_externas([*a, *otro], T0)
    assert contar(bd, "alineaciones_probables") == 3

    bd.guardar_alineaciones_externas([_alineacion("1-a-b", "uno")], T1)
    filas = bd._con.execute(
        "SELECT partido_externo, id_externo, rol, probabilidad "
        "FROM alineaciones_probables ORDER BY partido_externo, id_externo"
    ).fetchall()
    assert [tuple(f) for f in filas] == [
        ("1-a-b", "uno", "titular", 0.9),
        ("2-c-d", "tres", "titular", 0.9),
    ]


def test_mapeos_se_guardan_se_actualizan_y_se_leen_por_fuente(bd):
    bd.guardar_mapeo_equipos("futbolfantasy", {"atletico": (2, "manual")}, T0)
    bd.guardar_mapeo_equipos("otra", {"atletico": (9, "automatico")}, T0)
    bd.guardar_mapeo_equipos("futbolfantasy", {"atletico": (3, "manual")}, T1)
    assert bd.mapeo_equipos("futbolfantasy") == {"atletico": 3}
    assert bd.mapeo_equipos("otra") == {"atletico": 9}

    bd.guardar_mapeo_jugadores("futbolfantasy", {"pedri": (31, "exacto", 1.0)}, T0)
    bd.guardar_mapeo_jugadores("futbolfantasy", {"pedri": (31, "exacto", 1.0)}, T1)
    assert bd.mapeo_jugadores("futbolfantasy") == {"pedri": 31}
    assert bd.mapeo_jugadores("otra") == {}
    assert contar(bd, "mapeo_jugadores") == 1


# --- Recomendaciones ----------------------------------------------------------


def _recomendacion(accion="Alinear 4-4-2", tipo="alineacion", score=50.5):
    return Recomendacion(
        tipo=tipo,
        accion=accion,
        jugador_id=14,
        importe=None,
        score=score,
        confianza=0.8,
        factores=(Factor("Capitán x3", 12.2),),
        detalle={"formacion": "4-4-2"},
    )


def test_guardar_recomendaciones_guarda_factores_e_inputs(bd):
    inputs = {
        "precio_punto": {"euros_por_punto": 250_000},
        "jugadores": {1: {"ep": 4.5}},
    }
    bd.guardar_recomendaciones([_recomendacion()], T0, inputs)
    fila = bd._con.execute("SELECT * FROM recomendaciones").fetchone()
    assert fila["fecha"] == "2026-10-27"
    assert (fila["tipo"], fila["jugador_id"], fila["importe"]) == (
        "alineacion",
        14,
        None,
    )
    assert fila["accion"] == "Alinear 4-4-2"
    assert fila["score"] == 50.5
    assert json.loads(fila["explicacion_json"]) == [
        {"descripcion": "Capitán x3", "aporte": 12.2}
    ]
    assert json.loads(fila["inputs_json"])["jugadores"]["1"]["ep"] == 4.5


def test_guardar_recomendaciones_es_idempotente_y_respeta_otros_tipos(bd):
    bd.guardar_recomendaciones([_recomendacion(tipo="puja")], T0, {})
    bd.guardar_recomendaciones([_recomendacion()], T0, {})
    bd.guardar_recomendaciones([_recomendacion("Alinear 3-5-2", score=51.0)], T1, {})
    filas = bd._con.execute("SELECT tipo, accion FROM recomendaciones ORDER BY id")
    assert [(f["tipo"], f["accion"]) for f in filas] == [
        ("puja", "Alinear 4-4-2"),
        ("alineacion", "Alinear 3-5-2"),
    ]
    # Otro día no borra las del anterior.
    bd.guardar_recomendaciones([_recomendacion()], T0 + timedelta(days=1), {})
    assert contar(bd, "recomendaciones") == 3


def test_guardar_recomendaciones_no_borra_las_ya_evaluadas(bd):
    bd.guardar_recomendaciones([_recomendacion()], T0, {})
    bd._con.execute(
        "INSERT INTO resultado_recomendaciones (recomendacion_id) VALUES (1)"
    )
    bd.guardar_recomendaciones([_recomendacion("Alinear 3-5-2")], T1, {})
    assert contar(bd, "recomendaciones") == 2


def test_guardar_sin_recomendaciones_no_hace_nada(bd):
    bd.guardar_recomendaciones([_recomendacion()], T0, {})
    bd.guardar_recomendaciones([], T1, {})
    assert contar(bd, "recomendaciones") == 1


def test_valores_cambiados_compara_con_la_ultima_lectura_aunque_no_sea_ayer(bd):
    def leer(dia, valor):
        jugador = JugadorCatalogo(
            1, "J", "DEL", 10, valor, valor, 0, 0.0, "ok", None, None
        )
        momento = datetime(2026, 11, dia, 8, tzinfo=UTC)
        bd.guardar_jugadores([jugador], momento)
        bd.guardar_valores_catalogo([jugador], momento)

    leer(3, 1_000_000)
    # Del 4 y el 5 no hay lectura (equipo apagado); el 6 Mister ya ha actualizado.
    leer(6, 1_100_000)
    assert bd.valores_cambiados(date(2026, 11, 6)) == 1
    # Sin cambio respecto a la última lectura: aún no ha actualizado.
    leer(7, 1_100_000)
    assert bd.valores_cambiados(date(2026, 11, 7)) == 0


def test_migracion_9_anade_las_columnas_de_la_evaluacion(bd):
    columnas = {
        f[1] for f in bd._con.execute("PRAGMA table_info(resultado_recomendaciones)")
    }
    assert {"delta_valor_1d", "delta_valor_3d", "ganaria", "evaluado_en"} <= columnas


def test_los_resultados_se_rehacen_sin_duplicar(bd):
    from logic.evaluacion import ResultadoRecomendacion

    bd._con.execute(
        "INSERT INTO recomendaciones (id, fecha, tipo, jugador_id, accion, importe, "
        "score, explicacion_json, inputs_json) VALUES (1, '2026-11-02', 'puja', 7, "
        "'pujar', 1000000, 1.0, '[]', ?)",
        (json.dumps({"fecha_corte": "2026-11-02T07:00:00+00:00"}),),
    )
    (r,) = bd.recomendaciones_desde(date(2026, 11, 1))
    assert r["fecha_corte"] == datetime(2026, 11, 2, 7, tzinfo=UTC)
    momento = datetime(2026, 11, 3, tzinfo=UTC)
    bd.guardar_resultados([ResultadoRecomendacion(1, seguida=None)], momento)
    bd.guardar_resultados(
        [ResultadoRecomendacion(1, seguida=True, delta_valor_1d=50, ganaria=False)],
        momento,
    )
    (fila,) = bd.resultados_desde(date(2026, 11, 1))
    assert (fila["seguida"], fila["delta_valor_1d"], fila["ganaria"]) == (
        True,
        50,
        False,
    )


def test_migracion_10_liga_sin_fijar_hasta_la_primera_recogida(tmp_path, monkeypatch):
    ruta = tmp_path / "mister.db"
    monkeypatch.setattr(database, "MIGRACIONES", MIGRACIONES[:9])
    with BaseDatos(ruta) as bd:
        assert bd.version == 9
    monkeypatch.undo()
    with BaseDatos(ruta) as bd:
        assert bd.version == len(MIGRACIONES)
        assert bd.liga() is None
        assert bd.mi_id() is None
        ahora = datetime(2026, 11, 6, 9, tzinfo=UTC)
        bd.fijar_liga(800001, 900001, ahora)
        bd.fijar_liga(800002, 900050, ahora)  # una sola fila: se sustituye
        assert bd.liga() == {
            "id_community": 800002,
            "manager_id": 900050,
            "desde": ahora,
        }
        assert bd._con.execute("SELECT COUNT(*) FROM liga").fetchone()[0] == 1


def test_el_once_recomendado_se_guarda_y_se_lee(bd):
    rec = dataclasses.replace(
        _recomendacion(),
        detalle={"formacion": "4-4-2", "titulares": [1, 2], "multiplicador": 3.0},
    )
    bd.guardar_recomendaciones([rec], T0, {"fecha_corte": T0.isoformat()})
    (leida,) = bd.alineaciones_recomendadas(T0.date())
    assert leida["capitan_id"] == 14
    assert leida["fecha_corte"] == T0
    assert leida["detalle"]["titulares"] == [1, 2]
    # Las de antes de la migración 12 no tienen detalle.
    bd._con.execute("UPDATE recomendaciones SET detalle_json = NULL")
    assert bd.alineaciones_recomendadas(T0.date())[0]["detalle"] is None


def test_liga_bien_segun_recogidas(bd):
    assert bd.liga_bien_segun_recogidas() is None
    i = bd.iniciar_ejecucion("vigilar", T0)
    bd.terminar_ejecucion(i, T0, "error", 1, "LigaDistinta: otra liga")
    assert bd.liga_bien_segun_recogidas() is False
    i = bd.iniciar_ejecucion("vigilar", T1)
    bd.terminar_ejecucion(i, T1 + timedelta(minutes=1), "error", 1, "TokenCaducado")
    assert bd.liga_bien_segun_recogidas() is False  # no dice nada de la liga
    i = bd.iniciar_ejecucion("vigilar", T1 + timedelta(hours=1))
    bd.terminar_ejecucion(i, T1 + timedelta(hours=1), "ok", 5, None)
    assert bd.liga_bien_segun_recogidas() is True


def test_el_backfill_no_cuenta_como_recogida(bd):
    """Solo baja jugadores: con él, el menú decía "todo listo" sin datos de la liga."""
    hora = datetime(2026, 12, 25, 10, tzinfo=UTC)
    bd.terminar_ejecucion(bd.iniciar_ejecucion("backfill", hora), hora, "ok", 1)
    assert bd.ultima_recogida_buena() is None
    assert bd.liga_bien_segun_recogidas() is True  # la liga sí la ha comprobado
    bd.terminar_ejecucion(bd.iniciar_ejecucion("recoger", hora), hora, "ok", 1)
    assert bd.ultima_recogida_buena() == hora
