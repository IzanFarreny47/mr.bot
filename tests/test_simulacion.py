"""«¿Y si lo hubiera comprado?»: lo esperado frente a lo que pasó, se comprara o no."""

from datetime import timedelta

import pytest

import main
from core import simulacion
from core.recalibracion import revisar_compras
from core.simulacion import simular
from core.tiempo import dia_madrid
from logic import mensajes
from logic.simulacion import CompraSimulada, resumir
from tests.builders import (
    CONFIG_MOTOR,
    CORTE,
    con_mercado,
    liga_con_fichable,
    oferta_fichable,
)

YO, RIVAL = 99, 5
AHORA = CORTE + timedelta(days=30)


def _caso(**cambios):
    base = {
        "jugador_id": 1,
        "nombre": "Fichable <x>",
        "corte": CORTE,
        "precio_salida": 5_000_000,
        "valor": 5_000_000,
        "clasificacion": "clara",
        "puja": 5_200_000,
        "propuesta": 5_300_000,
        "precio_rival": None,
        "comprada_por_mi": False,
        "dinero_esperado": 400_000,
        "dinero_real": 300_000,
        "puntos_esperados": 2.0,
        "puntos_reales": 3.0,
        "puntos_pendientes": 0.0,
        "jornadas": 2,
        "euros_por_punto": 250_000,
    }
    return CompraSimulada(**{**base, **cambios})


def test_beneficio_es_valor_mas_puntos_menos_lo_pagado():
    c = _caso()
    assert c.beneficio_esperado() == 5_000_000 + 400_000 + 500_000 - 5_200_000
    assert c.beneficio_real() == 5_000_000 + 300_000 + 750_000 - 5_200_000
    assert _caso(puja=None).beneficio_real() == 1_050_000  # a precio de salida


def test_resumen_cuenta_solo_las_pujas_que_se_ganaban_y_separa_las_no_seguidas():
    r = resumir(
        [
            _caso(),
            _caso(comprada_por_mi=True),
            _caso(
                precio_rival=6_000_000, dinero_real=9_000_000
            ),  # se la llevaba un rival
            _caso(clasificacion="interesante", dinero_real=-2_000_000),
            _caso(clasificacion="no", puja=None, propuesta=None),
        ]
    )
    assert r.ofertas == 5
    assert (r.grupos["clara"].n, r.grupos["interesante"].n) == (2, 1)
    assert (r.compensaban.n, r.sin_seguir.n, r.sin_seguir.aciertos) == (3, 2, 1)
    assert r.descartadas.n == 1
    assert r.mejor.dinero_real == 300_000 and r.peor.dinero_real == -2_000_000
    assert r.ratio_puntos == pytest.approx(1.5)


def test_solo_se_reprocha_lo_que_se_propuso_y_a_ese_precio():
    # Compensaba según los modelos de ahora, pero ese día no se propuso.
    r = resumir([_caso(propuesta=None), _caso()])
    assert (r.compensaban.n, r.sin_seguir.n) == (2, 1)
    assert r.sin_seguir.real == _caso().beneficio_real(5_300_000)


def test_lo_que_falta_por_saber_no_cuenta_como_cero():
    # La puja pagaba 4 jornadas y solo se sabe una: las demás, lo esperado.
    c = _caso(puntos_esperados=2.0, puntos_reales=2.0, puntos_pendientes=2.0)
    assert c.medible
    assert c.beneficio_real() == 5_000_000 + 300_000 + 4 * 250_000 - 5_200_000
    nada = _caso(puntos_esperados=0.0, puntos_reales=0.0, puntos_pendientes=6.0)
    r = resumir([c, nada])
    assert not nada.medible and r.sin_medir == 1 and r.compensaban.n == 1


def test_sin_casos_no_falla():
    r = resumir([])
    assert r.compensaban is r.sin_seguir is r.ratio_dinero is None
    assert revisar_compras(r).estado == "faltan_datos"
    assert mensajes._simulacion(r) == [] == mensajes._simulacion(None)
    assert "Aún no hay" in main.texto_simulacion(r)


def test_revision_avisa_si_las_recomendadas_salen_mal():
    bien, mal = _caso(), _caso(dinero_real=-3_000_000)
    assert revisar_compras(resumir([bien] * 25)).estado == "al_dia"
    assert revisar_compras(resumir([mal] * 25)).estado == "revisar"


def test_mensaje_y_texto():
    r = resumir([_caso(), _caso(dinero_real=-2_000_000)])
    texto = "\n".join(mensajes._simulacion(r))
    assert "Bien 1/2" in texto and "Fichable &lt;x&gt;" in texto
    assert "👍" in texto and "👎" in texto
    assert "Te propuse y no hiciste" in main.texto_simulacion(r)


