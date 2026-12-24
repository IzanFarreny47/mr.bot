from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd

from core import backtest_valor
from core.recalibracion import (
    Revision,
    _brusco,
    proponer_rivales,
    proponer_valor,
    revisar_puntos,
    revisar_rivales,
    revisar_valor,
)
from logic import mensajes
from logic.market_trend import VARIABLES
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import modelo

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


def test_m1_m2_avisa_cuando_hay_jornadas_con_alineaciones():
    assert revisar_puntos({"con datos externos": None}, CONFIG).estado == "faltan_datos"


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


def test_m3_un_dia_que_cambia_de_golpe_no_entra_en_la_propuesta():
    valores = _sintetico()
    config = _config(str(INICIO + timedelta(days=90)))
    p = backtest_valor.panel(valores, 14)
    buenos = {
        h: backtest_valor.ajustar(backtest_valor.filas_validas(p, h), h) for h in (1, 7)
    }
    # Los de 7 días, algo desviados (mejorables); los de 1 día, con el signo cambiado.
    config["tendencia_valor"]["pesos_7d"] = {k: v * 0.6 for k, v in buenos[7].items()}
    config["tendencia_valor"]["pesos_1d"] = {k: -v for k, v in buenos[1].items()}
    cambios = proponer_valor(valores, config)
    assert set(cambios) == {"pesos_7d", "calibrado_hasta"}
    config["tendencia_valor"]["pesos_1d"] = {k: v * 0.6 for k, v in buenos[1].items()}
    assert "pesos_1d" in proponer_valor(valores, config)
    config["tendencia_valor"]["pesos_7d"] = {k: -v for k, v in buenos[7].items()}
    assert proponer_valor(valores, config) == {}  # sin los de 7 días, nada
