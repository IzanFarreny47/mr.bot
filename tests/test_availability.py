from copy import deepcopy
from datetime import date

import pytest

from logic.availability import predecir, predecir_todos
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import contexto, features_jugador


def _predecir(fecha_externa=date(2026, 10, 18), **cambios):
    j = features_jugador(**cambios)
    return predecir(j, contexto([j], fecha_externa=fecha_externa), CONFIG)


def test_lesionado_sin_porcentaje_no_juega():
    p = _predecir(estado_externo="lesion", vuelta_externa="Baja hasta abril")
    assert p.p_disponible == 0
    assert p.p_juega == 0
    assert p.p_titular == 0
    assert p.minutos_esperados == 0
    assert "Lesionado" in p.factores[0].descripcion
    assert "Baja hasta abril" in p.factores[0].descripcion


def test_sancionado_no_juega():
    assert _predecir(estado_externo="sancion").p_juega == 0


def _s(frecuencia, n=5, previa=0.3, k=1.5):
    """La frecuencia suavizada como en `availability._suavizar`."""
    return (frecuencia * n + previa * k) / (n + k)


def test_el_porcentaje_externo_no_es_disponibilidad():
    # El % de la lista de lesionados es P(titular) (va por la alineación probable):
    # un lesionado no juega aunque traiga un %, y un "disponible" lo está del todo.
    assert (
        _predecir(estado_externo="lesion", prob_disponible_externa=0.7).p_disponible
        == 0
    )
    disponible = _predecir(estado_externo="disponible", prob_disponible_externa=0.0)
    assert disponible.p_disponible == 1 and disponible.p_juega > 0


def test_duda_usa_factor_duda():
    p = _predecir(estado_externo="duda")
    assert p.p_disponible == pytest.approx(0.5)
    assert 0.4 < p.p_juega < 0.5  # ya no titular seguro: frecuencias suavizadas


def test_disponible_o_sin_estado_es_uno():
    assert _predecir(estado_externo="disponible").p_disponible == 1
    assert _predecir().p_disponible == 1


def test_titular_indiscutible_con_alineacion():
    p = _predecir(prob_titular_externa=0.9, rol_alineacion="titular")
    # 0,5 × 0,9 + 0,3 × s(0,8) + 0,2 × s(0,8): 5 de 5 ya no es un 100 % seguro
    assert p.p_titular == pytest.approx(0.5 * 0.9 + 0.5 * _s(0.8))
    assert 0.9 < p.p_juega < 1.0
    assert p.confianza == pytest.approx(1.0)
    textos = " ".join(f.descripcion for f in p.factores)
    assert "Alineación probable: titular (90 %)" in textos


def test_suplente_habitual_juega_por_banquillo():
    p = _predecir(pct_titular_ult=0.0, pct_jugo_ult=0.6, pct_minutos_ult=0.2)
    # pesos renormalizados sin alineación: 0,6 y 0,4, sobre frecuencias suavizadas
    titular = 0.6 * _s(0.0) + 0.4 * _s(0.2)
    assert p.p_titular == pytest.approx(titular)
    # P(entra) = s(0,6) con la previa del banquillo (0,3)
    juega = titular + (1 - titular) * _s(0.6)
    assert p.p_juega == pytest.approx(juega)
    esperados = titular * 82 + (juega - titular) * 22
    assert p.minutos_esperados == pytest.approx(esperados)


def test_sin_fuente_externa_baja_la_confianza():
    p = _predecir(fecha_externa=None)
    assert p.confianza == pytest.approx(0.7)
    assert any("externos" in f.descripcion for f in p.factores)


def test_datos_externos_antiguos_penalizan_igual():
    antiguo = _predecir(fecha_externa=date(2026, 10, 10))
    limite = _predecir(fecha_externa=date(2026, 10, 16))  # justo 2 días
    assert antiguo.confianza == pytest.approx(0.7)
    assert limite.confianza == pytest.approx(1.0)


def test_pocas_jornadas_bajan_la_confianza_con_minimo():
    assert _predecir(jornadas_equipo=2).confianza == pytest.approx(0.4)
    assert _predecir(jornadas_equipo=0).confianza == pytest.approx(0.2)


