from copy import deepcopy

import pytest

from logic.availability import PrediccionDisponibilidad
from logic.expected_points import predecir, predecir_todos
from logic.features import MediaPosicion, PartidoFuturo
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import contexto, features_jugador


def _disp(p_juega=1.0, confianza=1.0, jugador_id=1):
    return PrediccionDisponibilidad(
        jugador_id, p_juega, p_juega, p_juega, 80 * p_juega, confianza, ()
    )


def _partidos(*rivales_locales):
    return tuple(
        PartidoFuturo(200 + i, i + 1, rival, local, None)
        for i, (rival, local) in enumerate(rivales_locales)
    )


def _predecir(p_juega=1.0, ctx_extra=None, config=CONFIG, **cambios):
    j = features_jugador(**cambios)
    ctx = contexto([j], **(ctx_extra or {}))
    return predecir(j, _disp(p_juega), ctx, config)


def test_un_partido_de_15_se_tira_hacia_la_media_de_la_posicion():
    p = _predecir(partidos=1, media_partido=15.0, ewma=15.0, media_jornada=15.0)
    assert p.mu_partido == pytest.approx((15 + 5 * 4) / 6)
    assert abs(p.mu_partido - 4) < abs(p.mu_partido - 15)
    assert any("Pocos partidos" in f.descripcion for f in p.factores)


def test_con_muchos_partidos_se_parece_a_su_media():
    p = _predecir(partidos=20, media_partido=8.0, ewma=8.0, media_jornada=8.0)
    assert p.mu_partido == pytest.approx((160 + 20) / 25)
    assert abs(p.mu_partido - 8) < abs(p.mu_partido - 4)


def test_sin_partidos_usa_la_media_de_la_posicion():
    p = _predecir(
        partidos=0, media_partido=None, ewma=None, media_jornada=None, desviacion=None
    )
    assert p.mu_partido == pytest.approx(4.0)
    # Suelo de confianza: un fichaje sin partidos no queda descartado del todo.
    assert p.confianza == CONFIG["disponibilidad"]["confianza_minima"]


def test_posicion_sin_media_usa_la_media_de_todas():
    ctx = {
        "medias_posicion": {
            "POR": MediaPosicion(2.0, 2.0, 5, 50),
            "MED": MediaPosicion(6.0, 4.0, 5, 50),
        }
    }
    p = _predecir(partidos=0, media_partido=None, ewma=None, ctx_extra=ctx)
    assert p.mu_partido == pytest.approx(4.0)


def test_forma_acotada():
    # base = (50 + 20) / 15; el cociente 2 se recorta a 1,4 → 1 + 0,5 × 0,4
    base = 70 / 15
    p = _predecir(ewma=10.0, media_jornada=5.0)
    assert p.mu_partido == pytest.approx(base * 1.2)
    baja = _predecir(ewma=0.5, media_jornada=5.0)  # 0,1 → 0,6 → 1 − 0,5 × 0,4
    assert baja.mu_partido == pytest.approx(base * 0.8)
    media = _predecir(ewma=5.5, media_jornada=5.0)  # 1,1 sin recortar
    assert media.mu_partido == pytest.approx(base * 1.05)
    assert any("Forma" in f.descripcion for f in p.factores)


def test_rival_que_concede_mas_sube_y_el_que_concede_menos_baja():
    ctx = {"fuerza_rival": {(30, "DEL"): 1.15, (31, "DEL"): 0.8}}
    p = _predecir(proximos=_partidos((30, None), (31, None), (32, None)), ctx_extra=ctx)
    base = p.mu_partido
    assert p.ep_jornadas[0].mu == pytest.approx(base * 1.15)
    assert p.ep_jornadas[1].mu == pytest.approx(base * 0.8)
    assert p.ep_jornadas[2].mu == pytest.approx(base)  # rival sin datos
    assert any("Rival débil" in f.descripcion for f in p.factores)


def test_local_y_visitante_son_simetricos():
    ctx = {"factor_local": {"DEL": 1.1}}
    p = _predecir(
        proximos=_partidos((30, True), (30, False), (30, None)), ctx_extra=ctx
    )
    base = p.mu_partido
    assert [e.mu for e in p.ep_jornadas] == pytest.approx(
        [base * 1.1, base * 0.9, base]
    )
    assert any("casa" in f.descripcion for f in p.factores)


def test_descuento_gamma_exacto():
    j = features_jugador(proximos=_partidos((30, None), (31, None), (32, None)))
    p = predecir(j, _disp(0.8), contexto([j]), CONFIG)
    eps = [e.ep for e in p.ep_jornadas]
    assert eps == pytest.approx([0.8 * p.mu_partido] * 3)
    assert p.ep_proxima == pytest.approx(eps[0])
    assert p.ep_horizonte == pytest.approx(eps[0] + 0.85 * eps[1] + 0.85**2 * eps[2])


def test_el_horizonte_limita_las_jornadas():
    rivales = [(30 + i, None) for i in range(6)]
    p = _predecir(proximos=_partidos(*rivales))
    assert len(p.ep_jornadas) == 4


def test_sin_proximos_ep_cero():
    p = _predecir(proximos=())
    assert p.ep_proxima == 0
    assert p.ep_horizonte == 0
    assert p.ep_jornadas == ()
    assert p.p20 == p.p80 == 0
    assert p.mu_partido > 0


def test_cuantiles_ordenados():
    p = _predecir(0.9, proximos=_partidos((30, None)))
    assert p.p20 <= p.p80
    assert p.p20 >= -3
    segura = _predecir(1.0, proximos=_partidos((30, None)))
    assert segura.p20 < segura.mu_partido < segura.p80


