from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from core import evaluacion
from logic.evaluacion_once import (
    EvaluacionOnce,
    evaluar_once,
    mejor_once,
    puntos_once,
    resumen_onces,
)
from tests.builders import CONFIG_MODELOS as CONFIG

# Una plantilla justa para un 4-4-2: 1 POR, 4 DEF, 4 MED, 2 DEL, más un DEL de sobra.
PLANTILLA = {
    1: "POR",
    **{i: "DEF" for i in range(2, 6)},
    **{i: "MED" for i in range(6, 10)},
    10: "DEL",
    11: "DEL",
    12: "DEL",
}
PUNTOS = {j: 2.0 for j in PLANTILLA} | {11: 10.0, 12: 6.0}


def test_puntos_de_un_once_con_el_extra_del_capitan():
    assert puntos_once([1, 11], 11, 3.0, PUNTOS) == 2 + 10 + 2 * 10


def test_el_mejor_once_tiene_en_cuenta_el_multiplicador_del_capitan():
    # El 11 hace 10 pero vale 20M (x1,5); el 12 hace 6 y vale 1M (x3): 6×3 > 10×1,5.
    valores = {j: 1_000_000 for j in PLANTILLA} | {11: 20_000_000}
    once = mejor_once(PLANTILLA, PUNTOS, valores, CONFIG)
    assert once.capitan_id == 12
    assert {11, 12} <= set(once.titulares)


def test_evaluar_once_con_y_sin_el_once_guardado():
    valores = {j: 1_000_000 for j in PLANTILLA}
    titulares = [j for j in PLANTILLA if j != 12]  # deja fuera al 12 (6 pts)
    con = evaluar_once(
        11,
        4052,
        {"capitan_id": 10, "detalle": {"titulares": titulares, "multiplicador": 3.0}},
        PLANTILLA,
        PUNTOS,
        valores,
        40,
        CONFIG,
    )
    assert con.bot == sum(PUNTOS[j] for j in titulares) + 2 * 2.0
    assert con.mejor > con.bot
    assert con.capitan_mejor == 11 and con.puntos_capitan_bot == 2.0
    sin = evaluar_once(
        11,
        4052,
        {"capitan_id": 11, "detalle": None},
        PLANTILLA,
        PUNTOS,
        valores,
        None,
        CONFIG,
    )
    assert sin.bot is None and sin.capitan_bot == sin.capitan_mejor


def test_resumen_de_las_jornadas():
    evs = [
        EvaluacionOnce(10, 1, 50.0, 7, 4.0, 60.0, 7, 45, True),
        EvaluacionOnce(11, 2, None, 8, 1.0, 70.0, 9, None, False),
    ]
    r = resumen_onces(evs)
    # Las medias, de las mismas jornadas: las que tienen once del bot.
    assert r["jornadas"] == 1
    assert r["bot_medio"] == 50.0 and r["perdidos_bot"] == 10.0
    assert r["real_medio"] == 45 and r["mejor_medio"] == 60.0
    assert (r["capitan_acertado"], r["capitanes"]) == (1, 2)
    # Sin ningún once guardado, las de todas.
    assert resumen_onces(evs[1:])["mejor_medio"] == 70.0


INICIO = datetime(2026, 10, 30, 20, tzinfo=UTC)


def _bd(puntos, recomendadas=None, epoca=None):
    corte = INICIO - timedelta(hours=2)
    jornada = {
        "jornada_id": 4052,
        "numero": 11,
        "inicio": INICIO,
        "fin": INICIO + timedelta(days=3),
    }
    return SimpleNamespace(
        inicio_epoca=lambda ahora: epoca,
        jornadas_todas=lambda: [jornada],
        alineaciones_recomendadas=lambda desde: (
            recomendadas
            if recomendadas is not None
            else [
                {"fecha_corte": corte, "capitan_id": 11, "detalle": None},
                # Después del primer partido: no cuenta.
                {
                    "fecha_corte": INICIO + timedelta(hours=1),
                    "capitan_id": 1,
                    "detalle": None,
                },
            ]
        ),
        mi_plantilla_por_dia=lambda desde: {INICIO.date(): dict.fromkeys(PLANTILLA)},
        mis_puntos_jornada=lambda: {4052: 55},
        posiciones=lambda ids: {j: PLANTILLA[j] for j in ids if j in PLANTILLA},
        puntos_en_jornadas=lambda ids: {(j, 4052): p for j, p in puntos.items()},
        valores_entre=lambda ids, d, h: {(j, d): 1_000_000 for j in ids},
    )


