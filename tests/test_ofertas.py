import json
from copy import deepcopy
from datetime import timedelta

import pytest

from logic.features import DatosLiga, JornadaProxima, Situacion
from logic.ofertas import NECESITAS_SALDO, OTRA_MEJOR, evaluar_ofertas
from logic.rivals import ModeloRivales, PerfilRival
from logic.tipos import Recomendacion
from logic.valuation import precio_punto, valor_para_mi
from tests.builders import CONFIG_MODELOS as CONFIG
from tests.builders import CORTE, contexto, features_jugador
from tests.test_valuation import mi_plantilla, perfil

PRECIO = precio_punto(CONFIG, 5, None)  # 250.000 € por punto, el dinero vale 1
MIS = mi_plantilla((8.0, 6.0, 5.0, 1.0))  # 1-2 POR, 3-8 DEF, 9-14 MED, 15-18 DEL
# Los 6M de valor de cada jugador son su parte financiera; el 18 (4.º delantero) no
# aporta puntos a mi once, así que para mí vale justo 6M.
VALOR_18 = 6_000_000
RIVAL = 900005
INICIO_JORNADA = CORTE + timedelta(days=1)


def oferta(jid=18, importe=6_500_000, oid=1, ofertante=RIVAL, **cambios) -> dict:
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
        "vista_en": CORTE,
    } | cambios


def modelo(distancia=None) -> ModeloRivales:
    perfiles = {
        RIVAL: PerfilRival(RIVAL, 0, 1.08, 0.1, 0.0, {}, None, distancia, 0.0),
    }
    return ModeloRivales(perfiles, 1.08, 0.1, 0, 0.0, {RIVAL: "Rival"})


def liga(rivales=None, activos=(RIVAL,)) -> DatosLiga:
    managers = [{"id": 99, "nombre": "Yo", "es_yo": True}]
    managers += [{"id": m, "nombre": f"M{m}", "es_yo": False} for m in activos]
    return DatosLiga(managers=tuple(managers), jugadores_rivales=rivales or {})


def correr(
    ofertas=(),
    *,
    mis=MIS,
    saldo=10_000_000,
    pujas=(),
    distancia=None,
    rivales=None,
    activos=(RIVAL,),
    extras=(),
    sin_proxima=False,
    config=CONFIG,
    precio=PRECIO,
):
    """Corre D5. `extras`: jugadores (features) que no son míos ni de un rival, por
    ejemplo los del trueque. `rivales`: manager → [(perfil, protegido_hasta)]."""
    jugadores_rivales = {
        m: tuple(
            {
                "jugador_id": p.jugador_id,
                "posicion": p.posicion,
                "protegido_hasta": protegido,
            }
            for p, protegido in jugadores
        )
        for m, jugadores in (rivales or {}).items()
    }
    sit = Situacion(
        CORTE,
        mi_id=99,
        mis_jugadores=tuple(p.jugador_id for p in mis),
        saldo=saldo,
        saldo_futuro=saldo,
        proxima_jornada=None if sin_proxima else JornadaProxima(108, 8, INICIO_JORNADA),
        liga=liga(jugadores_rivales, activos),
        ofertas_recibidas=tuple(ofertas),
    )
    perfiles_rivales = {
        p.jugador_id: p for js in (rivales or {}).values() for p, _ in js
    }
    feats = contexto(
        [
            features_jugador(
                jugador_id=p.jugador_id, nombre=f"J{p.jugador_id}", posicion=p.posicion
            )
            for p in [*mis, *perfiles_rivales.values()]
        ]
        + list(extras)
    )
    return evaluar_ofertas(
        sit,
        {p.jugador_id: p for p in mis},
        {p.jugador_id: 1.0 for p in mis},
        perfiles_rivales,
        {jid: 1.0 for jid in perfiles_rivales},
        feats,
        precio,
        modelo(distancia),
        pujas,
        config,
    )


def recibidas(resultado) -> dict[int, Recomendacion]:
    return {
        r.detalle["oferta_id"]: r
        for r in resultado.recomendaciones
        if r.tipo == "oferta_recibida"
    }


def textos(rec) -> list[str]:
    return [f.descripcion for f in rec.factores]


