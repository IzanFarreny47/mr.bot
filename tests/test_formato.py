from datetime import UTC, datetime

import pytest

from logic.formato import coma, corto, euros, hora_madrid, millones, mult, pct


def test_euros_con_punto_de_millares():
    assert euros(1_250_000) == "1.250.000 €"
    assert euros(-3_000_000) == "-3.000.000 €"
    assert euros(0) == "0 €"


@pytest.mark.parametrize(
    ("x", "decimales", "signo", "esperado"),
    [
        (3.14159, 1, False, "3,1"),
        (3.14159, 2, False, "3,14"),
        (3.0, 0, False, "3"),
        (2.0, 1, True, "+2,0"),
        (-0.04, 1, True, "-0,0"),
    ],
)
def test_coma_usa_coma_decimal_y_signo_opcional(x, decimales, signo, esperado):
    assert coma(x, decimales, signo) == esperado


def test_pct_pasa_la_fraccion_a_porcentaje():
    assert pct(0.254) == "25 %"
    assert pct(0.254, 1) == "25,4 %"
    assert pct(1) == "100 %"


def test_mult_escribe_el_multiplicador_del_capitan():
    assert mult(3.0) == "x3"
    assert mult(1.5) == "x1,5"


def test_millones_ignora_el_signo():
    assert millones(5_940_000) == "5,9M"
    assert millones(-500_000) == "0,5M"


def test_hora_madrid_convierte_desde_utc_con_el_cambio_de_hora():
    assert hora_madrid(datetime(2026, 7, 1, 15, 30, tzinfo=UTC)) == "01/07 a las 17:30"
    assert hora_madrid(datetime(2026, 12, 1, 15, 30, tzinfo=UTC)) == "01/12 a las 16:30"


@pytest.mark.parametrize(
    ("x", "exacto", "texto"),
    [
        (1_370_000, False, "1,37M"),
        (5_133_482, False, "5,13M"),
        (2_000_000, False, "2M"),
        (460_000, False, "460k"),
        (415_200, False, "415k"),
        (-1_000_000, False, "-1M"),
        (1_375_000, True, "1,375M"),
        (460_000, True, "460k"),
        (1_375_500, True, "1.375.500 €"),
        (415_200, True, "415.200 €"),
        (999_700, False, "1M"),
        (-300, False, "-300 €"),
    ],
)
def test_corto(x, exacto, texto):
    assert corto(x, exacto) == texto
