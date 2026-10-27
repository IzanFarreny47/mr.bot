from dataclasses import replace
from datetime import timedelta

from logic.features import Situacion
from logic.optimizer import CandidatoOnce, mejores_onces
from logic.rules import (
    datos_frescos,
    disponible_pujas,
    plazas_libres,
    tope_exposicion,
    validar_once,
    validar_plan,
    validar_pujas,
    validar_ventas,
)
from logic.tipos import Recomendacion
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import (
    CORTE,
    disponibilidad,
    mi_plantilla,
    plan_de,
    puja,
    rec,
    situacion,
)

POSICIONES = ["POR"] * 2 + ["DEF"] * 6 + ["MED"] * 6 + ["DEL"] * 4


def _once():
    candidatos = [
        CandidatoOnce(i + 1, pos, 4.0, 1.0, 2.0, 6_000_000)
        for i, pos in enumerate(POSICIONES)
    ]
    disps = {c.jugador_id: disponibilidad(c.jugador_id) for c in candidatos}
    return mejores_onces(candidatos, CONFIG, n=1)[0], disps


def test_un_once_del_optimizador_es_valido():
    once, disps = _once()
    assert validar_once(once, disps, CONFIG) == []


def test_formacion_no_permitida():
    once, disps = _once()
    assert validar_once(replace(once, formacion="2-4-4"), disps, CONFIG)
    otra = {"liga": {**CONFIG["liga"], "formaciones": ["4-3-3"]}}
    assert validar_once(replace(once, formacion="4-4-2"), disps, {**CONFIG, **otra})


def test_once_con_menos_de_11_o_repetidos():
    once, disps = _once()
    corto = replace(
        once, titulares=once.titulares[:10], posiciones=once.posiciones[:10]
    )
    assert any("11" in p for p in validar_once(corto, disps, CONFIG))
    repetido = replace(once, titulares=(once.titulares[0],) * 11)
    assert validar_once(repetido, disps, CONFIG)


def test_posiciones_que_no_cuadran_con_la_formacion():
    once, disps = _once()
    sin_portero = replace(once, posiciones=("DEF", *once.posiciones[1:]))
    problemas = validar_once(sin_portero, disps, CONFIG)
    assert any("POR" in p for p in problemas)


def test_nadie_con_p_juega_cero():
    once, disps = _once()
    lesionado = once.titulares[3]
    disps[lesionado] = disponibilidad(lesionado, 0.0)
    assert any(str(lesionado) in p for p in validar_once(once, disps, CONFIG))
    del disps[lesionado]  # sin predicción tampoco vale
    assert validar_once(once, disps, CONFIG)


def test_el_capitan_debe_estar_en_el_once():
    once, disps = _once()
    fuera = replace(once, capitan_id=999)
    assert any("capitán" in p for p in validar_once(fuera, disps, CONFIG))


def test_datos_frescos_hasta_el_limite():
    assert datos_frescos(CORTE - timedelta(hours=30), CORTE, CONFIG)
    assert not datos_frescos(CORTE - timedelta(hours=30, seconds=1), CORTE, CONFIG)
    assert datos_frescos(CORTE, CORTE, CONFIG)


def test_sin_lectura_los_datos_no_son_frescos():
    assert not datos_frescos(None, CORTE, CONFIG)


def test_horas_maximas_salen_de_config():
    leido = CORTE - timedelta(hours=10)
    corto = {**CONFIG, "reglas": {"horas_max_datos": 5}}
    assert datos_frescos(leido, CORTE, CONFIG)
    assert not datos_frescos(leido, CORTE, corto)


# --- Pujas ---------------------------------------------------------------------


def _puja(importe, salida=3_000_000, maxima=5_000_000, jid=20, **detalle):
    d = {"nombre": f"J{jid}", "precio_salida": salida, "puja_maxima": maxima, **detalle}
    return Recomendacion("puja", "pujar", jid, importe, 1.0, 1.0, (), d)


def _sit(saldo=10_000_000, saldo_futuro=None, jugadores=18):
    return Situacion(
        CORTE,
        mis_jugadores=tuple(range(jugadores)),
        saldo=saldo,
        saldo_futuro=saldo_futuro,
    )


def test_pujas_validas_no_dan_problemas():
    assert (
        validar_pujas([_puja(3_500_000), _puja(4_000_000, jid=21)], _sit(), CONFIG)
        == []
    )


def test_las_pujas_juntas_no_pueden_pasar_del_saldo_menos_la_reserva():
    pujas = [_puja(4_000_000), _puja(4_100_000, jid=21)]  # 8,1M > 10M − 2M
    problemas = validar_pujas(pujas, _sit(), CONFIG)
    assert any("saldo disponible" in p for p in problemas)


def test_el_saldo_futuro_manda_sobre_el_saldo():
    pujas = [_puja(3_000_000)]
    assert validar_pujas(pujas, _sit(10_000_000, 4_000_000), CONFIG)
    assert disponible_pujas(_sit(10_000_000, 4_000_000), CONFIG) == 2_000_000


def test_una_puja_con_saldo_negativo_se_rechaza():
    problemas = validar_pujas([_puja(3_000_000)], _sit(-1_000_000), CONFIG)
    assert any("negativo" in p for p in problemas)
    assert disponible_pujas(_sit(-1_000_000), CONFIG) == 0
    assert disponible_pujas(_sit(None), CONFIG) == 0


