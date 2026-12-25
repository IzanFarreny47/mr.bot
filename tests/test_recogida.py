import dataclasses
import logging
from datetime import UTC, datetime

import pytest

import main
from core.api_client import (
    ContratoRoto,
    LimitePeticiones,
    _parsear_catalogo,
    _parsear_clasificacion,
    _parsear_estadisticas_jornada,
    _parsear_feed,
    _parsear_jugador,
    _parsear_mercado,
    _parsear_ofertas_recibidas,
    _parsear_plantilla,
)
from core.database import BaseDatos
from core.liga import LigaDistinta
from core.models import AlineacionExterna, EquipoLaLiga, EstadoExterno, Saldo
from core.recogida import backfill, recoger, recoger_valores
from core.sources import futbolfantasy
from core.sources.base import FuenteNoDisponible
from tests.util import contar, datos, texto

AHORA = datetime(2026, 10, 27, 5, 10, tzinfo=UTC)
CONFIG = {
    "liga": {"proteccion_clausula_dias": 1},
    "recogida": {"max_fichas": 2, "max_estadisticas": 60},
    "epocas": {"fraccion_reinicio": 0.5, "dias_aviso": 7},
}


class ClienteFalso:
    """Imita a MisterClient con los fixtures; corta tras `fichas_maximas` fichas."""

    def __init__(self, fichas_maximas: int | None = None) -> None:
        self.manager_id = 900008
        self.liga_id = 800001
        self._peticiones = 0
        self.fichas_maximas = fichas_maximas
        self.fichas_pedidas: list[int] = []
        self.desde_feed: list[datetime | None] = []
        self.equipos_pedidos: list[int] = []
        self.pidio_mi_equipo = 0
        self.fichas_rotas: set[int] = set()
        self.equipos: list[EquipoLaLiga] = []
        self._ficha = _parsear_jugador(datos("ficha_jugador.json"))
        self.estadisticas_maximas: int | None = None
        self.estadisticas_pedidas: list[tuple[int, int]] = []
        self.sin_estadisticas: set[tuple[int, int]] = set()  # Mister dice 400
        self.estadisticas_rotas: set[tuple[int, int]] = set()
        self.ofertas_rotas = False

    def get_ofertas_recibidas(self):
        if self.ofertas_rotas:
            raise ContratoRoto("ofertas recibidas", "KeyError: 'bid'")
        return _parsear_ofertas_recibidas(datos("ofertas_recibidas.json"))

    def get_estadisticas_jornada(self, jugador_id, jornada_id):
        if (
            self.estadisticas_maximas is not None
            and len(self.estadisticas_pedidas) >= self.estadisticas_maximas
        ):
            raise LimitePeticiones("tope")
        par = (jugador_id, jornada_id)
        self.estadisticas_pedidas.append(par)
        if par in self.estadisticas_rotas:
            raise ContratoRoto("estadísticas de jornada", "KeyError: 'id_match'")
        if par in self.sin_estadisticas:
            return None
        return dataclasses.replace(
            _parsear_estadisticas_jornada(datos("jornada_titular.json")),
            jugador_id=jugador_id,
            jornada_id=jornada_id,
        )

    def get_todos_los_jugadores(self):
        return _parsear_catalogo(datos("lista_jugadores.json"))

    def get_jugador(self, jugador_id):
        if (
            self.fichas_maximas is not None
            and len(self.fichas_pedidas) >= self.fichas_maximas
        ):
            raise LimitePeticiones("tope")
        self.fichas_pedidas.append(jugador_id)
        if jugador_id in self.fichas_rotas:
            raise ContratoRoto("ficha de jugador", "KeyError: 'value'")
        catalogo = {j.jugador_id: j for j in self.get_todos_los_jugadores()}
        return dataclasses.replace(
            self._ficha,
            jugador_id=jugador_id,
            puntos=catalogo[jugador_id].puntos,
            equipo_id=catalogo[jugador_id].equipo_id,
            nombre=catalogo[jugador_id].nombre,
        )

    def get_equipos(self):
        return self.equipos

    def get_mercado(self):
        return _parsear_mercado(texto("mercado.html"))

    def get_clasificacion(self):
        return _parsear_clasificacion(texto("clasificacion.html"))

    def get_equipo_manager(self, manager_id):
        self.equipos_pedidos.append(manager_id)
        plantilla = _parsear_plantilla(datos("perfil_manager.json"))
        return dataclasses.replace(plantilla, manager_id=manager_id)

    def get_mi_equipo(self):
        self.pidio_mi_equipo += 1
        plantilla = self.get_equipo_manager(self.manager_id)
        return dataclasses.replace(
            plantilla,
            saldo=Saldo(actual=3000000, futuro=3000000, deuda_maxima=25000000),
        )

    def get_feed(self, desde=None):
        self.desde_feed.append(desde)
        return _parsear_feed(datos("feed_pagina.json"))


