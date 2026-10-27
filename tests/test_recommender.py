import json
from copy import deepcopy
from datetime import date, timedelta

import pytest

from logic.features import DatosLiga, DatosMotor, JornadaProxima, Situacion
from logic.optimizer import multiplicador_capitan
from logic.recommender import ejecutar_motor
from tests.builders import CONFIG, CORTE, fin, inicio
from tests.builders import CONFIG_MODELOS as MODELOS

CONFIG_MOTOR = {**CONFIG, **MODELOS}
POSICIONES = ["POR"] * 2 + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 3  # ids 1-15
NOMBRES = {i + 1: f"Jugador {i + 1}" for i in range(15)}
# Puntos por jornada de cada jugador (el resto, 4): 13 es el mejor delantero.
PUNTOS = {13: 7, 14: 5}
VALOR = {14: 3_000_000}  # el resto vale 6M (x2); 13 vale 4,99M y sube (x3 → x2)


def _valores(jid, sube):
    if jid == 13 and sube:
        serie = [4_990_000 / 1.02 ** (7 - i) for i in range(8)]
    else:
        serie = [4_990_000 if jid == 13 else VALOR.get(jid, 6_000_000)] * 8
    return [
        {"jugador_id": jid, "fecha": date(2026, 10, 11 + i), "valor": round(v)}
        for i, v in enumerate(serie)
    ]


def mini_liga(sube=True, estados=()) -> DatosMotor:
    """15 jugadores del equipo 10, 7 jornadas jugadas y 4 por jugar (8-11)."""
    jugadores = [
        {
            "jugador_id": i + 1,
            "nombre": NOMBRES[i + 1],
            "posicion": pos,
            "equipo_id": 10,
        }
        for i, pos in enumerate(POSICIONES)
    ]
    jornadas = [
        {"jornada_id": 100 + k, "numero": k, "inicio": inicio(k), "fin": fin(k)}
        for k in range(1, 13)
    ]
    calendario = [
        {
            "jornada_id": 100 + k,
            "equipo_id": 10,
            "rival_id": 40 + k,
            "inicio": inicio(k),
            "local": True,
        }
        for k in range(8, 12)
    ]
    puntos = [
        {
            "jugador_id": j["jugador_id"],
            "jornada_id": 100 + k,
            "numero": k,
            "puntos": PUNTOS.get(j["jugador_id"], 4),
            "jugo": True,
            "titular": True,
            "lesionado": False,
            "rival_id": 20 + k,
        }
        for j in jugadores
        for k in range(1, 8)
    ]
    valores = [v for j in jugadores for v in _valores(j["jugador_id"], sube)]
    return DatosMotor(
        jugadores=jugadores,
        jornadas=jornadas,
        calendario=calendario,
        puntos=puntos,
        valores=valores,
        estados=list(estados),
    )


def situacion(**cambios) -> Situacion:
    base = {
        "fecha_corte": CORTE,
        "mi_id": 99,
        "mis_jugadores": tuple(range(1, 16)),
        "saldo": 5_000_000,
        "saldo_futuro": 5_000_000,
        "mis_puntos": 100,
        "puntos_lider": 112,
        "proxima_jornada": JornadaProxima(108, 8, inicio(8)),
        "datos_leidos_en": CORTE - timedelta(hours=2),
    }
    return Situacion(**{**base, **cambios})


def motor(datos=None, sit=None, config=CONFIG_MOTOR, ayer=None):
    return ejecutar_motor(datos or mini_liga(), ayer, sit or situacion(), config, CORTE)


def test_de_punta_a_punta_el_barato_que_no_cruza_5m_es_el_capitan():
    r = motor(ayer=mini_liga())
    assert r.once is not None
    assert len(r.once.titulares) == 11
    assert r.once.capitan_id == 14
    assert r.once.multiplicador == 3.0
    assert len(r.alternativas) == 2
    assert r.precio.euros_por_punto == 375_000  # 250.000 × 1,5 (a 12 pts del líder)
    (rec,) = (x for x in r.recomendaciones if x.tipo == "alineacion")
    assert rec.jugador_id == 14
    assert rec.score == pytest.approx(r.once.ep_total)
    assert 0 < rec.confianza <= 1
    assert rec.detalle["formacion"] == r.once.formacion
    assert rec.detalle["capitan_id"] == 14
    assert len(rec.detalle["banquillo"]) == 4
    assert rec.factores[0].descripcion.startswith("Capitán Jugador 14: x3 (vale 3,0M)")
    assert len(rec.factores) <= 4