def test_vuelta_de_lesion_sin_alineacion_probable():
    normal = _predecir(prob_titular_externa=None)
    vuelve = _predecir(prob_titular_externa=None, jornadas_desde_lesion=1)
    lejos = _predecir(prob_titular_externa=None, jornadas_desde_lesion=3)
    assert vuelve.p_titular == pytest.approx(normal.p_titular * 0.6)
    assert lejos.p_titular == pytest.approx(normal.p_titular)
    assert any("lesión" in f.descripcion for f in vuelve.factores)


def test_vuelta_de_lesion_con_alineacion_probable_no_penaliza_dos_veces():
    # La alineación probable ya tiene en cuenta que vuelve de lesión.
    normal = _predecir(prob_titular_externa=0.9)
    vuelve = _predecir(prob_titular_externa=0.9, jornadas_desde_lesion=1)
    assert vuelve.p_titular == pytest.approx(normal.p_titular)


def test_jugador_nuevo_sin_datos():
    p = _predecir(
        jornadas_equipo=0,
        partidos=0,
        pct_jugo_ult=None,
        pct_titular_ult=None,
        pct_minutos_ult=None,
    )
    assert p.p_titular == pytest.approx(0.3)
    # P(banquillo) por defecto 0,3 → 0,3 + 0,7 × 0,3
    assert p.p_juega == pytest.approx(0.51)


@pytest.mark.parametrize("disponible", [0.0, 0.3, 1.0])
@pytest.mark.parametrize("titular", [0.0, 0.5, 1.0])
@pytest.mark.parametrize("jugo", [0.0, 0.5, 1.0])
def test_orden_de_probabilidades_y_minutos(disponible, titular, jugo):
    p = _predecir(
        prob_disponible_externa=disponible,
        pct_titular_ult=titular,
        pct_jugo_ult=max(jugo, titular),
        pct_minutos_ult=titular,
    )
    assert 0 <= p.p_titular <= p.p_juega <= p.p_disponible <= 1
    assert 0 <= p.minutos_esperados <= 90
    assert 0 <= p.confianza <= 1


def test_factores_en_espanol_y_acotados():
    p = _predecir(
        estado_externo="duda",
        prob_titular_externa=0.9,
        jornadas_desde_lesion=1,
        fecha_externa=None,
    )
    assert 1 <= len(p.factores) <= 4
    assert all(f.descripcion and f.descripcion[0].isupper() for f in p.factores)
    magnitudes = [abs(f.aporte) for f in p.factores]
    assert magnitudes == sorted(magnitudes, reverse=True)


def test_predecir_todos():
    a = features_jugador(jugador_id=1)
    b = features_jugador(jugador_id=2, estado_externo="lesion")
    resultado = predecir_todos(contexto([a, b]), CONFIG)
    assert resultado[1].p_juega > 0
    assert resultado[2].p_juega == 0