def _fichas_leidas(bd: BaseDatos) -> int:
    return bd._con.execute(
        "SELECT COUNT(*) FROM jugadores WHERE ficha_leida_en IS NOT NULL"
    ).fetchone()[0]


def test_backfill_se_corta_y_se_reanuda_sin_repetir_fichas(bd):
    primero = ClienteFalso(fichas_maximas=2)
    resumen = backfill(primero, bd, ahora=lambda: AHORA)
    assert (resumen.descargados, resumen.pendientes, resumen.completo) == (2, 1, False)
    assert contar(bd, "jugadores") == 3
    assert _fichas_leidas(bd) == 2

    segundo = ClienteFalso()
    resumen = backfill(segundo, bd, ahora=lambda: AHORA)
    assert (resumen.descargados, resumen.pendientes, resumen.completo) == (1, 0, True)
    assert not set(segundo.fichas_pedidas) & set(primero.fichas_pedidas)
    assert _fichas_leidas(bd) == 3

    tercero = ClienteFalso()
    assert backfill(tercero, bd, ahora=lambda: AHORA).descargados == 0
    assert tercero.fichas_pedidas == []


def test_una_ficha_ilegible_no_para_el_backfill(bd):
    cliente = ClienteFalso()
    rota = cliente.get_todos_los_jugadores()[0].jugador_id
    cliente.fichas_rotas = {rota}
    resumen = backfill(cliente, bd, ahora=lambda: AHORA)
    assert (resumen.descargados, resumen.pendientes, resumen.completo) == (2, 1, False)
    assert rota in bd.fichas_pendientes(cliente.get_todos_los_jugadores())  # reintento


def test_recoger_llena_todas_las_tablas_con_tope_de_fichas(bd):
    cliente = ClienteFalso()
    resumen = recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)

    assert resumen.jugadores == 3
    assert resumen.mercado == 2
    assert resumen.managers == 3
    assert resumen.plantillas == 2  # el manager inactivo no se pide
    assert resumen.eventos == 3
    assert resumen.fichas == 2
    assert resumen.fichas_pendientes == 1
    assert resumen.completo is True

    assert cliente.pidio_mi_equipo == 1
    assert cliente.equipos_pedidos == [900005, 900008]
    assert 900009 not in cliente.equipos_pedidos
    assert contar(bd, "mercado_snapshot") == 2
    assert contar(bd, "clasificacion_snapshot") == 3
    assert contar(bd, "plantillas_snapshot") == 4
    assert contar(bd, "valores_historicos") > 3
    assert contar(bd, "eventos_liga") == 1
    saldos = bd._con.execute("SELECT manager_id FROM saldo_snapshot").fetchall()
    assert [f["manager_id"] for f in saldos] == [900008]


def test_recoger_guarda_las_ofertas_recibidas(bd):
    resumen = recoger(ClienteFalso(), bd, CONFIG, ahora=lambda: AHORA)

    assert resumen.ofertas == 1
    (oferta,) = bd.ofertas_pendientes_hasta(AHORA)
    assert (oferta["jugador_id"], oferta["importe"]) == (48657, 21318000)
    assert oferta["vista_en"] == AHORA


def test_recoger_con_ofertas_ilegibles_sigue_sin_ellas(bd, caplog):
    cliente = ClienteFalso()
    cliente.ofertas_rotas = True
    with caplog.at_level(logging.WARNING):
        resumen = recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)

    assert resumen.ofertas == 0
    assert contar(bd, "ofertas_recibidas") == 0
    assert "ofertas recibidas ilegibles" in caplog.text
    assert resumen.completo is True
    assert contar(bd, "eventos_liga") == 1  # lo que va después se recoge igual