def test_avisa_de_que_el_otro_delantero_pierde_el_x3_al_cruzar_5m():
    r = motor()
    aviso = next(a for a in r.alertas if "Jugador 13" in a)
    assert "pasa de x3 a x2" in aviso


def test_sin_la_subida_el_capitan_seria_el_delantero_de_4_99m():
    r = motor(mini_liga(sube=False))
    assert r.once.capitan_id == 13
    assert r.once.multiplicador == multiplicador_capitan(4_990_000, CONFIG_MOTOR)
    assert not any("pasa de" in a for a in r.alertas)


def test_avisa_de_que_no_hay_datos_externos():
    assert any("Sin datos de lesiones" in a for a in motor().alertas)


def test_un_lesionado_nunca_se_alinea():
    estados = [
        {
            "jugador_id": jid,
            "fuente": "f",
            "fecha": date(2026, 10, 18),
            "estado": "lesion",
            "probabilidad": None,
            "vuelta": None,
        }
        for jid in (1, 13)
    ]
    r = motor(mini_liga(estados=estados))
    assert not {1, 13} & set(r.once.titulares)
    assert r.once.capitan_id != 13
    assert not any("Sin datos de lesiones" in a for a in r.alertas)


def test_datos_no_frescos_no_recomienda_y_avisa():
    sit = situacion(datos_leidos_en=CORTE - timedelta(hours=31))
    r = motor(sit=sit)
    assert r.recomendaciones == ()
    assert r.once is None
    assert "31 h" in r.alertas[0]
    assert "30 h" in r.alertas[0]


def test_sin_ninguna_lectura_no_recomienda():
    r = motor(sit=situacion(datos_leidos_en=None))
    assert r.recomendaciones == ()
    assert "No hay datos" in r.alertas[0]


def test_sin_jornada_proxima_o_sin_plantilla_no_recomienda():
    assert motor(sit=situacion(proxima_jornada=None)).recomendaciones == ()
    assert motor(sit=situacion(mis_jugadores=())).recomendaciones == ()


def test_plantilla_corta_no_forma_once_y_lo_dice():
    r = motor(sit=situacion(mis_jugadores=tuple(range(1, 9))))
    assert r.once is None
    assert r.recomendaciones == ()
    assert r.precio is not None
    assert any("ningún once válido" in a for a in r.alertas)


def test_plantilla_justa_de_14_jugadores_forma_un_once():
    sit = situacion(mis_jugadores=tuple(range(2, 16)))  # sin el portero 1
    r = motor(sit=sit)
    assert r.once is not None
    assert 1 not in r.once.titulares


def test_los_inputs_se_pueden_guardar_como_json():
    r = motor()
    guardado = json.loads(json.dumps(r.inputs))
    assert guardado["jornada"] == 8
    assert guardado["precio_punto"]["euros_por_punto"] == 375_000
    assert guardado["jugadores"]["14"]["nombre"] == "Jugador 14"
    assert set(guardado["jugadores"]["14"]) >= {"ep", "p_juega", "valor_inicio"}


def test_no_mira_al_futuro():
    base = motor()
    datos = mini_liga()
    datos.valores.append(
        {"jugador_id": 14, "fecha": date(2026, 10, 19), "valor": 20_000_000}
    )
    datos.puntos.append(
        {
            "jugador_id": 14,
            "jornada_id": 108,
            "numero": 8,
            "puntos": 30,
            "jugo": True,
            "titular": True,
            "lesionado": False,
            "rival_id": 28,
        }
    )
    assert motor(datos).once == base.once