def puja(importe) -> Recomendacion:
    return Recomendacion("puja", "pujar", 100, importe, 1.0, 1.0, (), {})


def con_config(**secciones):
    config = deepcopy(CONFIG)
    for seccion, valores in secciones.items():
        config[seccion].update(valores)
    return config


# --- Ofertas recibidas: aceptar o rechazar ------------------------------------------


def test_acepta_si_el_margen_llega_con_su_explicacion():
    r = correr([oferta(18, 6_500_000)])
    rec = recibidas(r)[1]
    assert (rec.tipo, rec.accion, rec.jugador_id, rec.importe) == (
        "oferta_recibida",
        "aceptar",
        18,
        6_500_000,
    )
    assert rec.score == 500_000
    assert textos(rec) == ["Te ofrecen 6,5M y para ti vale 6,0M: 0,5M más"]
    assert rec.detalle["valor_justo"] == VALOR_18
    assert rec.detalle["nombre"] == "J18"
    assert 0 < rec.confianza <= 1


def test_el_margen_justo_en_el_umbral_se_acepta_y_por_debajo_se_rechaza():
    assert recibidas(correr([oferta(18, VALOR_18)]))[1].accion == "aceptar"
    assert recibidas(correr([oferta(18, VALOR_18 - 1)]))[1].accion == "rechazar"


def test_rechaza_si_vale_mas_para_mi_y_dice_por_cuanto():
    r = correr([oferta(15, 6_000_000)])
    rec = recibidas(r)[1]
    assert rec.accion == "rechazar"
    valor_justo = rec.detalle["valor_justo"]
    assert valor_justo > 6_000_000

    def m(x):
        return f"{x / 1_000_000:.1f}".replace(".", ",") + "M"

    assert textos(rec)[0] == (
        f"Te ofrecen 6,0M y para ti vale {m(valor_justo)}: "
        f"{m(valor_justo - 6_000_000)} menos"
    )
    assert rec.score == 6_000_000 - valor_justo


def test_el_umbral_de_aceptar_sale_de_config():
    config = con_config(ofertas={"umbral_aceptar": 600_000})
    assert recibidas(correr([oferta(18, 6_500_000)], config=config))[1].accion == (
        "rechazar"
    )
    assert recibidas(correr([oferta(18, 6_600_000)], config=config))[1].accion == (
        "aceptar"
    )


def test_el_valor_justo_es_el_de_mi_plantilla_sin_el_jugador():
    rec = recibidas(correr([oferta(17, 6_000_000)]))[1]
    esperado = valor_para_mi(MIS[16], MIS, PRECIO, CONFIG).valor_justo
    assert rec.detalle["valor_justo"] == esperado > 6_000_000


def test_ignora_las_ofertas_por_jugadores_que_no_son_mios():
    r = correr([oferta(18), oferta(777, oid=2)])
    assert set(recibidas(r)) == {1}


def test_no_acepta_si_dejaria_la_plantilla_bajo_los_minimos():
    mis = [p for p in MIS if p.jugador_id != 18]  # justo 3 delanteros
    rec = recibidas(correr([oferta(17, 50_000_000)], mis=mis))[1]
    assert rec.accion == "rechazar"
    assert rec.score > 0  # el margen era bueno: lo frena el guardarraíl
    assert textos(rec)[-1] == (
        "Venderlo dejaría tu plantilla sin once válido o bajo los mínimos por "
        "posición (Quedarían 2 DEL y el mínimo es 3)"
    )


def test_varias_ventas_juntas_tampoco_pueden_romper_los_minimos():
    # Cada una sola vale (quedan 3 delanteros), las dos juntas no (quedarían 2).
    r = correr([oferta(17, 50_000_000, oid=1), oferta(18, 6_500_000, oid=2)])
    rec = recibidas(r)
    assert rec[1].accion == "aceptar"
    assert rec[2].accion == "rechazar"
    assert "bajo los mínimos" in textos(rec[2])[-1]


def test_con_dos_ofertas_por_el_mismo_jugador_solo_se_acepta_la_mejor():
    r = correr([oferta(18, 6_200_000, oid=1), oferta(18, 6_800_000, oid=2)])
    rec = recibidas(r)
    assert (rec[2].accion, rec[1].accion) == ("aceptar", "rechazar")
    assert OTRA_MEJOR in textos(rec[1])