def test_recoger_pide_el_feed_desde_la_ultima_fecha_guardada(bd):
    cliente = ClienteFalso()
    recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)
    recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)

    assert cliente.desde_feed[0] is None
    assert cliente.desde_feed[1] == datetime(2026, 10, 21, 15, 24, 57, tzinfo=UTC)
    assert contar(bd, "eventos_liga") == 1


def test_recoger_sin_cambios_de_puntos_no_pide_fichas(bd):
    config = {**CONFIG, "recogida": {"max_fichas": 10, "max_estadisticas": 60}}
    recoger(ClienteFalso(), bd, config, ahora=lambda: AHORA)
    segundo = ClienteFalso()
    resumen = recoger(segundo, bd, config, ahora=lambda: AHORA)
    assert segundo.fichas_pedidas == []
    assert (resumen.fichas, resumen.fichas_pendientes) == (0, 0)


def test_recoger_con_limite_en_fichas_no_falla_y_queda_incompleto(bd):
    cliente = ClienteFalso(fichas_maximas=1)
    resumen = recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)
    assert resumen.completo is False
    assert resumen.fichas == 1
    assert resumen.fichas_pendientes == 2
    assert contar(bd, "plantillas_snapshot") == 4  # lo anterior queda guardado


def test_recoger_propaga_el_limite_en_pasos_previos(bd):
    class SinMercado(ClienteFalso):
        def get_mercado(self):
            raise LimitePeticiones("tope")

    with pytest.raises(LimitePeticiones):
        recoger(SinMercado(), bd, CONFIG, ahora=lambda: AHORA)
    assert contar(bd, "jugadores") == 3  # el catálogo ya estaba guardado


def test_backfill_baja_las_estadisticas_pendientes(bd):
    cliente = ClienteFalso()
    resumen = backfill(cliente, bd, ahora=lambda: AHORA)

    # Cada ficha del fixture trae una jornada jugada (J9, id 4050).
    assert len(cliente.estadisticas_pedidas) == 3
    assert {j for _, j in cliente.estadisticas_pedidas} == {4050}
    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (3, 0)
    assert resumen.completo is True
    assert contar(bd, "estadisticas_jornada") == 3
    assert not bd.faltan_jornadas()


def test_backfill_sin_estadisticas_solo_baja_fichas(bd):
    cliente = ClienteFalso()
    resumen = backfill(cliente, bd, con_estadisticas=False, ahora=lambda: AHORA)
    assert cliente.fichas_pedidas and cliente.estadisticas_pedidas == []
    assert resumen.completo and resumen.descargados > 0


def test_backfill_de_estadisticas_se_corta_y_se_reanuda_sin_repetir(bd):
    primero = ClienteFalso()
    primero.estadisticas_maximas = 2
    resumen = backfill(primero, bd, ahora=lambda: AHORA)
    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (2, 1)
    assert resumen.completo is False

    segundo = ClienteFalso()
    resumen = backfill(segundo, bd, ahora=lambda: AHORA)
    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (1, 0)
    assert resumen.completo is True
    assert not set(segundo.estadisticas_pedidas) & set(primero.estadisticas_pedidas)
    assert segundo.fichas_pedidas == []

    tercero = ClienteFalso()
    backfill(tercero, bd, ahora=lambda: AHORA)
    assert tercero.estadisticas_pedidas == []


def test_un_400_marca_sin_datos_y_no_se_vuelve_a_pedir(bd):
    cliente = ClienteFalso()
    rota = cliente.get_todos_los_jugadores()[0].jugador_id
    cliente.sin_estadisticas = {(rota, 4050)}
    resumen = backfill(cliente, bd, ahora=lambda: AHORA)

    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (3, 0)
    fila = bd._con.execute(
        "SELECT sin_datos, minutos FROM estadisticas_jornada WHERE jugador_id = ?",
        (rota,),
    ).fetchone()
    assert tuple(fila) == (1, 0)

    otro = ClienteFalso()
    backfill(otro, bd, ahora=lambda: AHORA)
    assert otro.estadisticas_pedidas == []


