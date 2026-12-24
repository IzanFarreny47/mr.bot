from datetime import UTC, date, datetime, timedelta

from logic.evaluacion import (
    DatosEvaluacion,
    ResultadoRecomendacion,
    evaluar,
    resumen,
)

DIA = date(2026, 11, 2)
CORTE = datetime(2026, 11, 2, 7, tzinfo=UTC)  # 08:00 de Madrid
MI_ID = 99
JORNADA = {
    "jornada_id": 4053,
    "numero": 12,
    "inicio": datetime(2026, 11, 6, 20, tzinfo=UTC),
    "fin": datetime(2026, 11, 8, 20, tzinfo=UTC),
}


def rec(tipo="puja", accion="pujar", jid=7, importe=1_000_000, rid=1, dia=DIA):
    return {
        "id": rid,
        "fecha": dia,
        "tipo": tipo,
        "accion": accion,
        "jugador_id": jid,
        "importe": importe,
        "fecha_corte": CORTE,
    }


def plantilla(dias: dict[int, set[int]], en_venta=(), clausulas=None, pasos=None):
    """Mi plantilla por día (días tras DIA → jugadores)."""
    clausulas, pasos = clausulas or {}, pasos or {}
    return {
        DIA + timedelta(days=k): {
            j: {
                "clausula": clausulas.get((k, j)),
                "paso": pasos.get((k, j), 0),
                "en_venta": j in en_venta,
            }
            for j in js
        }
        for k, js in dias.items()
    }


def datos(**cambios) -> DatosEvaluacion:
    return DatosEvaluacion(mi_id=MI_ID, jornadas=(JORNADA,), **cambios)


def uno(r, d, ahora):
    """El resultado de `r` (sin ningún dato aún, `evaluar` no lo devuelve)."""
    resultados = evaluar([r], d, ahora)
    return resultados[0] if resultados else ResultadoRecomendacion(r["id"])


DESPUES = datetime(2026, 11, 20, tzinfo=UTC)  # todo resuelto


def test_el_cambio_de_valor_a_1_3_y_7_dias():
    valores = {
        (7, DIA): 1_000_000,
        (7, DIA + timedelta(days=1)): 1_050_000,
        (7, DIA + timedelta(days=3)): 1_100_000,
    }
    r = uno(rec(), datos(valores=valores), DESPUES)
    assert (r.delta_valor_1d, r.delta_valor_3d, r.delta_valor_7d) == (
        50_000,
        100_000,
        None,  # falta el valor del día 7
    )


def test_la_puja_seguida_si_entra_en_mi_plantilla():
    d = datos(plantilla=plantilla({0: set(), 1: {7}}))
    assert uno(rec(), d, DESPUES).seguida is True


def test_la_puja_no_seguida_solo_pasado_el_plazo():
    d = datos(plantilla=plantilla({0: set(), 1: set()}))
    assert uno(rec(), d, CORTE + timedelta(hours=12)).seguida is None
    assert uno(rec(), d, DESPUES).seguida is False


def test_la_puja_habria_perdido_si_otro_pago_mas():
    compra = {
        "jugador_id": 7,
        "fecha": CORTE + timedelta(hours=9),
        "comprador_id": 5,
        "precio": 1_200_000,
    }
    assert uno(rec(), datos(compras=(compra,)), DESPUES).ganaria is False
    barata = {**compra, "precio": 900_000}
    assert uno(rec(), datos(compras=(barata,)), DESPUES).ganaria is True


def test_si_nadie_lo_compro_la_puja_ganaba_pero_solo_cerrada_la_subasta():
    assert uno(rec(), datos(), CORTE + timedelta(hours=2)).ganaria is None
    assert uno(rec(), datos(), DESPUES).ganaria is True


def test_una_compra_de_otra_subasta_no_cuenta():
    tarde = {
        "jugador_id": 7,
        "fecha": CORTE + timedelta(days=5),
        "comprador_id": 5,
        "precio": 9_000_000,
    }
    assert uno(rec(), datos(compras=(tarde,)), DESPUES).ganaria is True


