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
    assert c["precio_punto"]["valor_competitivo"] == 150_000
    assert c["valoracion"] == {"peso_subidas": 1.0, "peso_bajadas": 1.0}


def test_cada_estilo_multiplica_la_base_sin_tocar_la_original():
    original = _config("conservador")
    c = aplicar_perfil(original)
    assert c["mercado"]["umbral_compra_clara"] == 600_000
    assert c["mercado"]["umbral_interesante"] == 100_000
    assert c["precio_punto"]["valor_competitivo"] == 135_000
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