def test_estadisticas_ilegibles_se_saltan_y_se_reintentan(bd):
    cliente = ClienteFalso()
    rota = cliente.get_todos_los_jugadores()[0].jugador_id
    cliente.estadisticas_rotas = {(rota, 4050)}
    resumen = backfill(cliente, bd, ahora=lambda: AHORA)
    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (2, 1)
    assert resumen.completo is False
    assert bd.estadisticas_pendientes() == [(rota, 4050)]


def test_recoger_respeta_max_estadisticas(bd):
    cliente = ClienteFalso()
    recogida = {"max_fichas": 10, "max_estadisticas": 2}
    config = {**CONFIG, "recogida": recogida}
    resumen = recoger(cliente, bd, config, ahora=lambda: AHORA)

    assert len(cliente.estadisticas_pedidas) == 2
    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (2, 1)

    resumen = recoger(cliente, bd, config, ahora=lambda: AHORA)
    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (1, 0)
    assert len(set(cliente.estadisticas_pedidas)) == 3  # sin repetir


def test_recoger_con_limite_en_estadisticas_no_falla(bd):
    cliente = ClienteFalso()
    cliente.estadisticas_maximas = 1
    resumen = recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)
    # CONFIG solo baja 2 fichas, así que solo hay 2 jornadas jugadas guardadas.
    assert (resumen.estadisticas, resumen.estadisticas_pendientes) == (1, 1)
    assert contar(bd, "plantillas_snapshot") == 4


def test_si_faltan_jornadas_se_baja_una_ficha(bd):
    cliente = ClienteFalso()
    sin_fichas = {"max_fichas": 0, "max_estadisticas": 0}
    recoger(cliente, bd, {**CONFIG, "recogida": sin_fichas}, ahora=lambda: AHORA)
    assert len(cliente.fichas_pedidas) == 1  # solo la de `jornadas`
    assert not bd.faltan_jornadas()

    recoger(cliente, bd, {**CONFIG, "recogida": sin_fichas}, ahora=lambda: AHORA)
    assert len(cliente.fichas_pedidas) == 1  # ya no hace falta


def test_main_sin_token_devuelve_1(monkeypatch, capsys):
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("MISTER_REFRESH_TOKEN", raising=False)
    assert main.main(["recoger"]) == 1
    assert "MISTER_REFRESH_TOKEN" in capsys.readouterr().err


def test_combinar_config_rellena_las_secciones_que_faltan():
    from core.config import combinar_config

    base = {
        "api": {"pausa_min_s": 1.0, "timeout_s": 20},
        "recogida": {"max_fichas": 40},
    }
    propia = {"api": {"pausa_min_s": 5.0}}
    assert combinar_config(base, propia) == {
        "api": {"pausa_min_s": 5.0, "timeout_s": 20},
        "recogida": {"max_fichas": 40},
    }


# --- Equipos y calendario ------------------------------------------------------

EQUIPOS = [
    EquipoLaLiga(2, "Atlético de Madrid", True),
    EquipoLaLiga(9, "Villarreal", True),
    EquipoLaLiga(48, "Alavés", True),
    EquipoLaLiga(99, "Antiguo", False),
]


def test_recoger_guarda_los_equipos_y_completa_el_calendario_con_fichas(bd):
    cliente = ClienteFalso()
    cliente.equipos = EQUIPOS
    config = {**CONFIG, "recogida": {"max_fichas": 10, "max_estadisticas": 60}}
    resumen = recoger(cliente, bd, config, ahora=lambda: AHORA)

    assert bd.equipos() == EQUIPOS
    # Alavés (48) ya salió como rival en la ficha del Atlético: no pide la suya.
    assert cliente.fichas_pedidas == [1385821, 48203, 11697]
    assert bd.equipos_sin_calendario(4052) == []
    assert (resumen.fichas, resumen.fichas_pendientes) == (3, 0)
    assert resumen.completo is True


def test_el_calendario_cuenta_dentro_del_tope_de_fichas(bd):
    cliente = ClienteFalso()
    cliente.equipos = EQUIPOS
    resumen = recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)  # tope 2

    assert len(cliente.fichas_pedidas) == 2
    assert (resumen.fichas, resumen.fichas_pendientes) == (2, 1)


