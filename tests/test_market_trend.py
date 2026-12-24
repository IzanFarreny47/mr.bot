from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from logic.availability import PrediccionDisponibilidad
from logic.expected_points import PrediccionPuntos
from logic.market_trend import pct_en_dias, predecir, predecir_todos, variables_valor
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import CORTE, contexto, features_jugador


def _j(**cambios):
    """Jugador de 10 M sin movimiento reciente, con datos de 7 días."""
    base = {
        "valor": 10_000_000,
        "delta_pct_1d": 0.0,
        "delta_pct_3d": 0.0,
        "delta_pct_7d": 0.0,
        "racha": 0,
        "volatilidad": 0.0,
        "dist_max": 0.5,
        "valor_min_365": 5_000_000,
        "puntos_ultima": 5.0,
    }
    return features_jugador(**{**base, **cambios})


def _ctx(j, dias_desde_jornada=10):
    return contexto([j], ultima_jornada_fin=CORTE - timedelta(days=dias_desde_jornada))


def _predecir(
    j, mu=None, hoy=None, ayer=None, estado_ayer=None, config=CONFIG, dias=10
):
    return predecir(j, mu, hoy, ayer, estado_ayer, _ctx(j, dias), config)


def _disp(p_titular):
    return PrediccionDisponibilidad(1, 1.0, p_titular, 1.0, 80, 1.0, ())


def test_inercia_pura():
    p = _predecir(_j(delta_pct_1d=0.02, delta_pct_3d=0.03))
    # 0,5 × 0,02 + 0,1 × 0,03
    assert p.pct_1d == pytest.approx(0.013)
    assert p.delta_1d == 130_000
    assert "Tendencia: en verde hoy (+2,0 %)" in p.factores[0].descripcion


def test_inercia_negativa():
    p = _predecir(_j(delta_pct_1d=-0.02, delta_pct_3d=0.0))
    assert p.pct_1d == pytest.approx(-0.01)
    assert "en rojo hoy (-2,0 %)" in p.factores[0].descripcion


def test_sorpresa_positiva_con_decaimiento():
    # 11 pts contra 5 esperados: +6; 2 días → 0,6² = 0,36
    p = _predecir(_j(puntos_ultima=11.0), mu=5.0, dias=2)
    assert p.pct_1d == pytest.approx(0.002 * 6 * 0.36)
    assert p.factores[0].descripcion == "Jornada por encima de lo esperado (+6,0 pts)"


def test_sorpresa_negativa_el_mismo_dia():
    p = _predecir(_j(puntos_ultima=-1.0), mu=5.0, dias=0)
    assert p.pct_1d == pytest.approx(-0.012)
    assert "por debajo" in p.factores[0].descripcion


def test_sorpresa_en_el_ultimo_dia_dentro_y_fuera_de_ventana():
    j = _j(puntos_ultima=11.0)
    assert _predecir(j, mu=5.0, dias=3).pct_1d == pytest.approx(0.002 * 6 * 0.6**3)
    assert _predecir(j, mu=5.0, dias=4).pct_1d == 0


def test_sin_jornada_terminada_o_sin_mu_no_hay_sorpresa():
    j = _j(puntos_ultima=11.0)
    assert _predecir(j, mu=None, dias=0).pct_1d == 0
    sin_jornada = predecir(j, 5.0, None, None, None, contexto([j]), CONFIG)
    assert sin_jornada.pct_1d == 0


def test_cambio_de_titularidad():
    j = _j()
    p = _predecir(j, hoy=_disp(0.9), ayer=_disp(0.6))
    assert p.pct_1d == pytest.approx(0.02 * 0.3)
    assert "Ahora es titular probable (+30,0 pp)" in p.factores[0].descripcion
    p = _predecir(j, hoy=_disp(0.2), ayer=_disp(0.6))
    assert p.pct_1d == pytest.approx(-0.008)
    assert "suplente probable" in p.factores[0].descripcion


def test_titularidad_necesita_las_dos_predicciones():
    j = _j()
    assert _predecir(j, hoy=_disp(0.9)).pct_1d == 0
    assert _predecir(j, ayer=_disp(0.9)).pct_1d == 0


def test_lesion_nueva_pero_no_la_que_ya_estaba():
    j = _j(estado_externo="lesion")
    nueva = _predecir(j, estado_ayer="disponible")
    assert nueva.pct_1d == pytest.approx(-0.03)
    assert nueva.factores[0].descripcion == "Nueva lesión"
    assert _predecir(j, estado_ayer=None).pct_1d == pytest.approx(-0.03)
    assert _predecir(j, estado_ayer="lesion").pct_1d == 0
    assert _predecir(j, estado_ayer="sancion").pct_1d == 0


