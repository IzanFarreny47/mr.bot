from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import main
from core.liga import Estado, LigaDistinta, cambiar_liga, comprobar_liga, estado
from core.models import Manager

AHORA = datetime(2026, 11, 6, 9, tzinfo=UTC)


def _sesion(liga=800001, manager=900001):
    return SimpleNamespace(liga_id=liga, manager_id=manager)


def _clasificacion(bd, *ids, yo):
    managers = [Manager(i, f"M{i}", 1, 100, 50_000_000, 20, None, True) for i in ids]
    bd.guardar_clasificacion(managers, yo, AHORA)


def test_la_primera_vez_se_fija_la_liga_de_la_sesion(bd):
    assert estado(_sesion(), bd) is Estado.SIN_FIJAR
    comprobar_liga(_sesion(), bd, AHORA)
    assert bd.liga() == {"id_community": 800001, "manager_id": 900001, "desde": AHORA}
    assert estado(_sesion(), bd) is Estado.MISMA
    comprobar_liga(_sesion(), bd, AHORA)  # la misma: sigue sin decir nada


def test_si_la_sesion_cambia_de_liga_se_para(bd):
    comprobar_liga(_sesion(), bd, AHORA)
    otra = _sesion(liga=800002, manager=900050)
    assert estado(otra, bd) is Estado.OTRA
    with pytest.raises(LigaDistinta) as e:
        comprobar_liga(otra, bd, AHORA)
    assert e.value.sesion == 800002
    assert "otra liga" in str(e.value)
    assert bd.liga()["id_community"] == 800001  # no se toca


def test_sin_liga_fijada_pero_con_datos_de_otra_tampoco_se_fija(bd):
    # Una BD de antes de la protección: mi id_uc guardado es el de mi liga.
    _clasificacion(bd, 900001, 900002, yo=900001)
    otra = _sesion(liga=800002, manager=900050)
    assert estado(otra, bd) is Estado.SIN_FIJAR_OTRA
    with pytest.raises(LigaDistinta):
        comprobar_liga(otra, bd, AHORA)
    assert bd.liga() is None
    comprobar_liga(_sesion(), bd, AHORA)  # la de los datos: se fija
    assert bd.liga()["id_community"] == 800001


def test_cambiar_liga_a_proposito_deja_un_solo_yo(bd):
    _clasificacion(bd, 900001, 900002, yo=900001)
    comprobar_liga(_sesion(), bd, AHORA)
    otra = _sesion(liga=800002, manager=900050)
    assert cambiar_liga(otra, bd, AHORA) is Estado.OTRA
    assert bd.liga()["id_community"] == 800002
    assert bd.mi_id() is None  # el yo de la liga anterior ya no lo es
    comprobar_liga(otra, bd, AHORA)
    _clasificacion(bd, 900050, 900051, yo=900050)
    assert bd.mi_id() == 900050
    assert cambiar_liga(otra, bd, AHORA) is Estado.MISMA


def test_texto_de_la_orden_liga():
    guardada = {"id_community": 800001, "manager_id": 900001, "desde": AHORA}
    assert "06/11/2026" in main.texto_liga(Estado.MISMA, guardada, False)
    assert "OTRA liga" in main.texto_liga(Estado.OTRA, guardada, False)
    assert "se fijará" in main.texto_liga(Estado.SIN_FIJAR, None, False)
    assert "OTRA liga" in main.texto_liga(Estado.SIN_FIJAR_OTRA, None, False)
    assert "queda fijada" in main.texto_liga(Estado.SIN_FIJAR, None, True)
    assert "otra carpeta" in main.texto_liga(Estado.OTRA, guardada, True)
    assert "otra carpeta" in main.texto_liga(Estado.SIN_FIJAR_OTRA, None, True)
    assert "no se ha cambiado" in main.texto_liga(Estado.MISMA, guardada, True)