def test_el_precio_usa_el_numero_de_la_jornada_y_la_distancia():
    sit = situacion(
        proxima_jornada=JornadaProxima(115, 15, inicio(8)), puntos_lider=100
    )
    r = motor(sit=sit)
    assert r.precio.jornadas_restantes_mitad == 0
    assert r.precio.valor_dinero == pytest.approx(0.1)


def test_las_horas_y_las_formaciones_salen_de_config():
    otra = deepcopy(CONFIG_MOTOR)
    otra["reglas"]["horas_max_datos"] = 1
    assert motor(config=otra).recomendaciones == ()
    otra = deepcopy(CONFIG_MOTOR)
    otra["liga"]["formaciones"] = ["4-4-2"]
    r = motor(config=otra)
    assert {r.once.formacion, *(a.formacion for a in r.alternativas)} == {"4-4-2"}


def test_jugador_desconocido_se_avisa_y_se_ignora():
    sit = situacion(mis_jugadores=(*range(1, 16), 777))
    r = motor(sit=sit)
    assert any("777" in a for a in r.alertas)
    assert r.once is not None


def test_es_determinista():
    assert motor() == motor()


# --- Mercado (D1) ---------------------------------------------------------------


def liga_con_fichable() -> DatosMotor:
    """La mini-liga más un delantero (id 16) mejor que los míos, que no es mío."""
    datos = mini_liga()
    datos.jugadores.append(
        {"jugador_id": 16, "nombre": "Fichable", "posicion": "DEL", "equipo_id": 10}
    )
    datos.puntos += [
        {
            "jugador_id": 16,
            "jornada_id": 100 + k,
            "numero": k,
            "puntos": 9,
            "jugo": True,
            "titular": True,
            "lesionado": False,
            "rival_id": 20 + k,
        }
        for k in range(1, 8)
    ]
    datos.valores += _valores(16, False)
    return datos


def oferta_fichable(vendedor=None):
    return {
        "jugador_id": 16,
        "precio_salida": 5_000_000,
        "valor": 6_000_000,
        "vendedor_id": vendedor,
        "fecha_cierre": CORTE + timedelta(hours=10),
    }


def con_mercado(*ofertas, saldo=30_000_000, **cambios):
    return situacion(saldo=saldo, saldo_futuro=saldo, mercado=tuple(ofertas), **cambios)


def test_sin_ofertas_dice_que_hoy_no_se_puja():
    r = motor()
    alineacion, *_, mercado = r.recomendaciones
    assert alineacion.tipo == "alineacion"
    assert (mercado.tipo, mercado.accion) == ("mercado", "no_pujar")
    assert "No hay jugadores" in mercado.detalle["motivo"]


def test_recomienda_pujar_por_el_fichable_y_respeta_los_limites():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    (puja,) = (x for x in r.recomendaciones if x.tipo == "puja")
    assert puja.jugador_id == 16
    assert 5_000_000 <= puja.importe <= puja.detalle["puja_maxima"] <= 28_000_000
    assert puja.detalle["clasificacion"] in ("clara", "interesante")
    assert puja.detalle["nombre"] == "Fichable"
    assert r.inputs["mercado"]["pujas"][0]["jugador_id"] == 16
    json.dumps(r.inputs)


def test_no_puja_por_un_jugador_que_vende_el_propio_manager():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable(vendedor=99)))
    assert not [x for x in r.recomendaciones if x.tipo == "puja"]


def test_sin_datos_externos_sigue_pujando_con_aviso():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    assert any("Sin datos de lesiones" in a for a in r.alertas)
    assert [x for x in r.recomendaciones if x.tipo == "puja"]


def test_sin_datos_frescos_no_hay_pujas():
    sit = con_mercado(oferta_fichable(), datos_leidos_en=CORTE - timedelta(hours=40))
    r = motor(liga_con_fichable(), sit)
    assert r.recomendaciones == ()


def test_con_saldo_negativo_no_puja():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable(), saldo=-1_000_000))
    assert not [x for x in r.recomendaciones if x.tipo == "puja"]
    assert r.recomendaciones[-1].accion == "no_pujar"