def test_cuantiles_con_p_juega_cero():
    p = _predecir(0.0, proximos=_partidos((30, None)))
    assert p.p20 == p.p80 == 0
    assert p.ep_proxima == 0


def test_cuantil_con_posibilidad_de_no_jugar():
    # con p_juega = 0,5 la mitad de la masa está en 0: el p20 queda en 0 o por debajo
    p = _predecir(0.5, proximos=_partidos((30, None)))
    assert p.p20 <= 0.0
    assert p.p80 > 0


def test_cuantiles_reproducen_una_normal():
    # normal(mu, sigma) conocida: p80 ≈ mu + 0,8416 sigma; sigma = (10·3 + 5·3) / 15
    p = _predecir(proximos=_partidos((30, None)))
    assert p.p80 == pytest.approx(p.mu_partido + 0.8416 * 3.0, abs=0.01)
    assert p.p20 == pytest.approx(p.mu_partido - 0.8416 * 3.0, abs=0.01)


def test_confianza_baja_con_pocos_partidos():
    pocos = _predecir(partidos=2)
    muchos = _predecir(partidos=8)
    assert pocos.confianza == pytest.approx(0.25)
    assert muchos.confianza == pytest.approx(1.0)
    j = features_jugador(partidos=8)
    p = predecir(j, _disp(1.0, confianza=0.5), contexto([j]), CONFIG)
    assert p.confianza == pytest.approx(0.5)


def test_factor_de_probabilidad_de_jugar():
    p = _predecir(0.55, proximos=_partidos((30, None)))
    assert any("Probabilidad de jugar 55 %" in f.descripcion for f in p.factores)
    assert 1 <= len(p.factores) <= 4


def test_predecir_todos():
    a = features_jugador(jugador_id=1, proximos=_partidos((30, None)))
    b = features_jugador(jugador_id=2)
    ctx = contexto([a, b])
    disps = {1: _disp(1.0, jugador_id=1), 2: _disp(0.0, jugador_id=2)}
    r = predecir_todos(ctx, disps, CONFIG)
    assert set(r) == {1, 2}
    assert r[1].ep_proxima > 0


def test_los_parametros_salen_de_config():
    j = features_jugador(
        partidos=3,
        media_partido=8.0,
        ewma=9.0,
        media_jornada=5.0,
        proximos=_partidos((30, True)),
    )
    ctx = contexto([j], fuerza_rival={(30, "DEL"): 1.2}, factor_local={"DEL": 1.1})
    disp = _disp(0.8)
    base = predecir(j, disp, ctx, CONFIG)
    cambios = {
        "prior_partidos": 10,
        "peso_forma": 0.9,
        "forma_max": 1.1,
        "puntos_minimos": 5,
        "partidos_confianza_plena": 20,
    }
    for clave, valor in cambios.items():
        otra = deepcopy(CONFIG)
        otra["puntos_esperados"][clave] = valor
        assert predecir(j, disp, ctx, otra) != base, clave
    otra = deepcopy(CONFIG)
    otra["descuento_jornadas"] = 0.5
    otra["horizonte_jornadas"] = 1
    assert predecir(j, disp, ctx, otra).ep_horizonte == pytest.approx(
        base.ep_jornadas[0].ep
    )


def _con_previa(**extra):
    config = deepcopy(CONFIG)
    config["puntos_esperados"] |= {
        "previa_precio": {"constante": 4.0, "log_valor": 1.0, "POR": -0.5},
        "peso_forma": 0.0,
        **extra,
    }
    return config


def test_a_las_estrellas_cada_millon_les_suma():
    sin = {"partidos": 0, "media_partido": None, "ewma": None, "proximos": ()}
    previa = {"constante": 4.0, "log_valor": 0.0, "millon_caro": 0.5}
    config = _con_previa(previa_precio=previa)
    puntos = [
        _predecir(config=config, valor=v, **sin).mu_partido
        for v in (5_000_000, 12_000_000, 14_000_000, 20_000_000)
    ]
    assert puntos == pytest.approx([4.0, 4.0, 5.0, 8.0])


def test_previa_por_precio_para_quien_no_ha_jugado():
    sin = {"partidos": 0, "media_partido": None, "ewma": None, "proximos": ()}
    caro = _predecir(config=_con_previa(), valor=20_000_000, **sin)
    barato = _predecir(config=_con_previa(), valor=1_000_000, **sin)
    assert barato.mu_partido == pytest.approx(4.0)
    assert caro.mu_partido > barato.mu_partido + 2
    assert "los de su precio" in caro.factores[0].descripcion
    # Sin valor, la media de su posición (DEL: 4).
    assert _predecir(config=_con_previa(), valor=None, **sin).mu_partido == 4


def test_peso_rival_encoge_la_fuerza_del_rival():
    extra = {"fuerza_rival": {(30, "DEL"): 1.4}}
    futuro = {"proximos": _partidos((30, None))}
    entero = _predecir(ctx_extra=extra, **futuro)
    mitad = _predecir(ctx_extra=extra, config=_con_mitad(), **futuro)
    neutro = _predecir(**futuro)
    assert entero.ep_proxima / neutro.ep_proxima == pytest.approx(1.4)
    assert mitad.ep_proxima / neutro.ep_proxima == pytest.approx(1.2)


def _con_mitad():
    config = deepcopy(CONFIG)
    config["puntos_esperados"]["peso_rival"] = 0.5
    return config
