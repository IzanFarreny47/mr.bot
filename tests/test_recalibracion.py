from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd

from core import backtest_valor
from core.recalibracion import (
    Revision,
    _brusco,
    proponer_puntos,
    proponer_rivales,
    proponer_valor,
    revisar_datos,
    revisar_puntos,
    revisar_rivales,
    revisar_sesgos,
    revisar_valor,
)
from logic import mensajes
from logic.market_trend import VARIABLES
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import casos_de_puntos, modelo

INICIO = date(2026, 1, 1)


def _sintetico(meses=5, jugadores=30):
    """Valores con una inercia conocida (como en test_backtest_valor)."""
    rng = np.random.default_rng(2)
    filas = []
    for jid in range(jugadores):
        v, tendencia = 1_000_000.0, 0.0
        for d in range(30 * meses):
            tendencia = 0.9 * tendencia + rng.normal(0, 0.004)
            v *= 1 + tendencia
            filas.append((jid, INICIO + timedelta(days=d), round(v)))
    return pd.DataFrame(filas, columns=["jugador_id", "fecha", "valor"])


def _config(calibrado_hasta, pesos=None):
    config = deepcopy(CONFIG)
    config["features"] = {"dias_volatilidad": 14}
    config["tendencia_valor"]["calibrado_hasta"] = calibrado_hasta
    config["tendencia_valor"]["pesos_7d"] = pesos or {v: 0.0 for v in VARIABLES}
    return config


def test_m3_sin_bastantes_dias_nuevos_no_propone_nada():
    hoy = INICIO + timedelta(days=150)
    r = revisar_valor(_sintetico(), _config(str(hoy - timedelta(days=10))), hoy)
    assert r.estado == "faltan_datos"


def test_m3_propone_si_recalibrar_mejora_en_los_dias_nuevos():
    # Pesos a 0 ("no cambia"): con inercia de verdad, recalibrar mejora mucho y los
    # pesos cambian de golpe (de 0 a algo): a revisar.
    hoy = INICIO + timedelta(days=150)
    r = revisar_valor(_sintetico(), _config(str(INICIO + timedelta(days=90))), hoy)
    assert r.estado == "revisar"
    assert "recalibrar baja el error" in r.texto


def test_brusco():
    assert not _brusco(0.5, 0.6, 3.0)
    assert _brusco(0.5, 2.0, 3.0)
    assert _brusco(0.5, -0.5, 3.0)  # cambia de signo
    assert not _brusco(0.0001, 0.0002, 3.0)  # despreciables


def _ofertas(n, compradas, valor=500_000):
    cierre = datetime(2026, 12, 1, 16, tzinfo=UTC)
    return [
        {
            "jugador_id": j,
            "fecha_cierre": cierre,
            "precio_salida": valor,
            "valor": valor,
            "vendedor_id": None,
            "posicion": "DEL",
            "comprada": j < compradas,
        }
        for j in range(n)
    ]


def _config_rivales(**cambios):
    config = deepcopy(CONFIG)
    config["rivales"] |= {"calibrado_hasta": "2026-11-01", **cambios}
    return config


def test_m5_pocas_ofertas_nuevas():
    r = revisar_rivales(_ofertas(50, 5), modelo(), _config_rivales())
    assert r.estado == "faltan_datos"


def test_m5_propone_si_lo_comprado_se_aparta_del_modelo():
    # q_base de prueba alto: el modelo predice mucho más del 2 % observado.
    r = revisar_rivales(_ofertas(150, 3), modelo(), _config_rivales())
    assert r.estado in ("propuesta", "revisar")
    assert "compran el 2 %" in r.texto


def test_m5_al_dia_si_cuadra():
    config = _config_rivales(q_base=0.0)
    r = revisar_rivales(_ofertas(150, 0), modelo(), config)
    assert r.estado == "al_dia"


def _config_puntos(correccion, previa):
    config = _config("2026-06-01")
    config["disponibilidad"] |= {
        "calibrado_hasta": "2026-11-01",
        "correccion": {"con_fuente": correccion, "sin_fuente": correccion},
    }
    config["puntos_esperados"] |= {"previa_precio": previa, "prior_partidos": 20}
    return config