class _Bd:
    """Una lectura del mercado con el delantero 16 (vale 9 puntos por partido)."""

    def valores_hasta(self, dia, dias):
        return []

    def __init__(self, compras=(), puntos=9, filas=None, sube=500_000, pujas=()):
        self.compras, self.puntos, self.sube = list(compras), puntos, sube
        self.pujas = list(pujas)
        self.filas = filas or {100 + k: 16 for k in range(1, 12)}

    def ultima_recogida_buena(self):
        return AHORA

    def compras_desde(self, desde):
        return self.compras

    def recomendaciones_desde(self, desde):
        return self.pujas

    def mi_id(self):
        return YO

    def lecturas_mercado(self, desde, hasta):
        return [c for c in (CORTE, CORTE + timedelta(hours=1)) if desde <= c <= hasta]

    def filas_por_jornada(self):
        return self.filas

    def jornadas_todas(self):
        return [
            {
                "jornada_id": 100 + k,
                "numero": k,
                "inicio": CORTE + timedelta(days=7 * (k - 7) - 2),
                "fin": CORTE + timedelta(days=7 * (k - 7)),
            }
            for k in range(1, 12)
        ]

    def valores_entre(self, ids, desde, hasta):
        dia = dia_madrid(CORTE)
        return {
            (16, dia): 6_000_000,
            (16, dia + timedelta(days=7)): 6_000_000 + self.sube,
        }

    def puntos_en_jornadas(self, ids):
        return {(16, 100 + k): self.puntos for k in range(1, 12)}


@pytest.fixture
def mercado(monkeypatch):
    monkeypatch.setattr(simulacion, "cargar_datos", lambda *_: liga_con_fichable())
    monkeypatch.setattr(
        simulacion,
        "cargar_situacion",
        lambda bd, c: con_mercado(oferta_fichable()),
    )


def _compra(comprador, precio):
    return {
        "jugador_id": 16,
        "fecha": CORTE + timedelta(hours=10),
        "comprador_id": comprador,
        "precio": precio,
    }


def test_simula_una_oferta_una_vez_aunque_se_lea_dos(mercado):
    (c,) = simular(_Bd(), CONFIG_MOTOR, AHORA, 60)
    assert c.jugador_id == 16 and c.dinero_real == 500_000
    assert c.puja >= 5_000_000 and c.gana(c.puja)  # nadie lo compró
    assert not c.comprada_por_mi and c.jornadas == 4 and c.puntos_pendientes == 0


def test_los_puntos_reales_se_apartan_de_lo_esperado_lo_que_el_jugador(mercado):
    (bueno,) = simular(_Bd(puntos=14), CONFIG_MOTOR, AHORA, 60)
    (malo,) = simular(_Bd(puntos=0), CONFIG_MOTOR, AHORA, 60)
    assert malo.puntos_esperados == bueno.puntos_esperados > 0
    assert malo.puntos_reales < malo.puntos_esperados < bueno.puntos_reales


def test_si_un_rival_pago_mas_la_puja_no_ganaba(mercado):
    (c,) = simular(_Bd([_compra(RIVAL, 90_000_000)]), CONFIG_MOTOR, AHORA, 60)
    assert not c.gana(c.puja) and not c.comprada_por_mi
    (c,) = simular(_Bd([_compra(YO, 90_000_000)]), CONFIG_MOTOR, AHORA, 60)
    assert c.gana(c.puja) and c.comprada_por_mi


def test_una_jornada_a_medio_leer_no_cuenta(mercado):
    filas = {100 + k: 16 for k in range(1, 12)} | {109: 5}
    (c,) = simular(_Bd(filas=filas), CONFIG_MOTOR, AHORA, 60)
    assert c.jornadas == 3 and c.puntos_pendientes > 0


def test_lo_de_hace_menos_de_una_semana_espera(mercado):
    assert simular(_Bd(), CONFIG_MOTOR, CORTE + timedelta(days=3), 60) == []


def test_la_propuesta_es_la_de_ese_dia_por_esa_oferta(mercado):
    def puja(horas, importe, tipo="puja"):
        return {
            "tipo": tipo,
            "jugador_id": 16,
            "importe": importe,
            "fecha_corte": CORTE + timedelta(hours=horas),
        }

    pujas = [puja(-200, 1), puja(0, 5_100_000), puja(1, 9, tipo="venta")]
    (c,) = simular(_Bd(pujas=pujas), CONFIG_MOTOR, AHORA, 60)
    assert c.propuesta == 5_100_000
    (c,) = simular(_Bd(), CONFIG_MOTOR, AHORA, 60)
    assert c.propuesta is None


def test_lo_que_vende_otro_manager_no_se_mide(monkeypatch):
    monkeypatch.setattr(simulacion, "cargar_datos", lambda *_: liga_con_fichable())
    monkeypatch.setattr(
        simulacion,
        "cargar_situacion",
        lambda bd, c: con_mercado(oferta_fichable(vendedor=RIVAL)),
    )
    assert simular(_Bd(), CONFIG_MOTOR, AHORA, 60) == []


def test_se_simula_con_el_recorte_por_riesgo_como_el_bot(mercado, monkeypatch):
    from logic import recommender

    vistos = []
    original = recommender.evaluar_oferta

    def espia(*args):
        vistos.append(args[9])
        return original(*args)

    monkeypatch.setattr(recommender, "evaluar_oferta", espia)
    simular(_Bd(), CONFIG_MOTOR, AHORA, 60)
    assert vistos and vistos[0].jugador_id == 16