# --- Ventas (D2) y saldo (D6) -------------------------------------------------------


def test_los_prescindibles_se_ponen_en_el_mercado_sin_romper_los_minimos():
    r = motor()
    ventas = [x for x in r.recomendaciones if x.tipo == "venta"]
    # 15 jugadores justos de mínimos (2 POR): solo el 2.º portero puede ir al mercado.
    assert [(x.accion, x.jugador_id, x.importe) for x in ventas] == [
        ("poner_en_mercado", 1, 6_000_000)
    ]
    guardado = json.loads(json.dumps(r.inputs))
    assert len(guardado["ventas"]["jugadores"]) == 15
    assert {j["clasificacion"] for j in guardado["ventas"]["jugadores"]} == {
        "en_mercado",
        "mantener",
    }
    assert all(j["motivo"] for j in guardado["ventas"]["jugadores"])


def test_con_saldo_suficiente_el_saldo_no_da_alertas():
    r = motor()
    assert not [x for x in r.recomendaciones if x.tipo == "saldo"]
    assert r.inputs["saldo"]["saldo_proyectado"] == 5_000_000
    assert r.inputs["saldo"]["alertas"] == []


def test_saldo_negativo_da_alerta_urgente_con_plan_de_venta():
    sit = situacion(saldo=-1_000_000, saldo_futuro=-1_000_000)
    r = motor(sit=sit)
    (urgente,) = (x for x in r.recomendaciones if x.tipo == "saldo")
    assert urgente.accion == "cubrir_saldo"
    assert urgente.detalle["plan"]["jugadores"] == [1]
    assert urgente.detalle["mercados_antes_de_jornada"] == 3
    assert r.inputs["saldo"]["saldo_proyectado"] == -1_000_000
    # Primero lo urgente.
    assert [x.tipo for x in r.recomendaciones][:2] == ["alineacion", "saldo"]


def test_las_pujas_recomendadas_entran_en_el_saldo_proyectado():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    (puja,) = (x for x in r.recomendaciones if x.tipo == "puja")
    assert r.inputs["saldo"]["pujas"] == puja.importe
    assert r.inputs["saldo"]["saldo_proyectado"] == 30_000_000 - puja.importe
    assert r.inputs["saldo"]["saldo_proyectado"] >= 0


def test_vender_para_un_objetivo_devuelve_los_planes():
    r = ejecutar_motor(mini_liga(), None, situacion(), CONFIG_MOTOR, CORTE, 8_000_000)
    assert r.planes_venta
    assert r.planes_venta[0].jugadores == (1,)  # 5M + 6M ≥ 8M, sin tocar los mínimos
    assert motor().planes_venta == ()


def test_las_ventas_usan_la_config():
    otra = deepcopy(CONFIG_MOTOR)
    otra["venta"]["liquidez_permanente"] = False
    r = motor(config=otra)
    assert not [x for x in r.recomendaciones if x.tipo == "venta"]


# --- Ofertas directas (D5) ------------------------------------------------------------


def oferta_por(jid, importe, oid=1, ofertante=5):
    return {
        "oferta_id": oid,
        "jugador_id": jid,
        "ofertante_id": ofertante,
        "importe": importe,
        "tipo": "normal",
        "dias_cesion": 0,
        "trueque": (),
        "publica": False,
        "caduca": None,
        "vista_en": CORTE - timedelta(hours=1),
    }


def con_liga(*, rival_posee=(), puntos_rival=112, **cambios):
    """Un rival (id 5) a 12 pts de mí (directo) salvo que se aleje con `puntos_rival`;
    `rival_posee`: ids de jugadores suyos."""
    liga = DatosLiga(
        managers=(
            {"id": 99, "nombre": "Yo", "es_yo": True},
            {"id": 5, "nombre": "Rival", "es_yo": False},
        ),
        puntos={99: 100, 5: puntos_rival},
        jugadores_rivales={
            5: tuple(
                {
                    "jugador_id": jid,
                    "posicion": "DEL",
                    "protegido_hasta": CORTE - timedelta(days=1),
                }
                for jid in rival_posee
            )
        },
    )
    return situacion(liga=liga, **cambios)