def test_cada_puja_entre_su_salida_y_su_maxima_y_bajo_la_exposicion():
    assert validar_pujas([_puja(2_900_000)], _sit(), CONFIG)
    assert validar_pujas([_puja(5_100_000)], _sit(30_000_000), CONFIG)
    assert validar_pujas([_puja(4_000_000, tope_exposicion=3_500_000)], _sit(), CONFIG)
    assert not validar_pujas(
        [_puja(3_000_000), _puja(5_000_000, jid=21)], _sit(30_000_000), CONFIG
    )


def test_no_mas_pujas_que_plazas_libres():
    sit = _sit(50_000_000, jugadores=24)  # 1 plaza
    assert plazas_libres(sit, CONFIG) == 1
    problemas = validar_pujas([_puja(3_000_000), _puja(3_000_000, jid=21)], sit, CONFIG)
    assert any("plazas" in p for p in problemas)


def test_el_tope_de_exposicion_es_un_porcentaje_del_patrimonio():
    assert tope_exposicion(100_000_000, CONFIG) == 25_000_000
    assert tope_exposicion(-5, CONFIG) == 0


# --- Ventas (guardarraíl 2) ---


def test_validar_ventas_acepta_vender_al_sobrante():
    assert validar_ventas([18], mi_plantilla(), CONFIG) == []


def test_validar_ventas_rechaza_bajar_de_los_minimos_por_posicion():
    problemas = validar_ventas([1, 2], mi_plantilla(), CONFIG)
    assert any("0 POR" in p for p in problemas)
    assert any("sin un once válido" in p for p in problemas)


def test_validar_ventas_rechaza_dejar_la_plantilla_sin_once():
    sin_delanteros = validar_ventas([15, 16, 17, 18], mi_plantilla(), CONFIG)
    assert any("DEL" in p for p in sin_delanteros)


def test_validar_ventas_no_exige_once_completo_si_ya_no_lo_era():
    mis = [replace(p, p_juega=0.3) if p.jugador_id == 3 else p for p in mi_plantilla()]
    assert validar_ventas([18], mis, CONFIG) == []


def test_con_una_posicion_ya_bajo_el_minimo_se_puede_vender_de_otra():
    # 4 defensas con mínimo 5 (caso real): vender un delantero sobrante sí,
    # vender otro defensa no (empeora una posición que ya estaba corta).
    corta = [p for p in mi_plantilla() if p.jugador_id not in (3, 4)]
    assert validar_ventas([18], corta, CONFIG) == []
    assert any("DEF" in p for p in validar_ventas([5], corta, CONFIG))


# --- Plan del día ---------------------------------------------------------------


def _plan(saldo=10_000_000, *recomendaciones, config=CONFIG):
    return plan_de(
        situacion(mi_plantilla(), saldo=saldo), *recomendaciones, config=config
    )


def test_un_plan_dentro_de_los_limites_es_coherente():
    plan = _plan(
        10_000_000,
        puja(3_000_000, 20),
        rec("clausula", "blindar", 1_000_000, 2),
        rec("clausula", "clausular", 2_000_000, 50),
    )
    assert validar_plan(plan, CONFIG) == []


def test_un_saldo_ya_negativo_antes_de_pagar_cláusulas_no_es_culpa_del_plan():
    # De eso se ocupa D6 (cubrir el saldo); el plan vigila lo que gastan las cláusulas.
    assert validar_plan(_plan(-1_000_000, puja(1_000_000, 20)), CONFIG) == []


def test_las_clausulas_no_pueden_dejar_el_saldo_en_negativo():
    plan = _plan(1_000_000, rec("clausula", "blindar", 2_000_000, 2))
    problemas = validar_plan(plan, CONFIG)
    assert len(problemas) == 2
    assert "hoy" in problemas[0]
    assert "jornada" in problemas[1]


def test_los_ingresos_futuros_no_pagan_una_clausula_de_hoy():
    plan = _plan(
        1_000_000,
        rec("oferta_recibida", "aceptar", 9_000_000, 1),
        rec("clausula", "blindar", 2_000_000, 2),
    )
    (problema,) = validar_plan(plan, CONFIG)
    assert "hoy" in problema


def test_no_pueden_entrar_mas_jugadores_que_plazas_libres():
    plan = _plan(50_000_000, *[puja(100_000, 20 + i) for i in range(8)])  # 7 libres
    (problema,) = validar_plan(plan, CONFIG)
    assert "caben" in problema


def test_aceptar_una_oferta_libera_una_plaza():
    pujas = [puja(100_000, 20 + i) for i in range(8)]
    plan = _plan(50_000_000, *pujas, rec("oferta_recibida", "aceptar", 1_000_000, 1))
    assert validar_plan(plan, CONFIG) == []


def test_no_se_pueden_hacer_mas_clausulazos_de_los_del_dia():
    maximo = CONFIG["liga"]["clausulazos_hechos_max_dia"]
    clausulazos = [
        rec("clausula", "clausular", 100_000, 50 + i) for i in range(maximo + 1)
    ]
    (problema,) = validar_plan(_plan(50_000_000, *clausulazos), CONFIG)
    assert "clausulazos" in problema