def test_los_parametros_salen_de_config():
    kwargs = {
        "estado_externo": "duda",
        "jornadas_equipo": 4,
        "jornadas_desde_lesion": 1,
        "pct_titular_ult": 0.4,
        "pct_jugo_ult": 0.7,
        "prob_titular_externa": None,  # sin alineación: se usa la vuelta de lesión
    }
    j = features_jugador(**kwargs)
    ctx = contexto([j], fecha_externa=None)
    base = predecir(j, ctx, CONFIG)

    cambios = {
        "factor_duda": 0.9,
        "factor_vuelta_lesion": 0.9,
        "jornadas_vuelta_lesion": 0,
        "p_titular_sin_datos": 0.9,
        "p_entra_banquillo_defecto": 0.9,
        "minutos_titular": 60,
        "minutos_suplente": 10,
        "confianza_sin_fuente": 0.5,
        "jornadas_confianza_plena": 20,
        "confianza_minima": 0.01,
    }
    for clave, valor in cambios.items():
        otra = deepcopy(CONFIG)
        otra["disponibilidad"][clave] = valor
        otro = predecir(j, ctx, otra)
        if clave in (
            "p_titular_sin_datos",
            "p_entra_banquillo_defecto",
            "confianza_minima",
        ):
            continue  # solo se usan sin señales / sin porcentajes: ver abajo
        assert otro != base, clave

    otra = deepcopy(CONFIG)
    otra["disponibilidad"]["pesos"] = {
        "alineacion": 0.1,
        "titularidades": 0.1,
        "minutos": 0.8,
    }
    assert predecir(j, ctx, otra) != base

    sin_datos = features_jugador(
        pct_titular_ult=None, pct_jugo_ult=None, pct_minutos_ult=None
    )
    otra = deepcopy(CONFIG)
    otra["disponibilidad"]["p_titular_sin_datos"] = 0.9
    otra["disponibilidad"]["p_entra_banquillo_defecto"] = 0.9
    ctx2 = contexto([sin_datos])
    assert predecir(sin_datos, ctx2, otra) != predecir(sin_datos, ctx2, CONFIG)

    poca = features_jugador(jornadas_equipo=1)
    otra = deepcopy(CONFIG)
    otra["disponibilidad"]["confianza_minima"] = 0.01
    ctx3 = contexto([poca], fecha_externa=None)
    assert predecir(poca, ctx3, otra).confianza < predecir(poca, ctx3, CONFIG).confianza


def test_la_duda_de_esta_semana_no_cuenta_para_las_siguientes():
    duda = _predecir(estado_externo="duda", prob_titular_externa=0.2)
    assert duda.p_juega_despues > duda.p_juega
    sancionado = _predecir(estado_externo="sancion")
    assert sancionado.p_juega == 0 and sancionado.p_juega_despues > 0.5
    lesionado = _predecir(estado_externo="lesion")
    assert lesionado.p_juega_despues == 0  # la lesión sí se arrastra


def test_una_sancion_de_varios_partidos_se_arrastra():
    larga = _predecir(
        estado_externo="sancion", vuelta_externa="Vuelve en la jornada 20"
    )
    assert larga.p_juega_despues == 0


_NEUTRA = {"logit": 1.0, "log_valor": 0.0, "delta_7d": 0.0, "ultima": 0.0}
CORRECCION = {
    "con_fuente": {**_NEUTRA, "constante": 0.0},
    "sin_fuente": {**_NEUTRA, "log_valor": 0.5, "delta_7d": 2.0, "constante": 0.0},
}


def _corregida(correccion=CORRECCION, **cambios):
    config = deepcopy(CONFIG)
    config["disponibilidad"]["correccion"] = correccion
    j = features_jugador(**{"valor": 5_000_000, **cambios})
    return predecir(j, contexto([j]), config)


def test_correccion_neutra_no_cambia_nada():
    datos = {"prob_titular_externa": 0.6, "valor": 5_000_000}
    assert _corregida(**datos).p_juega == pytest.approx(_predecir(**datos).p_juega)


def test_correccion_sube_a_los_caros_y_a_los_que_suben():
    datos = {"pct_titular_ult": 0.2, "pct_jugo_ult": 0.4, "pct_minutos_ult": 0.2}
    base = _corregida(valor=1_000_000, **datos)  # log(1M) = 0: sin efecto
    caro = _corregida(valor=10_000_000, **datos)
    sube = _corregida(valor=1_000_000, delta_pct_7d=0.3, **datos)
    assert base.p_juega < caro.p_juega < 1
    assert base.p_juega < sube.p_juega < 1
    assert caro.p_titular <= caro.p_juega
    assert caro.p_juega_despues > base.p_juega_despues


def test_correccion_no_resucita_a_una_baja_ni_inventa_sin_valor():
    assert _corregida(estado_externo="lesion").p_juega == 0
    assert _corregida(valor=None).p_juega == _predecir(valor=None).p_juega


def test_correccion_nunca_deja_titular_por_encima_de_juega():
    baja = {**CORRECCION["con_fuente"], "constante": -5.0}
    p = _corregida({"con_fuente": baja, "sin_fuente": baja}, prob_titular_externa=0.9)
    assert p.p_titular == p.p_juega < 0.5