def test_las_aceptadas_van_primero_y_despues_por_margen():
    r = correr(
        [
            oferta(18, 5_000_000, oid=1),
            oferta(18, 5_500_000, oid=2),
            oferta(3, 20_000_000, oid=3),
        ]  # fmt: skip
    )
    assert [(x.detalle["oferta_id"], x.accion) for x in r.recomendaciones] == [
        (3, "aceptar"),
        (2, "rechazar"),
        (1, "rechazar"),
    ]


# --- Saldo (D6) ---------------------------------------------------------------------


def test_acepta_aunque_pierda_si_la_necesita_para_no_empezar_en_negativo():
    r = correr([oferta(18, 5_000_000)], saldo=-2_000_000)
    rec = recibidas(r)[1]
    assert rec.accion == "aceptar"
    assert rec.score == -1_000_000
    assert textos(rec)[0] == NECESITAS_SALDO
    assert textos(rec)[1] == "Te ofrecen 5,0M y para ti vale 6,0M: 1,0M menos"
    assert r.inputs["saldo_base"] == -2_000_000
    assert r.inputs["ingreso_aceptado"] == 5_000_000


def test_con_saldo_negativo_elige_la_oferta_que_lo_cubre_con_menos_perdida():
    r = correr(
        [oferta(18, 5_000_000, oid=1), oferta(17, 5_000_000, oid=2)],
        saldo=-2_000_000,
    )
    rec = recibidas(r)
    # Las dos cubren los 2M, pero perder 1,0M es mejor que perder 1,8M.
    assert (rec[1].accion, rec[2].accion) == ("aceptar", "rechazar")


def test_si_una_sola_no_cubre_acepta_las_que_hagan_falta():
    r = correr(
        [
            oferta(18, 3_000_000, oid=1),
            oferta(2, 3_000_000, oid=2),
            oferta(17, 40_000_000, oid=3),
        ],  # fmt: skip
        saldo=-5_000_000,
    )
    rec = recibidas(r)
    assert rec[3].accion == "aceptar"  # su margen ya cubre todo
    assert (rec[1].accion, rec[2].accion) == ("rechazar", "rechazar")
    sin_la_buena = correr(
        [oferta(18, 3_000_000, oid=1), oferta(2, 3_000_000, oid=2)], saldo=-5_000_000
    )
    juntas = recibidas(sin_la_buena)
    assert (juntas[1].accion, juntas[2].accion) == ("aceptar", "aceptar")
    assert sin_la_buena.inputs["ingreso_aceptado"] == 6_000_000


def test_si_no_hay_oferta_que_lo_cubra_no_acepta_perdiendo():
    r = correr([oferta(18, 1_000_000)], saldo=-5_000_000)
    assert recibidas(r)[1].accion == "rechazar"
    assert r.inputs["ingreso_aceptado"] == 0


def test_las_pujas_recomendadas_cuentan_para_la_necesidad_de_saldo():
    sin_pujas = correr([oferta(18, 5_000_000)], saldo=3_000_000)
    assert recibidas(sin_pujas)[1].accion == "rechazar"
    con_pujas = correr(
        [oferta(18, 5_000_000)], saldo=3_000_000, pujas=[puja(5_000_000)]
    )
    assert recibidas(con_pujas)[1].accion == "aceptar"
    assert con_pujas.inputs["saldo_base"] == -2_000_000


def test_no_acepta_por_saldo_lo_que_rompe_el_once():
    mis = [p for p in MIS if p.jugador_id != 18]
    r = correr([oferta(17, 5_000_000)], mis=mis, saldo=-2_000_000)
    assert recibidas(r)[1].accion == "rechazar"


# --- Rival directo, trueque y cesión --------------------------------------------------


def coste_rival_18() -> int:
    ep_h = sum(0.85**k for k in range(4))  # el 18 tiene EP 1 en cada jornada
    return round(0.3 * ep_h * 250_000)


