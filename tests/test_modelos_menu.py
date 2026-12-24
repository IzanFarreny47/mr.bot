"""Los modelos recalibrados desde el menú (ajustes.yaml) frente a los de la config."""

from core.ajustes import (
    aplicar_modelos,
    guardar,
    leer,
    modelos_cambiados,
    quitar,
    sin_modelos_viejos,
)

CONFIG = {
    "rivales": {"q_base": [0.1], "calibrado_hasta": "2026-12-23", "otro": 1},
    "tendencia_valor": {"calibrado_hasta": "2026-12-23"},
}


def _menu(fecha):
    return {"rivales": {"q_base": [0.9], "calibrado_hasta": fecha, "otro": 2}}


def test_la_calibracion_del_menu_manda_si_es_mas_nueva():
    menu = _menu("2027-01-10")
    assert sin_modelos_viejos(CONFIG, menu) == menu


def test_al_actualizar_el_bot_no_manda_una_calibracion_mas_vieja():
    menu = _menu("2026-12-01")
    assert sin_modelos_viejos(CONFIG, menu) == {"rivales": {"otro": 2}}
    assert menu["rivales"]["q_base"] == [0.9]  # no se toca lo leído


def test_quitar_solo_quita_lo_suyo(tmp_path):
    ruta = tmp_path / "ajustes.yaml"
    guardar(("rivales", "q_base"), [0.9], ruta)
    guardar(("rivales", "otro"), 2, ruta)
    assert quitar(("rivales", "q_base"), ruta) and leer(ruta) == {
        "rivales": {"otro": 2}
    }
    assert not quitar(("rivales", "q_base"), ruta)
    assert not quitar(("nada", "x"), ruta)


def test_se_puede_aplicar_solo_una_parte():
    aplicar_modelos({"tendencia_valor": {"pesos_7d": {}, "calibrado_hasta": "x"}})
    assert set(leer()["tendencia_valor"]) == {"pesos_7d", "calibrado_hasta"}
    assert modelos_cambiados() == ["tendencia_valor"]
