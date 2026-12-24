from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from logic.availability import PrediccionDisponibilidad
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
        # 5 jornadas a 5 puntos: se esperan (20 + 2 × 2) / 6 = 4 en la última.
        "puntos_ultima": 5.0,
        "media_jornada": 5.0,
        "jornadas_equipo": 5,
        "jornada_ultima": 7,
    }
    return features_jugador(**{**base, **cambios})


def _ctx(j, dias_desde_jornada=10):
    fin = CORTE - timedelta(days=dias_desde_jornada)
    return contexto([j], ultima_jornada_fin=fin, ultima_jornada_id=7)


def _predecir(j, hoy=None, ayer=None, estado_ayer=None, config=CONFIG, dias=10):
    return predecir(j, hoy, ayer, estado_ayer, _ctx(j, dias), config)


def _con_ultima(puntos, **cambios):
    """El de `_j` con 4 jornadas a 5 puntos y otra última: siempre se esperan 4."""
    return _j(puntos_ultima=puntos, media_jornada=(20 + puntos) / 5, **cambios)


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


def test_sorpresa_en_euros_por_punto():
    # 10 puntos contra 4 esperados: +6 × 20.000 € a un día y × 50.000 € a la semana.
    p = _predecir(_con_ultima(10.0), dias=0)
    assert (p.delta_1d, p.delta_7d) == (120_000, 300_000)
    assert p.factores[0].descripcion == "Jornada por encima de lo esperado (+6,0 pts)"
    p = _predecir(_con_ultima(10.0), dias=1)
    assert (p.delta_1d, p.delta_7d) == (60_000, 180_000)


def test_sorpresa_negativa():
    p = _predecir(_con_ultima(-1.0), dias=0)
    assert p.delta_1d == -100_000
    assert "por debajo" in p.factores[0].descripcion


def test_la_sorpresa_se_acaba_cuando_acaba_su_tabla():
    j = _con_ultima(10.0)
    assert (_predecir(j, dias=2).delta_1d, _predecir(j, dias=2).delta_7d) == (0, 60_000)
    assert _predecir(j, dias=3).delta_7d == 0


def test_la_sorpresa_se_limita_en_los_baratos_y_no_cuenta_en_los_muy_caros():
    # En uno de 200.000 €, como mucho el 5 % de su valor por punto: 10.000 €.
    assert _predecir(_con_ultima(6.0, valor=200_000), dias=0).delta_7d == 20_000
    assert _predecir(_con_ultima(10.0, valor=25_000_000), dias=0).delta_7d == 0


def test_sin_sorpresa_si_no_se_conoce_la_ultima_jornada():
    # Lo último que se sabe de él es de la jornada anterior: su ficha no se ha releído.
    assert _predecir(_con_ultima(10.0, jornada_ultima=6), dias=0).pct_7d == 0
    sin_jornada = predecir(
        _con_ultima(10.0), None, None, None, contexto([_j()]), CONFIG
    )
    assert sin_jornada.pct_7d == 0
    assert _predecir(_j(puntos_ultima=None, media_jornada=None), dias=0).pct_7d == 0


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
    r = predecir_todos(hoy, None, {1: _disp(0.9)}, None, CONFIG)
    # Sin ayer no hay lesión nueva ni cambio de titularidad: solo inercia
    assert r[1].pct_1d == pytest.approx(0.01)


def test_predecir_todos_con_ayer():
    j = _j(estado_externo="lesion")
    ayer_j = _j(estado_externo="disponible")
    fin = CORTE - timedelta(days=10)
    hoy = contexto([j], ultima_jornada_fin=fin)
    ayer = contexto([ayer_j], ultima_jornada_fin=fin)
    r = predecir_todos(hoy, ayer, {1: _disp(0.3)}, {1: _disp(0.6)}, CONFIG)
    assert r[1].pct_1d == pytest.approx(-0.03 - 0.02 * 0.3)
    assert {f.descripcion for f in r[1].factores} >= {"Nueva lesión"}


def test_una_baja_nueva_cuenta_una_sola_vez_en_la_semana():
    # Es un golpe puntual: no se repite cada día como la inercia.
    p = _predecir(_j(estado_externo="lesion"), estado_ayer="disponible")
    assert p.pct_7d == pytest.approx(p.pct_1d) == pytest.approx(-0.03)


def test_predecir_todos_sin_datos_externos_ayer_no_hay_cambios():
    # El primer día de la fuente, ayer no hay datos: todo parecería nuevo.
    j = _j(estado_externo="lesion")
    fin = CORTE - timedelta(days=10)
    hoy = contexto([j], ultima_jornada_fin=fin)
    ayer = contexto([_j()], ultima_jornada_fin=fin, fecha_externa=None)
    r = predecir_todos(hoy, ayer, {1: _disp(0.9)}, {1: _disp(0.1)}, CONFIG)
    assert r[1].pct_1d == 0


def test_ninguna_prediccion_baja_del_valor_minimo_de_mister():
    config = deepcopy(CONFIG)
    config["tendencia_valor"]["valor_minimo"] = 160_000
    cae = dict(delta_pct_1d=-0.08, delta_pct_3d=-0.2, delta_pct_7d=-0.3, racha=-6)
    en_el_minimo = _predecir(_j(valor=160_000, **cae), config=config)
    assert en_el_minimo.pct_7d >= 0 and en_el_minimo.delta_7d >= 0
    cerca = _predecir(_j(valor=170_000, **cae), config=config)
    assert cerca.valor + cerca.delta_7d >= 160_000 - 1


@pytest.mark.parametrize(
    ("estado", "desde", "valor", "resta"),
    [
        ("duda", "Desde 16/10 (2 días)", 5_000_000, 0.08),
        ("lesion", "Desde 18/10 (0 días)", 5_000_000, 0.08),
        ("duda", "Desde 14/10 (4 días)", 5_000_000, 0.0),  # ya se ve en la inercia
        ("duda", "Desde 16/10 (2 días)", 9_000_000, 0.0),  # a los caros no
        ("disponible", "Desde 16/10 (2 días)", 5_000_000, 0.0),
        ("duda", None, 5_000_000, 0.0),
    ],
)
def test_la_caida_por_una_lesion_reciente(estado, desde, valor, resta):
    config = deepcopy(CONFIG)
    config["tendencia_valor"]["baja_reciente"]["peso"] = 0.08
    j = _j(valor=valor, estado_externo=estado, desde_externa=desde)
    p = _predecir(j, config=config, estado_ayer="lesion")
    assert p.pct_7d == pytest.approx(-resta)
    assert p.pct_1d == pytest.approx(-resta / 7)