def test_vender_a_un_rival_directo_resta_lo_que_le_aporta():
    coste = coste_rival_18()
    assert 0 < coste < 500_000
    r = correr([oferta(18, 6_100_000)], distancia=10)
    rec = recibidas(r)[1]
    assert rec.accion == "rechazar"  # +100k de margen, −coste por reforzarlo
    assert rec.score == 100_000 - coste
    assert rec.detalle["rival_directo"] is True
    assert rec.detalle["margen_bruto"] == 100_000
    assert "Se lo llevaría un rival directo (a 10 pts)" in textos(rec)
    factor = next(f for f in rec.factores if "rival directo" in f.descripcion)
    assert factor.aporte == -coste


def test_el_rival_directo_se_mide_por_delante_o_por_detras():
    for distancia in (-10, 40, -40):
        rec = recibidas(correr([oferta(18, 6_300_000)], distancia=distancia))[1]
        assert rec.detalle["rival_directo"] is True
    for distancia in (41, -41, None):
        rec = recibidas(correr([oferta(18, 6_300_000)], distancia=distancia))[1]
        assert (rec.detalle["rival_directo"], rec.accion) == (False, "aceptar")
        assert not any("rival directo" in t for t in textos(rec))


def test_si_el_margen_cubre_el_extra_del_rival_directo_se_acepta():
    rec = recibidas(correr([oferta(18, 6_800_000)], distancia=10))[1]
    assert rec.accion == "aceptar"
    assert rec.score == 800_000 - coste_rival_18()


def test_el_factor_del_rival_directo_sale_de_config():
    config = con_config(ofertas={"factor_rival_directo": 0.0})
    rec = recibidas(correr([oferta(18, 6_100_000)], distancia=10, config=config))[1]
    assert (rec.accion, rec.score) == ("aceptar", 100_000)


def test_el_trueque_cuenta_con_su_factor():
    extra = features_jugador(jugador_id=200, nombre="Trueque", valor=2_000_000)
    o = oferta(18, 5_000_000, trueque=(200,))
    rec = recibidas(correr([o], extras=[extra]))[1]
    # 5M + 0,9 × 2M = 6,8M frente a 6M.
    assert (rec.accion, rec.score) == ("aceptar", 800_000)
    assert rec.detalle["valor_recibido"] == 6_800_000
    assert textos(rec)[0] == "Te ofrecen 6,8M y para ti vale 6,0M: 0,8M más"
    assert "Incluye 1 jugador a cambio, valorado al 90 % de su valor" in textos(rec)


def test_el_factor_del_trueque_sale_de_config_y_lo_desconocido_no_vale_nada():
    extra = features_jugador(jugador_id=200, nombre="Trueque", valor=2_000_000)
    config = con_config(ofertas={"factor_trueque": 0.5})
    rec = recibidas(correr([oferta(18, 5_000_000, trueque=(200,))], extras=[extra],
                           config=config))[1]  # fmt: skip
    assert rec.detalle["valor_recibido"] == 6_000_000
    rec = recibidas(
        correr([oferta(18, 5_000_000, trueque=(200, 201))], extras=[extra])
    )[1]
    assert rec.detalle["valor_recibido"] == 6_800_000  # el 201 no está en las features
    assert "Incluye 2 jugadores a cambio, valorados al 90 % de su valor" in textos(rec)


def test_el_dinero_antes_del_reinicio_vale_menos():
    precio = precio_punto(CONFIG, 15, None)  # última jornada antes del reinicio
    assert precio.valor_dinero == pytest.approx(0.1)
    rec = recibidas(correr([oferta(18, 6_500_000)], precio=precio))[1]
    # Lo que ofrecen y lo que vale para mí van los dos al 10 %: 0,65M frente a 0,6M.
    assert rec.detalle["valor_recibido"] == 650_000
    assert rec.detalle["valor_justo"] == 600_000
    assert rec.score == 50_000


def test_cesion_de_un_jugador_que_no_juega_se_acepta_por_cualquier_dinero():
    rec = recibidas(correr([oferta(18, 1_000_000, tipo="loan", dias_cesion=3)]))[1]
    assert rec.accion == "aceptar"
    assert rec.detalle["valor_justo"] == 0
    assert textos(rec)[0].startswith("Cesión de 3 días: te ofrecen 1,0M")


