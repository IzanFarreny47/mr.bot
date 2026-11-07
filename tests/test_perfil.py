import pytest

from logic.perfil import ESTILOS, aplicar_perfil, estilo
from logic.valuation import valor_para_mi
from tests.builders import CONFIG_MODELOS

PERFILES = {
    "ganar_liga": {"umbrales": 1.0, "puntos": 1.0, "subidas": 1.0, "bajadas": 1.0},
    "conservador": {"umbrales": 2.0, "puntos": 0.9, "subidas": 0.7, "bajadas": 1.3},
    "especulador": {"umbrales": 0.8, "puntos": 0.6, "subidas": 1.5, "bajadas": 1.0},
}


def _config(perfil):
    return {
        "perfil": perfil,
        "perfiles": PERFILES,
        "mercado": {"umbral_compra_clara": 300_000, "umbral_interesante": 50_000},
        "precio_punto": {"valor_competitivo": 150_000},
    }


def test_ganar_la_liga_es_la_base():
    c = aplicar_perfil(_config("ganar_liga"))
    assert c["mercado"]["umbral_compra_clara"] == 300_000
    assert c["precio_punto"]["factor_estilo"] == 1.0
    assert c["valoracion"] == {"peso_subidas": 1.0, "peso_bajadas": 1.0}


def test_cada_estilo_multiplica_la_base_sin_tocar_la_original():
    original = _config("conservador")
    c = aplicar_perfil(original)
    assert c["mercado"]["umbral_compra_clara"] == 600_000
    assert c["mercado"]["umbral_interesante"] == 100_000
    assert c["precio_punto"]["factor_estilo"] == pytest.approx(0.9)
    assert c["precio_punto"]["valor_competitivo"] == 150_000  # la base, intacta
    assert c["valoracion"]["peso_subidas"] == pytest.approx(0.7)
    assert c["valoracion"]["peso_bajadas"] == pytest.approx(1.3)
    assert original["mercado"]["umbral_compra_clara"] == 300_000
    e = aplicar_perfil(_config("especulador"))
    assert e["valoracion"]["peso_subidas"] == pytest.approx(1.5)


def test_estilo_desconocido_o_sin_perfiles():
    assert estilo({"perfil": "kamikaze"}) == "ganar_liga"
    assert estilo({}) == "ganar_liga"
    sin = {"mercado": {"umbral_compra_clara": 1}}
    assert aplicar_perfil(sin) is sin
    assert set(ESTILOS) >= set(PERFILES)


def test_subidas_y_bajadas_pesan_por_separado():
    from dataclasses import replace

    from logic.valuation import precio_punto
    from tests.builders import perfil as jugador

    precio = precio_punto(CONFIG_MODELOS, 5, None)
    conservador = {
        **CONFIG_MODELOS,
        "valoracion": {"peso_subidas": 0.5, "peso_bajadas": 2.0},
    }
    sube = replace(jugador(1, "DEL", ep=0.0), valor=2_000_000, delta_7d=200_000)
    baja = replace(sube, delta_7d=-200_000)

    def financiero(j, c):
        return valor_para_mi(j, [], precio, c).valor_financiero

    assert financiero(sube, conservador) == financiero(sube, CONFIG_MODELOS) - 100_000
    # La bajada pesa más, no menos: el que va a caer parece peor.
    assert financiero(baja, conservador) == financiero(baja, CONFIG_MODELOS) - 200_000


def test_el_factor_de_puntos_va_sobre_el_precio_entero_del_punto():
    from copy import deepcopy

    from logic.valuation import precio_punto

    base = precio_punto(CONFIG_MODELOS, 5, None).euros_por_punto
    especulador = deepcopy(CONFIG_MODELOS)
    especulador["precio_punto"]["factor_estilo"] = 0.6
    assert precio_punto(especulador, 5, None).euros_por_punto == round(base * 0.6)


@pytest.mark.parametrize(
    "raro",
    [
        {"perfiles": None},
        {"perfiles": {"ganar_liga": None}},
        {"perfiles": [], "perfil": ["lista"]},
    ],
)
def test_una_config_rara_no_tumba_nada(raro):
    c = aplicar_perfil({**_config("ganar_liga"), **raro})
    assert c["mercado"]["umbral_compra_clara"] == 300_000


def test_el_estilo_desconocido_avisa_una_sola_vez(caplog):
    for _ in range(3):
        estilo({"perfil": "conservadora"})
    assert sum("conservadora" in r.message for r in caplog.records) == 1


def test_compras_y_ventas_miden_igual_el_cambio_esperado():
    from logic.valuation import cambio_esperado

    c = {"valoracion": {"peso_subidas": 0.5, "peso_bajadas": 2.0}}
    assert cambio_esperado(100_000, c) == 50_000
    assert cambio_esperado(-100_000, c) == -200_000
    assert cambio_esperado(-100_000, {}) == -100_000