def test_recomienda_aceptar_una_oferta_buena_y_rechazar_una_mala():
    sit = con_liga(
        puntos_rival=300,  # un rival lejano: no es directo
        ofertas_recibidas=(oferta_por(1, 7_000_000, 1), oferta_por(14, 7_000_000, 2)),
    )
    r = motor(sit=sit)
    ofertas = [x for x in r.recomendaciones if x.tipo == "oferta_recibida"]
    por_oferta = {x.detalle["oferta_id"]: x for x in ofertas}
    assert por_oferta[1].accion == "aceptar"  # el 2.º portero, que no juega
    assert por_oferta[1].score == 1_000_000
    assert por_oferta[2].accion == "rechazar"  # el capitán x3
    assert por_oferta[2].detalle["rival_directo"] is False
    guardado = json.loads(json.dumps(r.inputs))
    assert [o["accion"] for o in guardado["ofertas"]["recibidas"]] == [
        "aceptar",
        "rechazar",
    ]


def test_vender_a_un_rival_directo_cuesta_mas_y_puede_cambiar_la_recomendacion():
    sit = con_liga(ofertas_recibidas=(oferta_por(1, 7_000_000),))  # a 12 pts
    (rec,) = (x for x in motor(sit=sit).recomendaciones if x.tipo == "oferta_recibida")
    assert rec.detalle["rival_directo"] is True
    assert rec.detalle["margen_bruto"] == 1_000_000
    assert rec.detalle["coste_rival_directo"] > 1_000_000  # reforzarlo sale caro
    assert rec.accion == "rechazar"


def test_las_ofertas_aceptadas_cuentan_como_ingreso_en_el_saldo():
    sin_ofertas = motor(sit=situacion(saldo=-1_000_000, saldo_futuro=-1_000_000))
    assert [x.accion for x in sin_ofertas.recomendaciones if x.tipo == "saldo"] == [
        "cubrir_saldo"
    ]

    sit = con_liga(
        puntos_rival=300,
        saldo=-1_000_000,
        saldo_futuro=-1_000_000,
        ofertas_recibidas=(oferta_por(1, 7_000_000),),
    )
    r = motor(sit=sit)
    assert not [x for x in r.recomendaciones if x.tipo == "saldo"]
    assert r.inputs["saldo"]["ofertas_aceptadas"] == 7_000_000
    assert r.inputs["saldo"]["saldo_proyectado"] == 6_000_000
    assert r.inputs["ofertas"]["saldo_base"] == -1_000_000


def test_acepta_por_necesidad_de_saldo_una_oferta_que_hace_perder():
    sit = con_liga(
        puntos_rival=300,
        saldo=-1_000_000,
        saldo_futuro=-1_000_000,
        ofertas_recibidas=(oferta_por(1, 5_000_000),),  # el 2.º portero vale 6M
    )
    r = motor(sit=sit)
    (rec,) = (x for x in r.recomendaciones if x.tipo == "oferta_recibida")
    assert (rec.accion, rec.score) == ("aceptar", -1_000_000)
    assert "La necesitas para no empezar la jornada en negativo" in [
        f.descripcion for f in rec.factores
    ]
    assert r.inputs["saldo"]["saldo_proyectado"] == 4_000_000


def test_sugiere_ofrecer_por_el_jugador_de_un_rival():
    sit = con_liga(rival_posee=(16,), saldo=30_000_000, saldo_futuro=30_000_000)
    r = motor(liga_con_fichable(), sit)
    (rec,) = (x for x in r.recomendaciones if x.tipo == "oferta_rival")
    assert (rec.accion, rec.jugador_id, rec.importe) == ("ofrecer", 16, 6_600_000)
    assert rec.detalle["dueno_id"] == 5
    assert rec.factores[0].descripcion.endswith("(un +10 % sobre su valor)")
    assert r.inputs["ofertas"]["sugerencias"][0]["jugador_id"] == 16
    json.dumps(r.inputs)


