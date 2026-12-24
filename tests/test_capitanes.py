"""Capitanes x3 que faltan y reparto del dinero entre pujas y clausulazos."""

import dataclasses
from copy import deepcopy
from datetime import timedelta

import pytest

from logic.capitanes import capitanes_que_faltan
from tests.builders import (
    CONFIG_CLAUSULAS,
    CORTE,
    con_clausulas,
    contexto_de,
    liga,
    liga_con_fichable,
    mi_plantilla,
    motor,
    oferta_mercado,
    perfil,
    situacion,
)
from tests.builders import CONFIG_MODELOS as CONFIG

CFG = {**CONFIG, "capitanes": {"maximo": 2, "mejora_minima": 1.5}}


def _faltan(candidatos, config=CFG, mis=None, **cambios):
    mis = mi_plantilla() if mis is None else mis
    por_id = {p.jugador_id: p for p in candidatos}
    return capitanes_que_faltan(
        situacion(mis, **cambios),
        mis,
        contexto_de([*mis, *candidatos]),
        por_id.get,
        config,
    )


def test_un_capitan_que_no_llega_a_la_jornada_no_se_propone():
    """D1 decía que la puja no llega y aquí salía como capitán."""
    mis, barato = mi_plantilla(), perfil(50, "DEL", 6.0, 3_000_000)
    feats = contexto_de([*mis, barato])
    feats = dataclasses.replace(feats, siguiente_inicio=CORTE + timedelta(hours=5))

    def salen(horas):
        cierre = CORTE + timedelta(hours=horas)
        oferta = {**oferta_mercado(50), "fecha_cierre": cierre}
        sit = situacion(mis, mercado=(oferta,))
        return capitanes_que_faltan(sit, mis, feats, {50: barato}.get, CFG)

    assert len(salen(4)) == 1 and salen(6) == []


def test_un_barato_que_puntua_mucho_mejora_al_capitan():
    # Mi capitán: 6 pts x2 (+6). El barato: 6 pts x3 (+12), y además entra en el once.
    (c,) = _faltan([perfil(50, "DEL", 6.0, 3_000_000)])
    assert (c["jugador_id"], c["dueno_id"]) == (50, None)
    assert c["mejora"] >= 6


@pytest.mark.parametrize(
    "candidato",
    [
        perfil(50, "DEL", 9.0, 12_000_000),  # estrella: x1,5
        perfil(50, "DEL", 2.0, 3_000_000),  # barato que no llega a mi capitán
        perfil(50, "DEL", 6.0, 3_000_000, p=0.1),  # no va a jugar
        perfil(50, "DEL", 6.0, 0),  # sin valor conocido
        dataclasses.replace(perfil(50, "DEL", 6.0, 3_000_000), eps=()),  # sin partidos
    ],
)
def test_los_que_no_mejoran_al_capitan_no_salen(candidato):
    assert _faltan([candidato]) == []


def test_sin_once_o_sin_la_seccion_no_hay_nada_que_decir():
    bueno = [perfil(50, "DEL", 6.0, 3_000_000)]
    assert _faltan(bueno, mis=mi_plantilla()[:5]) == []
    assert _faltan(bueno, config=CONFIG | {"capitanes": None}) == []


def test_solo_los_mejores_y_ordenados():
    varios = [perfil(50 + i, "DEL", 5.0 + i, 3_000_000) for i in range(4)]
    assert [c["jugador_id"] for c in _faltan(varios)] == [53, 52]


def test_con_la_jornada_empezada_cuenta_desde_la_siguiente():
    """Hoy ya no puntuaría para mí, y en la siguiente pasa de 5M: no será x3."""
    sube = dataclasses.replace(
        perfil(50, "DEL", 6.0, 4_800_000), valores_despues=(5_200_000,) * 3
    )
    mis = mi_plantilla()
    feats = contexto_de([*mis, sube])
    assert capitanes_que_faltan(situacion(mis), mis, feats, {50: sube}.get, CFG)
    empezada = dataclasses.replace(feats, jornada_en_curso=True)
    assert not capitanes_que_faltan(situacion(mis), mis, empezada, {50: sube}.get, CFG)


def test_dice_de_quien_es_y_como_se_consigue():
    suyo = {
        "jugador_id": 50,
        "posicion": "DEL",
        "clausula": 4_500_000,
        "escudo": False,
        "protegido_hasta": CORTE + timedelta(hours=5),
    }
    de_rival, en_mercado = _faltan(
        [perfil(50, "DEL", 7.0, 3_000_000), perfil(51, "DEL", 6.0, 3_000_000)],
        liga=liga(rivales={5: [suyo]}, activos=(5,)),
        mercado=(oferta_mercado(51),),
    )
    assert (de_rival["dueno_id"], de_rival["clausula"], de_rival["protegido"]) == (
        5,
        4_500_000,
        True,
    )
    assert (en_mercado["dueno_id"], en_mercado["precio_salida"]) == (None, 3_000_000)


# --- El dinero: pujas y clausulazos juntos ---------------------------------------


def _con_puja_y_clausulazo(saldo, puntos_mercado=7):
    """El 16 (9 pts, de un rival, cláusula 4,5M) y el 17 en el mercado por 3M: con 7
    pts gana más que el clausulazo por su precio, y con 5, menos."""
    datos = liga_con_fichable()
    datos.jugadores.append(
        {"jugador_id": 17, "nombre": "Mediano", "posicion": "DEL", "equipo_id": 10}
    )
    datos.puntos += [
        {**p, "jugador_id": 17, "puntos": puntos_mercado}
        for p in datos.puntos
        if p["jugador_id"] == 16
    ]
    datos.valores += [
        {**v, "jugador_id": 17} for v in datos.valores if v["jugador_id"] == 16
    ]
    sit = dataclasses.replace(
        con_clausulas(),
        mercado=(oferta_mercado(17, 3_000_000, 6_000_000),),
        saldo=saldo,
        saldo_futuro=saldo,
    )
    config = deepcopy(CONFIG_CLAUSULAS)
    config["mercado"]["reserva_minima"] = 0
    r = motor(datos, sit, config)
    return {
        x.accion
        for x in r.recomendaciones
        if (x.accion, x.jugador_id) in {("pujar", 17), ("clausular", 16)}
    }


def test_con_dinero_para_los_dos_salen_los_dos():
    acciones = _con_puja_y_clausulazo(40_000_000)
    assert acciones == {"pujar", "clausular"}


def test_una_puja_mediana_no_deja_sin_dinero_a_un_clausulazo_mejor():
    acciones = _con_puja_y_clausulazo(6_000_000, puntos_mercado=5)
    assert acciones == {"clausular"}


def test_si_la_puja_gana_mas_va_primero():
    assert _con_puja_y_clausulazo(6_000_000) == {"pujar"}


def test_sin_dinero_para_el_clausulazo_la_puja_sigue():
    acciones = _con_puja_y_clausulazo(4_000_000, puntos_mercado=5)
    assert acciones == {"pujar"}
