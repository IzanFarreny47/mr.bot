from copy import deepcopy

import pytest

from logic.competencia import p_ganar
from tests.builders import CONFIG_MODELOS as CONFIG

OFERTA = {"jugador_id": 1, "precio_salida": 4_000_000, "valor": 5_000_000}


def test_crece_con_la_puja_y_se_queda_entre_p_sin_pujas_y_1():
    minimo = CONFIG["mercado"]["p_sin_pujas"]
    ps = [p_ganar(OFERTA, x, CONFIG) for x in range(1_000_000, 12_000_000, 250_000)]
    assert ps == sorted(ps)
    assert all(minimo <= p <= 1 for p in ps)
    assert ps[0] == pytest.approx(minimo, abs=1e-6)
    assert ps[-1] == pytest.approx(1, abs=1e-6)


def test_en_la_mediana_rival_gana_la_mitad_de_las_veces_que_hay_rival():
    cfg = CONFIG["mercado"]
    mediana = round(5_000_000 * (1 + cfg["sobrepago_rival_por_defecto"]))
    esperado = cfg["p_sin_pujas"] + (1 - cfg["p_sin_pujas"]) * 0.5
    assert p_ganar(OFERTA, mediana, CONFIG) == pytest.approx(esperado, abs=1e-6)


def test_una_puja_nula_solo_gana_si_no_puja_nadie():
    assert p_ganar(OFERTA, 0, CONFIG) == CONFIG["mercado"]["p_sin_pujas"]


def test_sin_valor_usa_el_precio_de_salida():
    sin_valor = {"jugador_id": 1, "precio_salida": 5_000_000, "valor": None}
    assert p_ganar(sin_valor, 5_400_000, CONFIG) == p_ganar(OFERTA, 5_400_000, CONFIG)


def test_los_parametros_salen_de_config():
    base = p_ganar(OFERTA, 5_000_000, CONFIG)
    otra = deepcopy(CONFIG)
    otra["mercado"]["p_sin_pujas"] = 0.9
    assert p_ganar(OFERTA, 5_000_000, otra) > base
    otra = deepcopy(CONFIG)
    otra["mercado"]["sobrepago_rival_por_defecto"] = 0.5
    assert p_ganar(OFERTA, 5_000_000, otra) < base
    otra = deepcopy(CONFIG)
    otra["mercado"]["dispersion_pujas_rivales"] = 0.5
    assert p_ganar(OFERTA, 5_000_000, otra) != base