def test_sancion_nueva():
    p = _predecir(_j(estado_externo="sancion"), estado_ayer="duda")
    assert p.factores[0].descripcion == "Nueva sanción"


def test_clip_a_max_pct_dia():
    p = _predecir(_j(delta_pct_1d=0.8))
    assert p.pct_1d == pytest.approx(0.15)
    p = _predecir(_j(delta_pct_1d=-0.8))
    assert p.pct_1d == pytest.approx(-0.15)


def test_pct_7d_tiene_sus_propios_pesos():
    p = _predecir(_j(delta_pct_1d=0.02, delta_pct_3d=0.04))
    # 2 × 0,02 + 0,5 × 0,04
    assert p.pct_7d == pytest.approx(0.06)
    assert p.delta_7d == round(10_000_000 * p.pct_7d)


def test_pct_7d_acotado():
    assert _predecir(_j(delta_pct_1d=0.9)).pct_7d == pytest.approx(0.5)


def test_bajar_pesa_mas_que_subir():
    config = deepcopy(CONFIG)
    config["tendencia_valor"]["pesos_7d"]["d1_sube"] = -1.5
    sube = _predecir(_j(delta_pct_1d=0.02), config=config).pct_7d
    baja = _predecir(_j(delta_pct_1d=-0.02), config=config).pct_7d
    assert (sube, baja) == (pytest.approx(0.01), pytest.approx(-0.04))


def test_variables_valor():
    x = variables_valor(-0.02, -0.05, None, -14, 0.03, 0.2, 6_000_000, 5_000_000)
    assert x == pytest.approx(
        {
            "d1": -0.02,
            "d3": -0.05,
            "d7": 0.0,
            "d1_sube": 0.0,
            "racha": -1.0 * 0.03,  # acotada a 10 días y escalada por la volatilidad
            "volatilidad": 0.03,
            "dist_max": 0.2,
            "dist_min": 0.2,
        }
    )


def test_pct_en_dias_va_de_1_a_7_en_linea_recta():
    p = _predecir(_j(delta_pct_1d=0.02, delta_pct_3d=0.04))  # 1,3 % y 6 %
    assert pct_en_dias(p, 0) == 0.0
    assert pct_en_dias(p, 1) == pytest.approx(p.pct_1d)
    assert pct_en_dias(p, 4) == pytest.approx(p.pct_1d + (p.pct_7d - p.pct_1d) / 2)
    assert pct_en_dias(p, 7) == pytest.approx(p.pct_7d)
    assert pct_en_dias(p, 12) == pytest.approx(p.pct_7d)


@pytest.mark.parametrize(
    ("ayer", "esperada"),
    [
        (0.08, "subida_fuerte"),  # 4 %
        (0.04, "sube"),  # 2 %
        (0.01, "estancado"),  # 0,5 %
        (-0.04, "baja"),  # -2 %
        (-0.08, "bajada_picado"),  # -4 %
        (0.016, "sube"),  # justo en el umbral 0,8 %
        (-0.06, "bajada_picado"),  # justo en el umbral -3 %
    ],
)
def test_clasificacion(ayer, esperada):
    assert _predecir(_j(delta_pct_1d=ayer)).tendencia == esperada


def test_techo_probable():
    # Sube pero se frena: pct_1d = 0,5 × 0,005 + 0,3 × 0,02 = 0,0085 < 0,02
    j = _j(dist_max=0.02, racha=3, delta_pct_1d=0.005, delta_pct_3d=0.06)
    assert _predecir(j).techo_probable
    assert not _predecir(replace(j, dist_max=0.05)).techo_probable
    assert not _predecir(replace(j, racha=0)).techo_probable
    # La subida no se frena
    assert not _predecir(replace(j, delta_pct_1d=0.1)).techo_probable


def test_suelo_probable():
    j = _j(
        valor=5_200_000,
        valor_min_365=5_000_000,
        racha=-3,
        delta_pct_1d=-0.005,
        delta_pct_3d=-0.12,
    )
    # pct_1d = −0,0025 − 0,012 = −0,0145 > −0,04
    assert _predecir(j).suelo_probable
    assert not _predecir(replace(j, valor=5_300_000)).suelo_probable
    assert not _predecir(replace(j, racha=2)).suelo_probable
    assert not _predecir(replace(j, delta_pct_1d=-0.2)).suelo_probable


def test_confianza_baja_con_volatilidad():
    assert _predecir(_j()).confianza == pytest.approx(1.0)
    # 1 / (1 + 0,02 / 0,02)
    assert _predecir(_j(volatilidad=0.02)).confianza == pytest.approx(0.5)


