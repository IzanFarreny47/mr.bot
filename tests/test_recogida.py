import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import main
from core.api_client import (
    ContratoRoto,
    LimitePeticiones,
    _parsear_catalogo,
    _parsear_clasificacion,
    _parsear_feed,
    _parsear_jugador,
    _parsear_mercado,
    _parsear_plantilla,
)
from core.database import BaseDatos
from core.models import Saldo
from core.recogida import backfill, recoger

FIXTURES = Path(__file__).parent / "fixtures" / "mister"
AHORA = datetime(2026, 10, 27, 5, 10, tzinfo=UTC)
CONFIG = {"liga": {"proteccion_clausula_dias": 1}, "recogida": {"max_fichas": 2}}


def _texto(nombre: str) -> str:
    return (FIXTURES / nombre).read_text(encoding="utf-8")


def _datos(nombre: str):
    return json.loads(_texto(nombre))["data"]


class ClienteFalso:
    """Imita a MisterClient con los fixtures; corta tras `fichas_maximas` fichas."""

    def __init__(self, fichas_maximas: int | None = None) -> None:
        self.manager_id = 900008
        self._peticiones = 0
        self.fichas_maximas = fichas_maximas
        self.fichas_pedidas: list[int] = []
        self.desde_feed: list[datetime | None] = []
        self.equipos_pedidos: list[int] = []
        self.pidio_mi_equipo = 0
        self.fichas_rotas: set[int] = set()
        self._ficha = _parsear_jugador(_datos("ficha_jugador.json"))

    def get_todos_los_jugadores(self):
        return _parsear_catalogo(_datos("lista_jugadores.json"))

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
            self._ficha, jugador_id=jugador_id, puntos=catalogo[jugador_id].puntos
        )

    def get_mercado(self):
        return _parsear_mercado(_texto("mercado.html"))

    def get_clasificacion(self):
        return _parsear_clasificacion(_texto("clasificacion.html"))

    def get_equipo_manager(self, manager_id):
        self.equipos_pedidos.append(manager_id)
        plantilla = _parsear_plantilla(_datos("perfil_manager.json"))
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
        return _parsear_feed(_datos("feed_pagina.json"))


@pytest.fixture
def bd():
    with BaseDatos(":memory:") as base:
        yield base


def _contar(bd: BaseDatos, tabla: str) -> int:
    return bd._con.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]


def test_backfill_se_corta_y_se_reanuda_sin_repetir_fichas(bd):
    primero = ClienteFalso(fichas_maximas=2)
    resumen = backfill(primero, bd, ahora=lambda: AHORA)
    assert (resumen.descargados, resumen.pendientes, resumen.completo) == (2, 1, False)
    assert _contar(bd, "jugadores") == 3
    assert _contar(bd, "backfill_hecho") == 2

    segundo = ClienteFalso()
    resumen = backfill(segundo, bd, ahora=lambda: AHORA)
    assert (resumen.descargados, resumen.pendientes, resumen.completo) == (1, 0, True)
    assert not set(segundo.fichas_pedidas) & set(primero.fichas_pedidas)
    assert _contar(bd, "backfill_hecho") == 3

    tercero = ClienteFalso()
    assert backfill(tercero, bd, ahora=lambda: AHORA).descargados == 0
    assert tercero.fichas_pedidas == []


def test_una_ficha_ilegible_no_para_el_backfill(bd):
    cliente = ClienteFalso()
    rota = cliente.get_todos_los_jugadores()[0].jugador_id
    cliente.fichas_rotas = {rota}
    resumen = backfill(cliente, bd, ahora=lambda: AHORA)
    assert (resumen.descargados, resumen.pendientes, resumen.completo) == (2, 1, False)
    assert bd.jugadores_sin_backfill([rota]) == [rota]  # se reintentará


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
    assert _contar(bd, "mercado_snapshot") == 2
    assert _contar(bd, "clasificacion_snapshot") == 3
    assert _contar(bd, "plantillas_snapshot") == 4
    assert _contar(bd, "valores_historicos") > 3
    assert _contar(bd, "eventos_liga") == 1
    saldos = bd._con.execute("SELECT manager_id FROM saldo_snapshot").fetchall()
    assert [f["manager_id"] for f in saldos] == [900008]


def test_recoger_pide_el_feed_desde_la_ultima_fecha_guardada(bd):
    cliente = ClienteFalso()
    recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)
    recoger(cliente, bd, CONFIG, ahora=lambda: AHORA)

    assert cliente.desde_feed[0] == datetime(2000, 1, 1, tzinfo=UTC)
    assert cliente.desde_feed[1] == datetime(2026, 10, 21, 15, 24, 57, tzinfo=UTC)
    assert _contar(bd, "eventos_liga") == 1


def test_recoger_sin_cambios_de_puntos_no_pide_fichas(bd):
    config = {**CONFIG, "recogida": {"max_fichas": 10}}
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
    assert _contar(bd, "plantillas_snapshot") == 4  # lo anterior queda guardado


def test_recoger_propaga_el_limite_en_pasos_previos(bd):
    class SinMercado(ClienteFalso):
        def get_mercado(self):
            raise LimitePeticiones("tope")

    with pytest.raises(LimitePeticiones):
        recoger(SinMercado(), bd, CONFIG, ahora=lambda: AHORA)
    assert _contar(bd, "jugadores") == 3  # el catálogo ya estaba guardado


def test_main_sin_token_devuelve_1(monkeypatch, capsys):
    monkeypatch.setattr(main, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("MISTER_REFRESH_TOKEN", raising=False)
    assert main.main(["recoger"]) == 1
    assert "MISTER_REFRESH_TOKEN" in capsys.readouterr().err


def test_combinar_config_rellena_las_secciones_que_faltan():
    from main import combinar_config

    base = {
        "api": {"pausa_min_s": 1.0, "timeout_s": 20},
        "recogida": {"max_fichas": 40},
    }
    propia = {"api": {"pausa_min_s": 5.0}}
    assert combinar_config(base, propia) == {
        "api": {"pausa_min_s": 5.0, "timeout_s": 20},
        "recogida": {"max_fichas": 40},
    }