def test_la_venta_seguida_si_sale_o_se_pone_a_la_venta():
    venta = rec("venta", "poner_en_mercado")
    sale = datos(plantilla=plantilla({0: {7}, 2: set()}))
    assert uno(venta, sale, DESPUES).seguida is True
    a_la_venta = datos(plantilla=plantilla({0: {7}, 1: {7}}, en_venta={7}))
    assert uno(venta, a_la_venta, DESPUES).seguida is True
    se_queda = datos(plantilla=plantilla({0: {7}, 1: {7}, 8: {7}}))
    assert uno(venta, se_queda, DESPUES).seguida is False


def test_rechazar_una_oferta_es_quedarse_al_jugador():
    rechazar = rec("oferta_recibida", "rechazar")
    se_queda = datos(plantilla=plantilla({0: {7}, 1: {7}, 3: {7}}))
    assert uno(rechazar, se_queda, DESPUES).seguida is True
    se_va = datos(plantilla=plantilla({0: {7}, 1: set()}))
    assert uno(rechazar, se_va, DESPUES).seguida is False


def test_blindar_seguido_solo_si_sube_el_paso():
    blindar = rec("clausula", "blindar")
    sube = datos(plantilla=plantilla({0: {7}, 1: {7}}, pasos={(0, 7): 0, (1, 7): 2}))
    assert uno(blindar, sube, DESPUES).seguida is True
    # La cláusula crece sola con el valor: eso no es blindar.
    sola = datos(
        plantilla=plantilla({0: {7}, 1: {7}}, clausulas={(0, 7): 1_500, (1, 7): 1_557})
    )
    assert uno(blindar, sola, DESPUES).seguida is False


def test_los_puntos_de_su_jornada_cuando_ya_ha_acabado():
    d = datos(puntos={(7, 4053): 8.0})
    assert uno(rec(), d, JORNADA["fin"] - timedelta(hours=1)).puntos is None
    assert uno(rec(), d, DESPUES).puntos == 8.0


def test_la_alineacion_no_se_evalua_aqui():
    assert evaluar([rec("alineacion", "Alinear 4-3-3", jid=3)], datos(), DESPUES) == []


def test_el_resumen_por_tipo():
    filas = [
        {**rec(), "seguida": True, "delta_valor_7d": 100, "ganaria": True},
        {**rec(rid=2), "seguida": False, "delta_valor_7d": 300, "ganaria": False},
        {**rec(rid=3), "seguida": None, "delta_valor_7d": None, "ganaria": None},
        {**rec("alineacion", "x", jid=3, rid=4), "seguida": None},
    ]
    assert resumen(filas) == {
        "puja": {
            "total": 3,
            "jugadores": 1,
            # El mismo jugador tres días es uno, no tres.
            "con_valor_7d": 1,
            "delta_7d_medio": 200,
            "seguidas": 1,
            "sabidas_si_seguidas": 1,
            "ganarian": 1,
            "pujas_resueltas": 1,
        }
    }


def test_sin_ningun_dato_no_hay_resultado_que_guardar():
    # Una fila vacía impediría sustituir las recomendaciones de hoy al guardarlas otra
    # vez (las que tienen resultado se conservan).
    assert evaluar([rec()], datos(), CORTE + timedelta(hours=1)) == []


def test_el_resumen_separa_las_acciones_opuestas():
    filas = [
        {
            **rec("oferta_recibida", "aceptar"),
            "seguida": True,
            "delta_valor_7d": -100,
            "ganaria": None,
        },
        {
            **rec("oferta_recibida", "rechazar", rid=2),
            "seguida": True,
            "delta_valor_7d": 100,
            "ganaria": None,
        },
    ]
    r = resumen(filas)
    assert set(r) == {"oferta_recibida:aceptar", "oferta_recibida:rechazar"}
    assert r["oferta_recibida:aceptar"]["delta_7d_medio"] == -100