def test_confianza_con_pocos_datos_y_minima():
    assert _predecir(_j(delta_pct_7d=None)).confianza == pytest.approx(0.5)
    p = _predecir(_j(delta_pct_7d=None, volatilidad=0.5))
    assert p.confianza == pytest.approx(0.2)  # confianza_minima de disponibilidad


def test_sin_valor():
    p = _predecir(features_jugador())
    assert p.valor == 0
    assert (p.pct_1d, p.pct_7d, p.delta_1d, p.delta_7d) == (0, 0, 0, 0)
    assert p.tendencia == "estancado"
    assert p.confianza == pytest.approx(0.2)
    assert not p.techo_probable
    assert not p.suelo_probable


def test_los_parametros_salen_de_config():
    config = deepcopy(CONFIG)
    config["tendencia_valor"]["pesos_1d"]["d1"] = 1.0
    config["tendencia_valor"]["max_pct_dia"] = 0.015
    p = _predecir(_j(delta_pct_1d=0.02), config=config)
    assert p.pct_1d == pytest.approx(0.015)
    config["tendencia_umbrales_pct_dia"]["sube"] = 1.6
    assert _predecir(_j(delta_pct_1d=0.02), config=config).tendencia == "estancado"


def test_predecir_todos_sin_features_de_ayer():
    j = _j(estado_externo="lesion", delta_pct_1d=0.02)
    hoy = contexto([j], ultima_jornada_fin=CORTE - timedelta(days=10))
    puntos = {
        1: PrediccionPuntos(1, 5.0, (), 0.0, 0.0, 0.0, 0.0, 1.0, ()),
    }
    r = predecir_todos(hoy, None, puntos, {1: _disp(0.9)}, None, CONFIG)
    # Sin ayer no hay lesión nueva ni cambio de titularidad: solo inercia
    assert r[1].pct_1d == pytest.approx(0.01)


def test_predecir_todos_con_ayer():
    j = _j(estado_externo="lesion")
    ayer_j = _j(estado_externo="disponible")
    fin = CORTE - timedelta(days=10)
    hoy = contexto([j], ultima_jornada_fin=fin)
    ayer = contexto([ayer_j], ultima_jornada_fin=fin)
    r = predecir_todos(hoy, ayer, {}, {1: _disp(0.3)}, {1: _disp(0.6)}, CONFIG)
    assert r[1].pct_1d == pytest.approx(-0.03 - 0.02 * 0.3)
    assert {f.descripcion for f in r[1].factores} >= {"Nueva lesión"}


def test_una_baja_nueva_cuenta_una_sola_vez_en_la_semana():
    # Es un golpe puntual: no se repite cada día como la inercia.
    p = _predecir(_j(estado_externo="lesion"), estado_ayer="disponible")
    assert p.pct_7d == pytest.approx(p.pct_1d) == pytest.approx(-0.03)


def test_la_sorpresa_solo_cuenta_los_dias_que_le_quedan_en_la_semana():
    # +6 pts, 2 días tras la jornada y ventana de 3: cuentan los días 2 y 3.
    p = _predecir(_j(puntos_ultima=11.0), mu=5.0, dias=2)
    c = CONFIG["tendencia_valor"]["peso_sorpresa"]
    assert p.pct_7d == pytest.approx(c * 6 * (0.6**2 + 0.6**3))


def test_predecir_todos_sin_datos_externos_ayer_no_hay_cambios():
    # El primer día de la fuente, ayer no hay datos: todo parecería nuevo.
    j = _j(estado_externo="lesion")
    fin = CORTE - timedelta(days=10)
    hoy = contexto([j], ultima_jornada_fin=fin)
    ayer = contexto([_j()], ultima_jornada_fin=fin, fecha_externa=None)
    r = predecir_todos(hoy, ayer, {}, {1: _disp(0.9)}, {1: _disp(0.1)}, CONFIG)
    assert r[1].pct_1d == 0


def test_ninguna_prediccion_baja_del_valor_minimo_de_mister():
    config = deepcopy(CONFIG)
    config["tendencia_valor"]["valor_minimo"] = 160_000
    cae = dict(delta_pct_1d=-0.08, delta_pct_3d=-0.2, delta_pct_7d=-0.3, racha=-6)
    en_el_minimo = _predecir(_j(valor=160_000, **cae), config=config)
    assert en_el_minimo.pct_7d >= 0 and en_el_minimo.delta_7d >= 0
    cerca = _predecir(_j(valor=170_000, **cae), config=config)
    assert cerca.valor + cerca.delta_7d >= 160_000 - 1