def test_cesion_solo_valora_los_puntos_de_las_jornadas_que_dura():
    normal = recibidas(correr([oferta(15, 7_000_000)]))[1].detalle["valor_justo"]
    puntos_totales = normal - 6_000_000  # sin la parte financiera: solo sus puntos
    # La próxima jornada empieza en 1 día y la siguiente en 8.
    corta = recibidas(correr([oferta(15, 7_000_000, dias_cesion=3)]))[1]
    larga = recibidas(correr([oferta(15, 7_000_000, dias_cesion=30)]))[1]
    assert 0 < corta.detalle["valor_justo"] < puntos_totales
    assert larga.detalle["valor_justo"] == puntos_totales
    assert corta.detalle["dias_cesion"] == 3


def test_cesion_sin_calendario_supone_una_jornada_por_semana():
    base = {"dias_cesion": 8}
    sin = recibidas(correr([oferta(15, 7_000_000, **base)], sin_proxima=True))[1]
    con = recibidas(correr([oferta(15, 7_000_000, **base)]))[1]
    # 8 días: 2 jornadas por semana supuesta; con calendario, las de +1 y +8 días.
    assert sin.detalle["valor_justo"] == con.detalle["valor_justo"] > 0


def test_cesion_a_un_rival_directo_tambien_resta_el_extra():
    o = oferta(18, 1_000_000, dias_cesion=30)
    rec = recibidas(correr([o], distancia=5))[1]
    assert rec.detalle["rival_directo"] is True
    assert rec.detalle["coste_rival_directo"] == coste_rival_18()


# --- Ofertas a rivales ----------------------------------------------------------------

PASADO = CORTE - timedelta(hours=1)


def delantero(jid, ep=9.0, valor=8_000_000):
    return perfil(jid, "DEL", ep, valor=valor)


def sugerencias(resultado) -> list[Recomendacion]:
    return [r for r in resultado.recomendaciones if r.tipo == "oferta_rival"]


def con_rival(*jugadores, protegido=PASADO):
    return {RIVAL: [(j, protegido) for j in jugadores]}


def test_sugiere_ofrecer_un_10_por_ciento_sobre_el_valor():
    estrella = delantero(200)
    r = correr(rivales=con_rival(estrella), saldo=20_000_000)
    (rec,) = sugerencias(r)
    justo = valor_para_mi(estrella, MIS, PRECIO, CONFIG).valor_justo
    assert (rec.tipo, rec.accion, rec.jugador_id, rec.importe) == (
        "oferta_rival",
        "ofrecer",
        200,
        8_800_000,
    )
    assert rec.score == justo - 8_800_000 >= 1_000_000
    millones = f"{justo / 1_000_000:.1f}".replace(".", ",")
    assert textos(rec)[0] == (
        f"Para ti vale {millones}M; ofrécele 8,8M (un +10 % sobre su valor)"
    )
    assert rec.detalle["dueno_id"] == RIVAL
    assert rec.detalle["nombre"] == "J200"


def test_no_sugiere_si_el_beneficio_no_llega_al_umbral():
    mediocre = delantero(200, ep=4.0, valor=6_000_000)
    assert sugerencias(correr(rivales=con_rival(mediocre), saldo=20_000_000)) == []
    estrella = delantero(201)
    config = con_config(ofertas={"umbral_sugerir": 50_000_000})
    assert (
        sugerencias(
            correr(rivales=con_rival(estrella), saldo=20_000_000, config=config)
        )
        == []
    )


def test_la_prima_y_el_redondeo_salen_de_config():
    raro = delantero(200, valor=8_123_456)
    # 8.123.456 × 1,1 = 8.935.801,6 → hacia arriba al paso de 10.000.
    (rec,) = sugerencias(correr(rivales=con_rival(raro), saldo=20_000_000))
    assert rec.importe == 8_940_000
    config = con_config(ofertas={"prima_minima": 0.2})
    (rec,) = sugerencias(
        correr(rivales=con_rival(delantero(200)), saldo=20_000_000, config=config)
    )
    assert rec.importe == 9_600_000
    assert "(un +20 % sobre su valor)" in textos(rec)[0]
    config = con_config(mercado={"paso_puja": 100_000})
    (rec,) = sugerencias(
        correr(rivales=con_rival(raro), saldo=20_000_000, config=config)
    )
    assert rec.importe == 9_000_000