def test_sin_ofertas_las_secciones_estan_vacias_en_los_inputs():
    r = motor()
    assert r.inputs["ofertas"]["recibidas"] == []
    assert not [x for x in r.recomendaciones if x.tipo.startswith("oferta")]
    assert r.inputs["saldo"]["ofertas_aceptadas"] == 0


def test_los_parametros_de_ofertas_salen_de_config():
    otra = deepcopy(CONFIG_MOTOR)
    otra["ofertas"]["umbral_aceptar"] = 2_000_000
    sit = con_liga(puntos_rival=300, ofertas_recibidas=(oferta_por(1, 7_000_000),))
    (rec,) = (
        x for x in motor(sit=sit, config=otra).recomendaciones
        if x.tipo == "oferta_recibida"
    )  # fmt: skip
    assert rec.accion == "rechazar"


# --- Riesgo (M4) y cláusulas (D4) ----------------------------------------------------


def clausula_de(jid, floor=6_000_000) -> dict:
    return {
        "jugador_id": jid,
        "valor": floor,
        "clausula": round(floor * 1.5),
        "clausula_floor": floor,
        "clausula_multiplicador": 1.5,
        "clausula_paso": 0,
        "escudo": False,
        "protegido_hasta": CORTE - timedelta(days=1),
    }


def clausulazo(eid, antes, comprador=5, vendedor=6):
    return {
        "evento_id": eid,
        "jugador_id": 500,
        "fecha": CORTE - antes,
        "tipo": "clausulazo",
        "comprador_id": comprador,
        "vendedor_id": vendedor,
        "precio": 9_000_000,
    }


# En los escenarios de cláusulas D5 no sugiere ofertas a rivales: si no, propondría
# ofrecer por el 16 (más barato si el rival acepta) y ya no se probaría el clausulazo.
CONFIG_CLAUSULAS = deepcopy(CONFIG_MOTOR)
CONFIG_CLAUSULAS["ofertas"]["max_sugerencias"] = 0


def con_clausulas(*, eventos=None, hoy_me_clausulan=False, **cambios):
    """Rival 5 con el 16 (floor 3M: cláusula 4,5M, a precio de ganga). Mi 14 tiene
    floor 3M (cláusula 4,5M) pero para mí vale 10M; el resto, floor 6M."""
    eventos = [clausulazo(i, timedelta(days=2 + i)) for i in range(9)]
    if hoy_me_clausulan:
        eventos.append(clausulazo(99, timedelta(hours=2), vendedor=99))
    else:
        eventos.append(clausulazo(99, timedelta(hours=20), vendedor=99))  # ayer
    liga = DatosLiga(
        managers=(
            {"id": 99, "nombre": "Yo", "es_yo": True},
            {"id": 5, "nombre": "Rival", "es_yo": False},
        ),
        puntos={99: 100, 5: 300},
        eventos=tuple(eventos),
        jugadores_rivales={
            5: (
                {
                    "jugador_id": 16,
                    "posicion": "DEL",
                    **clausula_de(16, 3_000_000),
                },
            )
        },
    )
    mis = tuple(
        clausula_de(j, 3_000_000 if j == 14 else 6_000_000) for j in range(1, 16)
    )
    return situacion(
        liga=liga,
        saldo=30_000_000,
        saldo_futuro=30_000_000,
        mis_clausulas=mis,
        **cambios,
    )


def clausulas(r, accion):
    return [x for x in r.recomendaciones if x.tipo == "clausula" and x.accion == accion]


def test_recomienda_blindar_y_clausular_y_el_gasto_cuenta_en_el_saldo():
    r = motor(liga_con_fichable(), con_clausulas(), CONFIG_CLAUSULAS)
    (blindar,) = clausulas(r, "blindar")
    (clausular,) = clausulas(r, "clausular")
    assert blindar.jugador_id == 14
    assert blindar.importe == blindar.detalle["coste"] > 0
    assert blindar.detalle["clausula_antes"] == 4_500_000
    assert (clausular.jugador_id, clausular.importe) == (16, 4_500_000)
    assert clausular.detalle["dueno_id"] == 5
    gasto = blindar.importe + 4_500_000
    assert r.inputs["clausulas"]["gasto"] == gasto
    assert r.inputs["saldo"]["clausulas"] == gasto
    assert r.inputs["saldo"]["saldo_proyectado"] == 30_000_000 - gasto
    json.dumps(r.inputs)


