from dataclasses import replace
from datetime import timedelta

from logic.availability import PrediccionDisponibilidad
from logic.optimizer import CandidatoOnce, mejores_onces
from logic.rules import datos_frescos, validar_once
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import CORTE

POSICIONES = ["POR"] * 2 + ["DEF"] * 6 + ["MED"] * 6 + ["DEL"] * 4


def _disp(jid, p=1.0):
    return PrediccionDisponibilidad(jid, p, p, p, 80, 1.0, ())


def _once():
    candidatos = [
        CandidatoOnce(i + 1, pos, 4.0, 1.0, 2.0, 6_000_000)
        for i, pos in enumerate(POSICIONES)
    ]
    disps = {c.jugador_id: _disp(c.jugador_id) for c in candidatos}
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
    disps[lesionado] = _disp(lesionado, 0.0)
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