def test_evaluar_onces_usa_el_ultimo_once_antes_del_primer_partido():
    ahora = INICIO + timedelta(days=5)
    (ev,) = evaluacion.evaluar_onces(_bd(PUNTOS), CONFIG, ahora)
    assert (ev.jornada, ev.capitan_bot, ev.real) == (11, 11, 55)


def test_evaluar_onces_espera_a_tener_las_fichas_y_salta_lo_de_otra_epoca():
    ahora = INICIO + timedelta(days=5)
    pocos = {j: PUNTOS[j] for j in list(PLANTILLA)[:5]}
    assert evaluacion.evaluar_onces(_bd(pocos), CONFIG, ahora) == []
    assert evaluacion.evaluar_onces(_bd(PUNTOS, epoca=ahora), CONFIG, ahora) == []
    assert evaluacion.evaluar_onces(_bd(PUNTOS, recomendadas=[]), CONFIG, ahora) == []


def test_texto_de_la_orden_evaluar():
    import main

    assert "aún no hay jornadas" in main.texto_onces([])
    texto = main.texto_onces([EvaluacionOnce(11, 1, 50.0, 7, 4.0, 60.0, 7, 45, True)])
    assert "J11: 50,0 · 45 · 60,0 · capitán del bot 4,0 pts (el mejor)" in texto
    assert "deja 10,0 pts por jornada" in texto


def test_el_once_del_bot_cuenta_con_el_multiplicador_real_y_los_empates():
    # El bot predijo x3 para el 11, pero al empezar la jornada valía 20M: x1,5.
    valores = {j: 1_000_000 for j in PLANTILLA} | {11: 20_000_000}
    titulares = [j for j in PLANTILLA if j != 12]
    ev = evaluar_once(
        11,
        4052,
        {"capitan_id": 11, "detalle": {"titulares": titulares, "multiplicador": 3.0}},
        PLANTILLA,
        PUNTOS,
        valores,
        None,
        CONFIG,
    )
    assert ev.bot == sum(PUNTOS[j] for j in titulares) + 0.5 * 10
    assert ev.bot <= ev.mejor
    # Empate: dos capitanes con el mismo extra; el del bot también es el mejor.
    empate = PUNTOS | {12: 10.0}
    ev = evaluar_once(
        11,
        4052,
        {"capitan_id": 12, "detalle": None},
        PLANTILLA,
        empate,
        {j: 1_000_000 for j in PLANTILLA},
        None,
        CONFIG,
    )
    assert ev.capitan_acertado is True


def test_evaluar_onces_solo_toma_el_once_de_esa_jornada_y_una_plantilla_reciente():
    ahora = INICIO + timedelta(days=5)
    corte = INICIO - timedelta(hours=2)
    otra = [{"fecha_corte": corte, "jornada": 8, "capitan_id": 11, "detalle": None}]
    assert evaluacion.evaluar_onces(_bd(PUNTOS, otra), CONFIG, ahora) == []
    esta = [{"fecha_corte": corte, "jornada": 11, "capitan_id": 11, "detalle": None}]
    assert len(evaluacion.evaluar_onces(_bd(PUNTOS, esta), CONFIG, ahora)) == 1
    vieja = _bd(PUNTOS, esta)
    hace_mucho = INICIO.date() - timedelta(days=20)
    vieja.mi_plantilla_por_dia = lambda desde: {hace_mucho: dict.fromkeys(PLANTILLA)}
    assert evaluacion.evaluar_onces(vieja, CONFIG, ahora) == []


def test_el_valor_al_empezar_es_el_ultimo_conocido():
    d = INICIO.date()
    valores = {
        (1, d - timedelta(days=2)): 5,
        (1, d - timedelta(days=1)): 6,
        (1, d + timedelta(days=1)): 9,
    }
    assert evaluacion._valor_al_empezar(valores, {1, 2}, d) == {1: 6}