def test_no_sugiere_mas_de_lo_que_hay_disponible_sobre_la_reserva():
    estrella = delantero(200)
    # Disponible = saldo − reserva (2M): con 10M son 8M, menos que los 8,8M.
    assert sugerencias(correr(rivales=con_rival(estrella), saldo=10_000_000)) == []
    assert len(sugerencias(correr(rivales=con_rival(estrella), saldo=10_800_000))) == 1
    assert sugerencias(correr(rivales=con_rival(estrella), saldo=None)) == []


def test_las_pujas_recomendadas_reducen_lo_disponible_para_ofertas():
    estrella = delantero(200)
    r = correr(rivales=con_rival(estrella), saldo=20_000_000, pujas=[puja(12_000_000)])
    assert sugerencias(r) == []
    assert r.inputs["disponible_ofertas"] == 6_000_000


def test_respeta_el_tope_de_exposicion_por_jugador():
    estrella = delantero(200)
    config = con_config(mercado={"max_exposicion_jugador": 0.01})
    assert (
        sugerencias(
            correr(rivales=con_rival(estrella), saldo=20_000_000, config=config)
        )
        == []
    )


def test_no_sugiere_si_no_hay_plazas_libres():
    estrella = delantero(200)
    config = con_config(liga={"plantilla_max": len(MIS)})
    assert (
        sugerencias(
            correr(rivales=con_rival(estrella), saldo=20_000_000, config=config)
        )
        == []
    )


def test_no_sugiere_jugadores_protegidos():
    estrella = delantero(200)
    protegido = correr(
        rivales=con_rival(estrella, protegido=CORTE + timedelta(hours=1)),
        saldo=20_000_000,
    )
    assert sugerencias(protegido) == []
    justo = correr(rivales=con_rival(estrella, protegido=CORTE), saldo=20_000_000)
    assert len(sugerencias(justo)) == 1  # la protección acaba justo en el corte


def test_no_sugiere_jugadores_de_managers_inactivos_ni_mios():
    estrella = delantero(200)
    inactivo = correr(rivales=con_rival(estrella), saldo=20_000_000, activos=())
    assert sugerencias(inactivo) == []
    mio = correr(rivales={99: [(estrella, PASADO)]}, saldo=20_000_000)
    assert sugerencias(mio) == []


def test_como_mucho_max_sugerencias_las_de_mayor_beneficio():
    jugadores = [delantero(200 + i, ep=9.0 + i, valor=8_000_000) for i in range(5)]
    r = correr(rivales=con_rival(*jugadores), saldo=100_000_000)
    sugeridas = sugerencias(r)
    assert [s.jugador_id for s in sugeridas] == [204, 203, 202]
    assert [s.score for s in sugeridas] == sorted(
        (s.score for s in sugeridas), reverse=True
    )
    config = con_config(ofertas={"max_sugerencias": 1})
    uno = sugerencias(correr(rivales=con_rival(*jugadores), saldo=100_000_000,
                             config=config))  # fmt: skip
    assert [s.jugador_id for s in uno] == [204]


def test_las_sugerencias_juntas_caben_en_lo_disponible():
    jugadores = [delantero(200 + i, ep=9.0 + i, valor=8_000_000) for i in range(3)]
    # Disponible 20M: caben dos de 8,8M (17,6M), no tres.
    r = correr(rivales=con_rival(*jugadores), saldo=22_000_000)
    assert [s.jugador_id for s in sugerencias(r)] == [202, 201]


def test_los_inputs_se_pueden_guardar_como_json():
    r = correr(
        [oferta(18, 6_500_000)], rivales=con_rival(delantero(200)), saldo=20_000_000
    )
    guardado = json.loads(json.dumps(r.inputs))
    assert guardado["recibidas"][0]["accion"] == "aceptar"
    assert guardado["recibidas"][0]["motivo"].startswith("Te ofrecen 6,5M")
    assert guardado["sugerencias"][0]["jugador_id"] == 200
    assert guardado["ingreso_aceptado"] == 6_500_000


def test_sin_ofertas_ni_rivales_no_recomienda_nada():
    r = correr()
    assert r.recomendaciones == ()
    assert r.inputs["recibidas"] == [] and r.inputs["sugerencias"] == []