def test_el_calendario_sin_peticiones_deja_la_recogida_incompleta(bd):
    cliente = ClienteFalso(fichas_maximas=0)
    cliente.equipos = EQUIPOS
    resumen = recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)
    assert resumen.completo is False
    assert contar(bd, "plantillas_snapshot") == 4


def test_el_calendario_prueba_otro_jugador_si_la_ficha_esta_rota(bd):
    cliente = ClienteFalso()
    cliente.equipos = EQUIPOS[:1]
    cliente.fichas_rotas = {48203}
    cliente.get_todos_los_jugadores = lambda: _con_dos_del_atletico()
    recogida = {"max_fichas": 10, "max_estadisticas": 60}
    recoger(cliente, bd, {**CONFIG, "recogida": recogida}, ahora=lambda: AHORA)
    assert cliente.fichas_pedidas[:2] == [48203, 1385821]
    assert bd.equipos_sin_calendario(4052) == []


def _con_dos_del_atletico():
    catalogo = _parsear_catalogo(datos("lista_jugadores.json"))
    return [catalogo[0], dataclasses.replace(catalogo[1], equipo_id=2), catalogo[2]]


# --- Fuentes externas -----------------------------------------------------------

FUENTES = {
    "futbolfantasy": {
        "activa": True,
        "alineaciones": True,
        "pausa_s": 0,
        "user_agent": "mister-bot/prueba",
    },
    "mapeo": {"umbral_similitud": 0.85},
}
PARTIDOS = ["https://www.futbolfantasy.com/partidos/1-villarreal-atletico"]
FF = futbolfantasy.FUENTE


def _estado(id_externo: str, nombre: str, equipo: str) -> EstadoExterno:
    return EstadoExterno(FF, id_externo, nombre, equipo, "lesion", 0.0)


ESTADOS = [
    _estado("joel-quiros", "Joel Quirós", "atletico"),  # equipo: solo manual
    _estado("marcel-olle", "Ramon Ollé", "villarreal"),  # acento distinto
    _estado("desconocido-x", "Desconocido X", "villarreal"),  # no está en Mister
    _estado("pepe", "Pepe", "mallorca"),  # equipo que no existe en Mister
    _estado("boyesito", "Boyesito", "alaves"),  # apodo: solo por el manual
]
ALINEACIONES = [
    AlineacionExterna(FF, "1-villarreal-atletico", "marcel-olle", "villarreal",
                      "titular", 0.9),
    AlineacionExterna(FF, "1-villarreal-atletico", "joel-quiros", "atletico",
                      "suplente", 0.3),
]  # fmt: skip


@pytest.fixture
def ruta_manual(tmp_path):
    ruta = tmp_path / "mapeo_manual.yaml"
    ruta.write_text(
        "equipos:\n  futbolfantasy:\n    atletico: 2\n"
        "jugadores:\n  futbolfantasy:\n    boyesito: 11697\n",
        encoding="utf-8",
    )
    return ruta


def _recoger_con_fuente(bd, ruta_manual, **cambios):
    cliente = ClienteFalso()
    cliente.equipos = EQUIPOS
    config = {**CONFIG, "fuentes": {**FUENTES, **cambios}}
    return recoger(
        cliente, bd, config, ahora=lambda: AHORA, ruta_mapeo_manual=ruta_manual
    )


def test_recoger_con_futbolfantasy_guarda_estados_alineaciones_y_mapeos(
    bd, monkeypatch, ruta_manual, caplog
):
    pedidas = []
    monkeypatch.setattr(
        futbolfantasy, "obtener_estados", lambda sesion, pausa: (ESTADOS, PARTIDOS)
    )

    def alineaciones(sesion, urls, pausa):
        pedidas.append(urls)
        return ALINEACIONES

    monkeypatch.setattr(futbolfantasy, "obtener_alineaciones", alineaciones)

    with caplog.at_level(logging.WARNING):
        resumen = _recoger_con_fuente(bd, ruta_manual)

    assert pedidas == [PARTIDOS]
    assert resumen.estados_externos == 5
    assert resumen.alineaciones_externas == 2
    assert resumen.fuentes_caidas == ()
    assert contar(bd, "estado_jugador") == 5
    assert contar(bd, "alineaciones_probables") == 2

    # Equipos: "atletico" por el manual, "villarreal" y "alaves" por nombre.
    assert bd.mapeo_equipos(FF) == {"atletico": 2, "villarreal": 9, "alaves": 48}
    # Jugadores: Ordaz (equipo manual), Ollé (acento) y Boyé (apodo manual).
    assert bd.mapeo_jugadores(FF) == {
        "joel-quiros": 1385821,
        "marcel-olle": 48203,
        "boyesito": 11697,
    }
    # Sin emparejar: el equipo "mallorca" y el jugador "desconocido-x".
    assert resumen.sin_emparejar == 2
    assert "mallorca" in caplog.text
    assert "desconocido-x" in caplog.text