MALA = {"logit": 0.0, "log_valor": 0.0, "delta_7d": 0.0, "ultima": 0.0}
MALOS = ({**MALA, "constante": -2.0}, {"constante": 1.0, "log_valor": 0.0})


def test_m1_m2_espera_a_tener_jornadas_nuevas():
    casos = casos_de_puntos(jornadas=8, fin_ultima=date(2026, 11, 8))
    r = revisar_puntos(casos, _config_puntos(*MALOS))
    assert r.estado == "faltan_datos" and "1 de 3" in r.texto


def test_m1_m2_propone_si_reajustar_acierta_mas_y_lo_propuesto_queda_al_dia():
    casos = casos_de_puntos(jornadas=12, fin_ultima=date(2026, 12, 6))
    assert revisar_puntos(casos, _config_puntos(*MALOS)).estado == "propuesta"
    cambios = proponer_puntos(casos)
    assert cambios["disponibilidad"]["calibrado_hasta"] == "2026-12-06"
    buena = cambios["disponibilidad"]["correccion"]["sin_fuente"]
    config = _config_puntos(buena, cambios["puntos_esperados"]["previa_precio"])
    assert revisar_puntos(casos, config).estado != "propuesta"


def test_el_semanal_dice_modelos_al_dia_o_lo_que_toca():
    al_dia = [Revision("M3", "al_dia", "x"), Revision("M5", "faltan_datos", "y")]
    assert mensajes._modelos(al_dia) == ["", "✅ Modelos al día: nada que recalibrar"]
    toca = [Revision("M3", "propuesta", "baja el error <mucho>")]
    texto = "\n".join(mensajes._modelos(toca))
    assert "🔧 <b>M3</b>: baja el error &lt;mucho&gt;" in texto
    assert mensajes._modelos(None) == []


# --- Lo que se propone aplicar desde el menú -----------------------------------------


def _viejas(n, compradas):
    antes = datetime(2026, 10, 1, 16, tzinfo=UTC)
    return [{**o, "fecha_cierre": antes} for o in _ofertas(n, compradas)]


def test_m5_propone_solo_con_las_ofertas_nuevas_y_solo_en_su_franja():
    config = _config_rivales(q_base=[0.1, 0.1, 0.1], franjas_valor=[10**6, 10**7])
    config["recalibracion"]["cambio_brusco"] = 1000.0
    nuevas = _ofertas(150, 3)
    con_viejas = proponer_rivales([*_viejas(400, 390), *nuevas], modelo(), config)
    assert con_viejas == proponer_rivales(nuevas, modelo(), config)
    assert con_viejas["q_base"][0] < 0.1 and con_viejas["q_base"][1:] == [0.1, 0.1]
    assert con_viejas["calibrado_hasta"] == "2026-12-01"


def test_m5_no_propone_un_cambio_de_golpe_ni_nada_si_cuadra():
    config = _config_rivales(q_base=0.3)
    config["recalibracion"]["cambio_brusco"] = 1.5
    assert proponer_rivales(_ofertas(150, 3), modelo(), config) == {}
    config = _config_rivales(q_base=0.0)
    assert proponer_rivales(_ofertas(150, 0), modelo(), config) == {}


def test_m3_un_dia_que_cambia_de_golpe_se_queda_como_estaba():
    valores = _sintetico()
    config = _config(str(INICIO + timedelta(days=90)))
    cfg = config["tendencia_valor"]
    p = backtest_valor.panel(valores, 14)
    buenos = {
        h: backtest_valor.ajustar(backtest_valor.filas_validas(p, h), h) for h in (1, 7)
    }

    def por(h, factor):
        return {k: v * factor for k, v in buenos[h].items()}

    # Los de 7 días, algo desviados (mejorables); los de 1 día, con el signo cambiado.
    cfg["pesos_7d"], cfg["pesos_1d"] = por(7, 0.75), por(1, -1)
    cambios = proponer_valor(valores, config)
    assert cambios["pesos_7d"] != cfg["pesos_7d"]
    assert cambios["pesos_1d"] == cfg["pesos_1d"]
    cfg["pesos_1d"] = por(1, 0.75)
    assert proponer_valor(valores, config)["pesos_1d"] != cfg["pesos_1d"]
    cfg["pesos_7d"] = por(7, -1)
    assert proponer_valor(valores, config) == {}  # sin los de 7 días, nada