def test_si_hoy_me_han_clausulado_no_se_blinda_a_nadie_pero_se_puede_atacar():
    r = motor(
        liga_con_fichable(), con_clausulas(hoy_me_clausulan=True), CONFIG_CLAUSULAS
    )
    assert clausulas(r, "blindar") == []
    assert r.inputs["clausulas"]["defensa"]["motivo"] == (
        "Hoy ya te han clausulado: nadie más puede hasta mañana"
    )
    assert len(clausulas(r, "clausular")) == 1
    assert r.inputs["saldo"]["clausulas"] == 4_500_000


def test_sin_datos_de_clausulas_no_hay_recomendaciones_de_clausula():
    r = motor()
    assert not [x for x in r.recomendaciones if x.tipo == "clausula"]
    assert r.inputs["clausulas"]["gasto"] == 0
    assert r.inputs["saldo"]["clausulas"] == 0


def test_el_riesgo_se_calcula_para_mis_jugadores_el_mercado_y_los_rivales():
    sit = con_clausulas(mercado=(oferta_fichable(),))
    r = motor(liga_con_fichable(), sit)
    riesgo = json.loads(json.dumps(r.inputs["riesgo"]))
    assert set(map(int, riesgo)) >= {1, 14, 16}  # míos, y el 16 es del mercado y rival
    assert riesgo["14"]["componentes"]["clausula"] > 0  # el riesgo de robo entra en M4
    assert riesgo["16"]["componentes"]["clausula"] == 0.0
    assert 0 <= riesgo["14"]["total"] <= 1


def test_el_riesgo_del_mercado_llega_a_la_puja():
    r = motor(liga_con_fichable(), con_mercado(oferta_fichable()))
    (puja,) = (x for x in r.recomendaciones if x.tipo == "puja")
    assert 0 <= puja.detalle["riesgo"] <= 1
    assert puja.detalle["recorte_riesgo"] == pytest.approx(0.3 * puja.detalle["riesgo"])


def test_no_se_blinda_a_un_jugador_cuya_oferta_se_recomienda_aceptar():
    sit = con_clausulas(ofertas_recibidas=(oferta_por(14, 100_000_000, ofertante=5),))
    otra = deepcopy(CONFIG_MOTOR)
    otra["liga"]["minimos_posicion"]["DEL"] = 2  # vender al 14 no rompe los mínimos
    sin_oferta = motor(liga_con_fichable(), con_clausulas(), config=otra)
    assert 14 in [x.jugador_id for x in clausulas(sin_oferta, "blindar")]
    r = motor(liga_con_fichable(), sit, config=otra)
    (oferta,) = (x for x in r.recomendaciones if x.tipo == "oferta_recibida")
    assert (oferta.jugador_id, oferta.accion) == (14, "aceptar")
    assert 14 not in [x.jugador_id for x in clausulas(r, "blindar")]
    defensa = r.inputs["clausulas"]["defensa"]["jugadores"]
    assert 14 not in [j["jugador_id"] for j in defensa]


def test_el_plan_de_emergencia_no_incluye_al_jugador_de_una_oferta_aceptada():
    # La oferta por el 2.º portero (7M) se acepta, pero con -20M no basta: el plan de
    # emergencia debe buscar el resto en otros jugadores, no volver a vender al 1.
    sit = con_liga(
        puntos_rival=300,
        saldo=-20_000_000,
        saldo_futuro=-20_000_000,
        ofertas_recibidas=(oferta_por(1, 7_000_000),),
    )
    r = motor(sit=sit)
    (oferta,) = (x for x in r.recomendaciones if x.tipo == "oferta_recibida")
    assert oferta.accion == "aceptar"
    (urgente,) = (x for x in r.recomendaciones if x.tipo == "saldo")
    assert 1 not in urgente.detalle["plan"]["jugadores"]