def test_recoger_con_futbolfantasy_es_idempotente_y_respeta_lo_guardado(
    bd, monkeypatch, ruta_manual
):
    monkeypatch.setattr(
        futbolfantasy, "obtener_estados", lambda sesion, pausa: (ESTADOS, PARTIDOS)
    )
    monkeypatch.setattr(
        futbolfantasy, "obtener_alineaciones", lambda sesion, urls, pausa: ALINEACIONES
    )
    _recoger_con_fuente(bd, ruta_manual)
    bd.guardar_mapeo_jugadores(FF, {"marcel-olle": (999, "exacto", 1.0)}, AHORA)
    resumen = _recoger_con_fuente(bd, ruta_manual)

    assert contar(bd, "estado_jugador") == 5
    assert contar(bd, "alineaciones_probables") == 2
    assert bd.mapeo_jugadores(FF)["marcel-olle"] == 999  # lo guardado no se recalcula
    assert resumen.sin_emparejar == 2


def test_recoger_sin_alineaciones_activas_no_pide_los_partidos(
    bd, monkeypatch, ruta_manual
):
    monkeypatch.setattr(
        futbolfantasy, "obtener_estados", lambda sesion, pausa: (ESTADOS, PARTIDOS)
    )

    def no_debe_llamarse(*args):
        raise AssertionError("no se piden alineaciones")

    monkeypatch.setattr(futbolfantasy, "obtener_alineaciones", no_debe_llamarse)
    ajustes = {**FUENTES["futbolfantasy"], "alineaciones": False}
    resumen = _recoger_con_fuente(bd, ruta_manual, futbolfantasy=ajustes)
    assert (resumen.estados_externos, resumen.alineaciones_externas) == (5, 0)


def test_recoger_con_la_fuente_caida_termina_bien_y_lo_dice(
    bd, monkeypatch, ruta_manual, caplog
):
    def caida(sesion, pausa):
        raise FuenteNoDisponible(FF, "HTTP 503")

    monkeypatch.setattr(futbolfantasy, "obtener_estados", caida)
    with caplog.at_level(logging.WARNING):
        resumen = _recoger_con_fuente(bd, ruta_manual)

    assert resumen.fuentes_caidas == (FF,)
    assert (resumen.estados_externos, resumen.alineaciones_externas) == (0, 0)
    assert resumen.jugadores == 3  # la recogida de Mister está completa
    assert contar(bd, "plantillas_snapshot") == 4
    assert contar(bd, "estado_jugador") == 0
    assert "HTTP 503" in caplog.text


def test_si_solo_fallan_las_alineaciones_se_conservan_los_estados(
    bd, monkeypatch, ruta_manual
):
    monkeypatch.setattr(
        futbolfantasy, "obtener_estados", lambda sesion, pausa: (ESTADOS, PARTIDOS)
    )

    def caida(sesion, urls, pausa):
        raise FuenteNoDisponible(FF, "ningún partido legible")

    monkeypatch.setattr(futbolfantasy, "obtener_alineaciones", caida)
    resumen = _recoger_con_fuente(bd, ruta_manual)
    assert resumen.fuentes_caidas == (FF,)
    assert resumen.estados_externos == 5
    assert contar(bd, "estado_jugador") == 5
    assert bd.mapeo_jugadores(FF)["marcel-olle"] == 48203