def test_m3_propone_por_franjas_de_precio():
    valores = _sintetico()
    config = _config(str(INICIO + timedelta(days=90)))
    cfg = config["tendencia_valor"]
    cfg["franjas_valor"] = [1_000_000]
    p = backtest_valor.panel(valores, 14)
    for h in (1, 7):
        nuevos = backtest_valor.ajustar(
            backtest_valor.filas_validas(p, h), h, [1_000_000]
        )
        cfg[f"pesos_{h}d"] = [{k: v * 0.75 for k, v in w.items()} for w in nuevos]
    cambios = proponer_valor(valores, config)
    assert len(cambios["pesos_7d"]) == 2 and cambios["franjas_valor"] == [1_000_000]


def test_un_cambio_disparatado_en_los_caros_no_lo_tapan_los_baratos():
    from core.recalibracion import _cambia_de_golpe

    n = 400
    filas = pd.DataFrame({v: [0.0] * n for v in VARIABLES})
    filas["fecha"] = pd.Timestamp("2026-12-01")
    filas["valor"] = [500_000.0] * (n // 2) + [20_000_000.0] * (n // 2)
    filas["d1"] = [0.1] * (n // 2) + [0.001] * (n // 2)
    pesos = {**{v: 0.0 for v in VARIABLES}, "d1": 1.0, "constante": 0.0}
    al_reves = {**pesos, "d1": -1.0}
    franjas = [1_000_000]
    assert not _cambia_de_golpe(filas, [pesos] * 2, [pesos] * 2, franjas, 0.5)
    assert _cambia_de_golpe(filas, [pesos] * 2, [pesos, al_reves], franjas, 0.5)


# --- Fallos hacia un lado y datos que no llegan ----------------------------------


def _con_ep(casos, ep):
    return [replace(c, ep=ep(c)) for c in casos]


def _acertados():
    """Lo previsto es lo que pasó: ningún sesgo."""
    return _con_ep(casos_de_puntos(), lambda c: c.puntos)


def test_sin_sesgo_esta_al_dia():
    assert revisar_sesgos(_acertados(), CONFIG).estado == "al_dia"


def test_avisa_si_a_los_caros_les_quita_puntos():
    caros = _con_ep(
        _acertados(), lambda c: c.puntos - (3 if c.jugador.valor > 12e6 else 0)
    )
    r = revisar_sesgos(caros, CONFIG)
    assert r.estado == "revisar"
    assert "> 12M: predice 3,0 pts de menos" in r.texto
    assert "< 2M" not in r.texto


def test_un_sesgo_pequeno_o_viejo_no_avisa():
    pequeno = _con_ep(_acertados(), lambda c: c.puntos + 0.3)
    assert revisar_sesgos(pequeno, CONFIG).estado == "al_dia"
    viejo = _con_ep(_acertados(), lambda c: c.puntos + (5 if c.jornada < 2 else 0))
    assert revisar_sesgos(viejo, CONFIG).estado == "al_dia"


def test_con_pocos_casos_no_se_opina_de_sesgos():
    assert revisar_sesgos([], CONFIG).estado == "faltan_datos"
    assert revisar_sesgos(casos_de_puntos(1, 10), CONFIG).estado == "faltan_datos"


def test_avisa_si_hace_semanas_que_no_se_puede_medir_ninguna_jornada():
    casos = casos_de_puntos(3)
    ultima = max(c.fin for c in casos)
    nuevas = [ultima + timedelta(days=7 * k) for k in (1, 2)]
    assert revisar_datos(casos, [ultima], ultima + timedelta(days=90)) is None
    assert revisar_datos(casos, [ultima, *nuevas], nuevas[0] + timedelta(20)) is None
    r = revisar_datos(casos, [ultima, *nuevas], nuevas[0] + timedelta(days=22))
    assert r.estado == "revisar"
    assert r.texto.startswith("2 jornadas")
    # Sin ningún caso medido (base de datos nueva): cuenta desde la primera acabada.
    assert revisar_datos([], nuevas, nuevas[0] + timedelta(days=22)) is not None
    assert revisar_datos([], [], ultima) is None
