from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import main
from core.liga import LigaDistinta, cambiar_liga, comprobar_liga
from core.models import Manager

AHORA = datetime(2026, 11, 6, 9, tzinfo=UTC)


def _sesion(liga=800001, manager=900001):
    return SimpleNamespace(liga_id=liga, manager_id=manager)


def test_la_primera_vez_se_fija_la_liga_de_la_sesion(bd):
    comprobar_liga(_sesion(), bd, AHORA)
    assert bd.liga() == {"id_community": 800001, "manager_id": 900001, "desde": AHORA}
    comprobar_liga(_sesion(), bd, AHORA)  # la misma: sigue sin decir nada


def test_si_la_sesion_cambia_de_liga_se_para(bd):
    comprobar_liga(_sesion(), bd, AHORA)
    with pytest.raises(LigaDistinta) as e:
        comprobar_liga(_sesion(liga=800002, manager=900050), bd, AHORA)
    assert (e.value.guardada, e.value.sesion) == (800001, 800002)
    assert "otra liga" in str(e.value)
    assert bd.liga()["id_community"] == 800001  # no se toca


def test_sin_liga_fijada_pero_con_datos_de_otra_tampoco_se_fija(bd):
    # Una BD de antes de la protección: mi id_uc guardado es el de mi liga.
    bd.guardar_clasificacion(
        [Manager(900001, "Yo", 1, 100, 50_000_000, 20, None, True)], 900001, AHORA
    )
    with pytest.raises(LigaDistinta) as e:
        comprobar_liga(_sesion(liga=800002, manager=900050), bd, AHORA)
    assert e.value.guardada is None
    assert bd.liga() is None
    comprobar_liga(_sesion(), bd, AHORA)  # la de los datos: se fija
    assert bd.liga()["id_community"] == 800001


def test_cambiar_liga_a_proposito(bd):
    comprobar_liga(_sesion(), bd, AHORA)
    otra = _sesion(liga=800002, manager=900050)
    assert cambiar_liga(otra, bd, AHORA) is True
    assert bd.liga()["id_community"] == 800002
    comprobar_liga(otra, bd, AHORA)
    assert cambiar_liga(otra, bd, AHORA) is False


def test_texto_de_la_orden_liga():
    guardada = {"id_community": 800001, "manager_id": 900001, "desde": AHORA}
    assert "Todo bien" in main.texto_liga(guardada, 800001, None)
    assert "OTRA liga" in main.texto_liga(guardada, 800002, None)
    assert "se fijará" in main.texto_liga(None, 800001, None)
    assert "se fijará" in main.texto_liga(None, 800001, None, True)
    assert "OTRA liga" in main.texto_liga(None, 800002, None, False)
    assert "otra carpeta" in main.texto_liga(guardada, 800002, True)
    assert "queda fijada" in main.texto_liga(None, 800001, True, True)
    assert "otra carpeta" in main.texto_liga(None, 800002, True, False)