def test_con_la_fuente_desactivada_no_se_llama(bd, monkeypatch, ruta_manual):
    def no_debe_llamarse(*args):
        raise AssertionError("fuente desactivada")

    monkeypatch.setattr(futbolfantasy, "obtener_estados", no_debe_llamarse)
    monkeypatch.setattr(futbolfantasy, "obtener_alineaciones", no_debe_llamarse)
    ajustes = {**FUENTES["futbolfantasy"], "activa": False}
    resumen = _recoger_con_fuente(bd, ruta_manual, futbolfantasy=ajustes)
    assert resumen.fuentes_caidas == ()
    assert (resumen.estados_externos, resumen.sin_emparejar) == (0, 0)
    assert contar(bd, "mapeo_equipos") == 0


def test_recoger_en_otra_liga_no_guarda_nada(bd):
    recoger(ClienteFalso(), bd, CONFIG, ahora=lambda: AHORA)
    antes = contar(bd, "mercado_snapshot"), contar(bd, "valores_historicos")
    otra = ClienteFalso()
    otra.liga_id = 800002
    with pytest.raises(LigaDistinta):
        recoger(otra, bd, CONFIG, ahora=lambda: AHORA)
    with pytest.raises(LigaDistinta):
        backfill(otra, bd, ahora=lambda: AHORA)
    with pytest.raises(LigaDistinta):
        recoger_valores(otra, bd, ahora=lambda: AHORA)
    assert (contar(bd, "mercado_snapshot"), contar(bd, "valores_historicos")) == antes
    assert otra.fichas_pedidas == [] and otra.desde_feed == []


def test_main_recoger_en_otra_liga_avisa_como_las_tareas(monkeypatch, tmp_path, capsys):
    ruta = tmp_path / "mister.db"
    with BaseDatos(ruta) as bd:
        bd.fijar_liga(800001, 900008, AHORA)
    avisos = []
    notifier = type("N", (), {"avisar": lambda self, bd, a: avisos.append(a)})()
    otra = ClienteFalso()
    otra.liga_id = 800002
    otra.peticiones = 1
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("MISTER_REFRESH_TOKEN", "x")
    monkeypatch.setattr(main, "ruta_bd", lambda: ruta)
    monkeypatch.setattr(main, "_crear_cliente", lambda *a: otra)
    monkeypatch.setattr(main.Notifier, "desde_entorno", lambda c: notifier)
    assert main.main(["recoger"]) == 3
    assert "otra liga" in capsys.readouterr().err
    assert [a.clave for a in avisos] == ["error:liga"]
    assert avisos[0].firma is not None
    with BaseDatos(ruta) as bd:  # el menú se entera de que la liga no está bien
        assert bd.liga_bien_segun_recogidas() is False


def test_recoger_detecta_el_reinicio_de_la_liga(bd):
    cliente = ClienteFalso()
    assert recoger(cliente, bd, CONFIG, ahora=lambda: AHORA).reinicio is False
    a_cero = [
        dataclasses.replace(m, puntos=0) for m in ClienteFalso().get_clasificacion()
    ]
    cliente.get_clasificacion = lambda: a_cero
    despues = AHORA.replace(day=28)
    assert recoger(cliente, bd, CONFIG, ahora=lambda: despues).reinicio is True
    assert bd.inicio_epoca() == despues
    assert recoger(cliente, bd, CONFIG, ahora=lambda: despues).reinicio is False


@pytest.mark.parametrize("todas", [False, True])
def test_la_plantilla_ilegible_de_un_rival_no_deja_sin_informe(bd, todas, caplog):
    class Rota(ClienteFalso):
        def get_clasificacion(self):
            managers = super().get_clasificacion()
            rival = next(
                m for m in managers if m.activo and m.manager_id != self.manager_id
            )
            return [*managers, dataclasses.replace(rival, manager_id=900099)]

        def get_equipo_manager(self, manager_id):
            otras = {m for m in self.equipos_pedidos if m != self.manager_id}
            if manager_id != self.manager_id and (todas or not otras):
                self.equipos_pedidos.append(manager_id)
                raise ContratoRoto("perfil de manager", "KeyError: 'clause'")
            return super().get_equipo_manager(manager_id)

    if todas:  # no es un dato suelto: ha cambiado la respuesta
        with pytest.raises(ContratoRoto):
            recoger(Rota(), bd, CONFIG, ahora=lambda: AHORA)
        return
    resumen = recoger(Rota(), bd, CONFIG, ahora=lambda: AHORA)
    assert not resumen.completo and resumen.plantillas > 1
    assert "plantilla de un rival ilegible" in caplog.text
