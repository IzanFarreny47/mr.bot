import json
import math
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from logic import clausulas as cl
from logic.clausulas import (
    HOY_CLAUSULADO,
    Ataque,
    clausula,
    contexto_liga,
    coste_subir,
    mejor_combinacion,
    preparar_defensa,
    recomendar_clausulas,
    riesgos_clausula,
)
from logic.features import JornadaProxima
from logic.rivals import ModeloRivales, PerfilRival
from logic.tipos import Recomendacion
from tests.builders import (
    AYER,
    CORTE,
    HACE_UN_RATO,
    OTRO,
    PRECIO,
    RIVAL,
    TERCERO,
    clausulazo,
    contexto_de,
    liga,
    mi_plantilla,
    modelo,
    perfil,
    plan_de,
    puja,
    rec,
    situacion,
)
from tests.builders import CONFIG_MODELOS as CONFIG

# Ids 1-14 de campo, 15-18 delanteros: el 15 (EP 14, 6M) vale 20,3M para mí.
MIS = mi_plantilla((14.0, 6.0, 5.0, 1.0))
FLOOR = 6_000_000  # el 15 se pagó (y vale) 6M: cláusula de 9M en el paso 0


# --- Montaje -------------------------------------------------------------------------


def historial(n, dias_feed=40):
    """`n` clausulazos entre rivales en los últimos días (ninguno hoy ni contra mí) y
    un fichaje antiguo que da `dias_feed` días de feed conocido (la tasa se mide sobre
    la ventana completa si el feed la cubre)."""
    clausulazos = [
        clausulazo(100 + i, OTRO, RIVAL, antes=timedelta(days=2 + i)) for i in range(n)
    ]
    antiguo = clausulazo(999, OTRO, RIVAL, antes=timedelta(days=dias_feed))
    return [*clausulazos, antiguo | {"tipo": "fichaje"}]


def datos_clausula(jid, floor=FLOOR, paso=0, escudo=False, protegido=False, **extra):
    return {
        "jugador_id": jid,
        "valor": FLOOR,
        "clausula": clausula(floor, paso, CONFIG),
        "clausula_floor": floor,
        "clausula_multiplicador": CONFIG["liga"]["clausula_multiplicadores"][paso],
        "clausula_paso": paso,
        "escudo": escudo,
        "protegido_hasta": CORTE + timedelta(hours=5) if protegido else CORTE - AYER,
    } | extra


def del_rival(jid, ep=16.0, cl_floor=FLOOR, valor=FLOOR, **extra):
    """(perfil, dict de la plantilla del rival) de un delantero con cláusula."""
    p = replace(perfil(jid, "DEL", ep, valor), confianza=0.9)
    d = datos_clausula(jid, floor=cl_floor, **extra) | {"posicion": "DEL"}
    return p, d


class Escena:
    """Una situación completa y las llamadas a D4. `mis_cl`: jugador → datos de
    cláusula (por defecto, solo el 15)."""

    def __init__(
        self,
        *,
        eventos=(),
        mis_cl=None,
        rivales=None,
        saldo=40_000_000,
        saldo_futuro=...,
        mis=MIS,
        distancias=None,
        config=CONFIG,
        inicio_jornada=None,
        inicios=(),
    ):
        self.config = config
        self.mis = mis
        self.rivales = rivales or {}
        mis_cl = {15: datos_clausula(15)} if mis_cl is None else mis_cl
        self.sit = situacion(
            mis,
            saldo=saldo,
            saldo_futuro=saldo_futuro,
            liga=liga(
                eventos, {m: [d for _, d in js] for m, js in self.rivales.items()}
            ),
            mis_clausulas=tuple(mis_cl.values()),
            proxima_jornada=JornadaProxima(108, 8, inicio_jornada)
            if inicio_jornada
            else None,
            inicios_jornadas=tuple(inicios),
        )
        self.perfiles = {p.jugador_id: p for p in mis}
        self.perfiles_rivales = {
            p.jugador_id: p for js in self.rivales.values() for p, _ in js
        }
        self.modelo = modelo(distancias)
        self.feats = contexto_de([*mis, *self.perfiles_rivales.values()])

    def defensa(self):
        return preparar_defensa(
            self.sit, self.perfiles, self.feats, PRECIO, self.config
        )

    def correr(self, *recomendaciones):
        """D4 con el plan del día tras aplicar `recomendaciones` (pujas, ofertas...)."""
        return recomendar_clausulas(
            self.sit,
            self.defensa(),
            self.perfiles,
            self.perfiles_rivales,
            self.feats,
            PRECIO,
            self.modelo,
            plan_de(self.sit, *recomendaciones, config=self.config),
            self.config,
        )


def acciones(resultado, accion) -> list[Recomendacion]:
    return [r for r in resultado.recomendaciones if r.accion == accion]


# --- Fórmula exacta ------------------------------------------------------------------


def test_los_ejemplos_reales_de_raphinha():
    # floor 58M: 87M sin subir, 116M tras un paso, que cuesta 0,2 × 58M.
    assert clausula(58_000_000, 0, CONFIG) == 87_000_000
    assert clausula(58_000_000, 1, CONFIG) == 116_000_000
    assert coste_subir(58_000_000, 1, CONFIG) == 11_600_000
    assert coste_subir(58_000_000, 2, CONFIG) == 23_200_000


def test_todos_los_pasos_y_el_fichaje_de_la_fixture():
    multiplicadores = [1.5, 2.0, 2.5, 3.0, 3.5, 4.0]
    for paso, m in enumerate(multiplicadores):
        assert clausula(10_000_000, paso, CONFIG) == round(10_000_000 * m)
    assert clausula(10_543_257, 0, CONFIG) == 15_814_886  # 15.814.885,5 de la web


def test_la_clausula_nunca_baja_de_1m():
    assert clausula(500_000, 0, CONFIG) == 1_000_000
    assert clausula(1_000, 0, CONFIG) == 1_000_000
    # Mister trunca: floor 666.666,67 → 133.333 por paso (no 133.334).
    assert coste_subir(500_000, 1, CONFIG) == 133_333
    assert coste_subir(500_000, 3, CONFIG) == 400_000


def test_el_coste_de_subir_se_trunca_a_euros_como_mister():
    # 0,2 × 10.543.259 = 2.108.651,8: se paga 2.108.651, no 2.108.652.
    assert coste_subir(10_543_259, 1, CONFIG) == 2_108_651
    assert (
        coste_subir(5_000_000, 3, CONFIG) == 3_000_000
    )  # sin perder 1 € por coma flotante


def test_la_formula_sale_de_config():
    otra = deepcopy(CONFIG)
    otra["liga"]["clausula_multiplicadores"] = [2.0, 3.0]
    otra["liga"]["clausula_coste_paso"] = 0.5
    assert clausula(10_000_000, 1, otra) == 30_000_000
    assert coste_subir(10_000_000, 1, otra) == 5_000_000


# --- Contexto de la liga -------------------------------------------------------------


def test_la_tasa_son_los_clausulazos_del_historial_entre_dias_y_managers():
    eventos = [*historial(6), clausulazo(1, OTRO, RIVAL, antes=timedelta(days=31))]
    eventos.append(clausulazo(2, OTRO, RIVAL, antes=-timedelta(hours=1)))  # futuro
    ctx = contexto_liga(Escena(eventos=eventos).sit, CONFIG)
    assert ctx.tasa == pytest.approx(6 / (30 * 4))  # 4 managers activos
    assert ctx.managers_rivales == 3


def test_cuenta_lo_recibido_y_hecho_hoy_en_el_dia_de_madrid():
    eventos = [
        clausulazo(1, RIVAL, 99, antes=HACE_UN_RATO),  # me han clausulado hoy
        clausulazo(2, 99, OTRO, antes=HACE_UN_RATO),  # he clausulado a OTRO hoy
        clausulazo(3, RIVAL, 99, antes=AYER),  # ayer: no cuenta
        clausulazo(4, TERCERO, RIVAL, antes=HACE_UN_RATO),  # RIVAL también hoy
    ]
    ctx = contexto_liga(Escena(eventos=eventos).sit, CONFIG)
    assert (ctx.recibidos_hoy, ctx.hechos_hoy) == (1, 1)
    assert ctx.rivales_con_clausulazo_hoy == {OTRO, RIVAL}


def test_sin_clausulazos_la_tasa_es_cero():
    ctx = contexto_liga(Escena().sit, CONFIG)
    assert (ctx.tasa, ctx.recibidos_hoy, ctx.hechos_hoy) == (0.0, 0, 0)
    assert ctx.rivales_con_clausulazo_hoy == frozenset()


# --- Defensa: riesgo de robo ---------------------------------------------------------


def p_robo(escena, jid, tasa):
    """Probabilidad diaria sin límite, calculada aparte con la fórmula de D4: la tasa
    ya es por manager, así que no se multiplica por los rivales, y se reparte entre
    mis jugadores que se pueden clausular."""
    defensa = escena.defensa()
    v = next(v for v in defensa.jugadores if v.jugador_id == jid)
    atractivo = (v.valor_rival - v.clausula) / v.clausula
    return tasa / defensa.expuestos * 2 / (1 + math.exp(-4.0 * atractivo))


def un_dia(config=CONFIG):
    otra = deepcopy(config)
    otra["clausulas"]["dias_horizonte"] = 1
    return otra


def test_un_jugador_con_escudo_no_tiene_riesgo():
    eventos = historial(9)
    e = Escena(eventos=eventos, mis_cl={15: datos_clausula(15, escudo=True)})
    assert riesgos_clausula(e.defensa(), CONFIG) == {15: 0.0}
    libre = Escena(eventos=eventos)
    assert riesgos_clausula(libre.defensa(), CONFIG)[15] > 0


def test_la_proteccion_temporal_solo_quita_los_dias_que_dura():
    eventos = historial(9)
    p = p_robo(Escena(eventos=eventos), 15, 9 / (30 * 4))
    libre = Escena(eventos=eventos)
    assert riesgos_clausula(libre.defensa(), CONFIG)[15] == pytest.approx(
        1 - (1 - p) ** 7
    )
    # Protegido 5 h: quedan 6 días enteros del horizonte de 7.
    unas_horas = Escena(
        eventos=eventos, mis_cl={15: datos_clausula(15, protegido=True)}
    )
    (v,) = unas_horas.defensa().jugadores
    assert (v.protegido, v.dias_expuesto) == (True, 6)
    assert riesgos_clausula(unas_horas.defensa(), CONFIG)[15] == pytest.approx(
        1 - (1 - p) ** 6
    )
    # Protegido 3 días: quedan 4.
    tres_dias = Escena(
        eventos=eventos,
        mis_cl={15: datos_clausula(15, protegido_hasta=CORTE + timedelta(days=3))},
    )
    assert riesgos_clausula(tres_dias.defensa(), CONFIG)[15] == pytest.approx(
        1 - (1 - p) ** 4
    )
    # Protegido más que el horizonte: sin riesgo.
    largo = Escena(
        eventos=eventos,
        mis_cl={15: datos_clausula(15, protegido_hasta=CORTE + timedelta(days=9))},
    )
    assert riesgos_clausula(largo.defensa(), CONFIG) == {15: 0.0}


def test_si_hoy_ya_me_han_clausulado_el_horizonte_cuenta_desde_manana():
    eventos = [*historial(9), clausulazo(1, RIVAL, 99, antes=HACE_UN_RATO)]
    e = Escena(eventos=eventos)
    (v,) = e.defensa().jugadores
    assert v.dias_expuesto == 6
    p = p_robo(e, 15, e.defensa().contexto.tasa)
    assert riesgos_clausula(e.defensa(), CONFIG)[15] == pytest.approx(1 - (1 - p) ** 6)
    # Las pérdidas esperadas también cuentan 6 días.
    perdida = cl._perdida_total(e.defensa(), {15: p}, {15: v.clausula}, CONFIG)
    assert perdida == pytest.approx((1 - (1 - p) ** 6) * (v.valor_justo - v.clausula))


def test_su_riesgo_es_la_formula_del_plan():
    e = Escena(eventos=historial(9), config=un_dia())
    tasa = 9 / (30 * 4)
    assert riesgos_clausula(e.defensa(), e.config)[15] == pytest.approx(
        p_robo(e, 15, tasa)
    )


def test_cuanto_mas_atractivo_para_los_rivales_mas_riesgo():
    # Mismo floor y cláusula; el 16 (EP 6) atrae menos que el 15 (EP 14).
    mis_cl = {15: datos_clausula(15), 16: datos_clausula(16)}
    e = Escena(eventos=historial(9), mis_cl=mis_cl)
    riesgos = riesgos_clausula(e.defensa(), CONFIG)
    assert riesgos[15] > riesgos[16] > 0


def test_una_clausula_mas_alta_reduce_el_riesgo():
    bajo = Escena(eventos=historial(9), mis_cl={15: datos_clausula(15, paso=0)})
    alto = Escena(eventos=historial(9), mis_cl={15: datos_clausula(15, paso=3)})
    assert (
        riesgos_clausula(alto.defensa(), CONFIG)[15]
        < riesgos_clausula(bajo.defensa(), CONFIG)[15]
    )


def test_la_tasa_contra_mi_se_reparte_entre_mis_jugadores_no_se_multiplica():
    # Con más jugadores igual de atractivos, cada uno corre menos riesgo: lo que se
    # espera recibir al día es la tasa contra mí, no la tasa por cada jugador.
    config = un_dia()
    uno = Escena(eventos=historial(9), config=config)
    dos = Escena(
        eventos=historial(9),
        mis_cl={15: datos_clausula(15), 16: datos_clausula(15, jugador_id=16)},
        config=config,
    )
    p_uno = riesgos_clausula(uno.defensa(), config)[15]
    p_dos = riesgos_clausula(dos.defensa(), config)
    assert dos.defensa().expuestos == 2
    assert p_dos[15] < p_uno
    assert sum(p_dos.values()) < 1.5 * p_uno


def test_solo_cabe_un_clausulazo_al_dia_asi_que_el_riesgo_se_reparte():
    config = un_dia()
    tasa = 9 / (30 * 4)
    solo = Escena(eventos=historial(9), config=config)
    p = p_robo(solo, 15, tasa)
    dos = Escena(
        eventos=historial(9),
        mis_cl={15: datos_clausula(15), 17: datos_clausula(15, jugador_id=17)},
        config=config,
    )
    # El 17 (EP 5) no tiene el mismo atractivo: calculamos las dos p por separado.
    p15, p17 = p_robo(dos, 15, tasa), p_robo(dos, 17, tasa)
    riesgos = riesgos_clausula(dos.defensa(), config)
    assert sum(riesgos.values()) == pytest.approx(1 - (1 - p15) * (1 - p17))
    assert sum(riesgos.values()) < p15 + p17  # no se suman: solo cabe uno
    assert riesgos[15] / riesgos[17] == pytest.approx(p15 / p17)
    assert riesgos[15] < p  # compartir riesgo con otro baja la parte del 15


def test_el_riesgo_del_horizonte_no_pasa_de_1():
    e = Escena(eventos=historial(60))
    assert riesgos_clausula(e.defensa(), CONFIG)[15] <= 1.0


# --- Defensa: qué blindar ------------------------------------------------------------


def test_recomienda_blindar_si_el_ahorro_supera_el_coste():
    e = Escena(eventos=historial(9))
    r = e.correr()
    (b,) = acciones(r, "blindar")
    d = b.detalle
    assert (b.tipo, b.jugador_id) == ("clausula", 15)
    assert b.importe == d["coste"] == coste_subir(FLOOR, d["pasos"], CONFIG)
    assert d["clausula_antes"] == 9_000_000
    assert d["clausula_despues"] == clausula(FLOOR, d["pasos"], CONFIG)
    assert d["riesgo"] > d["riesgo_despues"]
    assert d["perdida_evitada"] > b.importe  # compensa
    assert b.score == pytest.approx(d["perdida_evitada"] - b.importe)
    assert 2 <= len(b.factores) <= 3
    assert any("Subir" in f.descripcion for f in b.factores)
    assert r.inputs["defensa"]["motivo"] is None
    assert r.inputs["gasto"] == b.importe
    json.dumps(r.inputs)


def test_con_poco_riesgo_solo_compensa_un_paso():
    r = Escena(eventos=historial(3)).correr()
    (b,) = acciones(r, "blindar")
    assert b.detalle["pasos"] == 1
    assert b.detalle["clausula_despues"] == 12_000_000


def test_el_numero_de_pasos_es_el_que_mas_ahorra_neto():
    e = Escena(eventos=historial(9))
    (b,) = acciones(e.correr(), "blindar")
    neto = {}
    defensa = e.defensa()
    for k in range(1, 6):
        v = defensa.jugadores[0]
        nueva = clausula(v.floor, k, CONFIG)
        p0 = cl._p_inicial(defensa, CONFIG)
        antes = cl._perdida_total(defensa, p0, {15: v.clausula}, CONFIG)
        p1 = {15: cl._p_robo_dia(v, nueva, defensa, CONFIG)}
        despues = cl._perdida_total(defensa, p1, {15: nueva}, CONFIG)
        neto[k] = antes - despues - coste_subir(v.floor, k, CONFIG)
    assert b.detalle["pasos"] == max(neto, key=neto.get)


def test_no_blinda_si_no_hay_riesgo_o_si_no_compensa():
    assert acciones(Escena().correr(), "blindar") == []  # liga sin clausulazos
    # Se pagó 20M (cláusula 30M): para mí vale 20,3M, así que ya no pierdo nada.
    caro = Escena(
        eventos=historial(9), mis_cl={15: datos_clausula(15, floor=20_000_000)}
    )
    r = caro.correr()
    assert acciones(r, "blindar") == []
    assert r.inputs["defensa"]["blindajes"] == []


def test_no_blinda_a_un_jugador_con_escudo():
    e = Escena(eventos=historial(9), mis_cl={15: datos_clausula(15, escudo=True)})
    assert acciones(e.correr(), "blindar") == []


def test_blinda_a_un_protegido_unas_horas_y_dice_cuando_acaba_su_proteccion():
    e = Escena(eventos=historial(9), mis_cl={15: datos_clausula(15, protegido=True)})
    (b,) = acciones(e.correr(), "blindar")
    textos = [f.descripcion for f in b.factores]
    # CORTE + 5 h = 19:00 en Madrid (CEST).
    assert "Su protección acaba el 18/10 a las 19:00" in textos
    assert any("en 6 días" in t for t in textos)
    # Sin protección temporal no hay ese factor.
    (libre,) = acciones(Escena(eventos=historial(9)).correr(), "blindar")
    assert not any("protección" in f.descripcion for f in libre.factores)


def test_no_blinda_si_no_hay_saldo_para_pagarlo():
    e = Escena(eventos=historial(9), saldo=500_000)
    assert acciones(e.correr(), "blindar") == []


def test_las_pujas_recomendadas_se_descuentan_del_saldo_de_los_blindajes():
    e = Escena(eventos=historial(3), saldo=2_000_000)  # un paso cuesta 1,2M
    assert acciones(e.correr(), "blindar")
    assert acciones(e.correr(puja(1_500_000, 20)), "blindar") == []


def test_si_hoy_ya_me_han_clausulado_no_se_recomienda_blindar():
    hoy = Escena(eventos=[*historial(9), clausulazo(1, RIVAL, 99, antes=HACE_UN_RATO)])
    r = hoy.correr()
    assert acciones(r, "blindar") == []
    assert r.inputs["defensa"]["motivo"] == HOY_CLAUSULADO
    assert "nadie más puede hasta mañana" in HOY_CLAUSULADO
    # El mismo clausulazo, pero ayer: mañana vuelve a haber riesgo y se blinda.
    ayer = Escena(eventos=[*historial(9), clausulazo(1, RIVAL, 99, antes=AYER)])
    assert acciones(ayer.correr(), "blindar")
    assert ayer.correr().inputs["defensa"]["motivo"] is None


def test_el_limite_de_clausulazos_recibidos_sale_de_config():
    eventos = [*historial(9), clausulazo(1, RIVAL, 99, antes=HACE_UN_RATO)]
    otra = deepcopy(CONFIG)
    otra["liga"]["clausulazos_recibidos_max_dia"] = 2
    assert acciones(Escena(eventos=eventos, config=otra).correr(), "blindar")


def test_los_parametros_de_la_defensa_salen_de_config():
    base = Escena(eventos=historial(9))
    (normal,) = acciones(base.correr(), "blindar")
    otra = deepcopy(CONFIG)
    otra["clausulas"]["dias_horizonte"] = 1
    corto = Escena(eventos=historial(9), config=otra).correr()
    # Con un horizonte de un día casi nada compensa el coste.
    assert len(acciones(corto, "blindar")) == 0
    assert normal.detalle["pasos"] >= 1


# --- Ataque --------------------------------------------------------------------------


def rivales_con(**por_manager):
    ids = {"a": RIVAL, "b": OTRO, "c": TERCERO}
    return {ids[k]: v for k, v in por_manager.items()}


def escena_ataque(*, rivales=None, **kwargs):
    rivales = rivales or rivales_con(a=[del_rival(30)])
    return Escena(rivales=rivales, mis_cl={}, **kwargs)


def test_recomienda_clausular_si_el_beneficio_supera_el_umbral():
    e = escena_ataque()
    r = e.correr()
    (c,) = acciones(r, "clausular")
    blindaje = coste_subir(9_000_000, 1, CONFIG)  # pagaré 9M y tendré que blindarlo
    valor_justo = c.detalle["valor_justo"]
    assert (c.tipo, c.jugador_id, c.importe) == ("clausula", 30, 9_000_000)
    assert c.score == pytest.approx(valor_justo - 9_000_000 - blindaje)
    assert c.score > CONFIG["clausulas"]["umbral_beneficio_ataque"]
    assert c.detalle["dueno_id"] == RIVAL
    assert c.detalle["rival"] == "Rival"
    assert c.detalle["blindaje_previsto"] == blindaje == 1_800_000
    assert c.detalle["protegido_hasta"] < CORTE.isoformat()
    assert c.confianza == 0.9
    textos = [f.descripcion for f in c.factores]
    assert any("su cláusula es 9,0M" in t for t in textos)
    assert any("blindarlo después (~1,8M)" in t for t in textos)
    assert r.inputs["gasto"] == 9_000_000
    assert r.inputs["ataque"]["elegidos"] == [30]
    json.dumps(r.inputs)


def test_no_recomienda_si_el_beneficio_no_llega_al_umbral():
    e = escena_ataque(rivales=rivales_con(a=[del_rival(30, ep=9.0)]))  # vale 10M
    r = e.correr()
    assert acciones(r, "clausular") == []
    assert r.inputs["ataque"]["candidatos"] == []


def test_un_jugador_protegido_no_se_recomienda_y_dice_cuando_estara_disponible():
    e = escena_ataque(rivales=rivales_con(a=[del_rival(30, protegido=True)]))
    r = e.correr()
    assert acciones(r, "clausular") == []
    (p,) = r.inputs["ataque"]["protegidos"]
    assert p["jugador_id"] == 30
    assert p["escudo"] is False
    # CORTE + 5 h = 17:00 UTC = 19:00 en Madrid (CEST).
    assert p["disponible_texto"] == "disponible a partir del 18/10 a las 19:00"
    assert p["disponible_desde"] == (CORTE + timedelta(hours=5)).isoformat()


def test_un_jugador_con_escudo_no_se_puede_clausular():
    e = escena_ataque(rivales=rivales_con(a=[del_rival(30, escudo=True)]))
    r = e.correr()
    assert acciones(r, "clausular") == []
    (p,) = r.inputs["ataque"]["protegidos"]
    assert (p["escudo"], p["disponible_texto"]) == (True, "con escudo")


def test_un_rival_que_ya_ha_recibido_un_clausulazo_hoy_queda_fuera():
    eventos = [clausulazo(1, TERCERO, RIVAL, antes=HACE_UN_RATO)]
    e = escena_ataque(eventos=eventos)
    assert acciones(e.correr(), "clausular") == []
    # Otro rival que no ha recibido ninguno sí puede ser el objetivo.
    otro = escena_ataque(
        eventos=eventos, rivales=rivales_con(a=[del_rival(30)], b=[del_rival(31)])
    )
    (c,) = acciones(otro.correr(), "clausular")
    assert c.jugador_id == 31


def test_a_lo_sumo_3_al_dia_menos_los_que_ya_he_hecho_hoy():
    rivales = rivales_con(
        a=[del_rival(30, ep=14)], b=[del_rival(31, ep=15)], c=[del_rival(32, ep=16)]
    )
    assert len(acciones(escena_ataque(rivales=rivales).correr(), "clausular")) == 3
    # Ya hice dos hoy (a rivales que ahora no están en la plantilla de nadie).
    hechos = [
        clausulazo(1, 99, 800001, antes=HACE_UN_RATO),
        clausulazo(2, 99, 800002, antes=HACE_UN_RATO),
    ]
    r = escena_ataque(rivales=rivales, eventos=hechos).correr()
    (c,) = acciones(r, "clausular")
    assert c.jugador_id == 32  # la mejor
    ya_tres = [*hechos, clausulazo(3, 99, 800003, antes=HACE_UN_RATO)]
    r = escena_ataque(rivales=rivales, eventos=ya_tres).correr()
    assert acciones(r, "clausular") == []


def test_cada_clausulazo_es_a_un_rival_distinto():
    rivales = rivales_con(
        a=[del_rival(30, ep=14), del_rival(33, ep=16)], b=[del_rival(31, ep=15)]
    )
    r = escena_ataque(rivales=rivales).correr()
    assert {c.jugador_id for c in acciones(r, "clausular")} == {33, 31}


def test_respeta_el_saldo_sin_quedar_negativo_y_elige_la_mejor_combinacion():
    rivales = rivales_con(a=[del_rival(30, ep=16)], b=[del_rival(31, ep=14)])
    # Cada cláusula son 9M y el ataque respeta la reserva (2M): con 12M solo cabe una.
    r = escena_ataque(rivales=rivales, saldo=12_000_000).correr()
    (c,) = acciones(r, "clausular")
    assert c.jugador_id == 30
    assert r.inputs["gasto"] <= 10_000_000
    assert (
        acciones(escena_ataque(rivales=rivales, saldo=10_000_000).correr(), "clausular")
        == []
    )


def test_las_pujas_recomendadas_reducen_el_saldo_para_clausular():
    e = escena_ataque(saldo=12_000_000)
    assert acciones(e.correr(), "clausular")
    assert acciones(e.correr(puja(3_000_000, 20)), "clausular") == []


def test_los_ingresos_futuros_no_pagan_una_clausula_de_hoy():
    e = escena_ataque(saldo=7_000_000)  # 7M − 2M de reserva no llega a 9M
    assert acciones(e.correr(), "clausular") == []
    # Una oferta aceptada o una venta pendiente aún no han entrado en caja.
    assert acciones(e.correr(ingreso(5_000_000)), "clausular") == []
    futura = escena_ataque(saldo=7_000_000, saldo_futuro=20_000_000)
    assert acciones(futura.correr(), "clausular") == []
    assert futura.correr().inputs["contexto"]["presupuesto"] == 7_000_000


def test_el_presupuesto_es_lo_menor_entre_el_saldo_de_hoy_y_el_de_la_jornada():
    # Hoy hay 20M, pero hay pujas ya puestas que bajarán el saldo a 7M.
    pendiente = escena_ataque(saldo=20_000_000, saldo_futuro=7_000_000)
    r = pendiente.correr()
    assert r.inputs["contexto"]["presupuesto"] == 7_000_000
    assert acciones(r, "clausular") == []
    # Las pujas recomendadas se descuentan de ambos.
    sobrado = escena_ataque(saldo=20_000_000)
    r = sobrado.correr(puja(3_000_000, 20))
    assert r.inputs["contexto"]["presupuesto"] == 17_000_000


def test_no_se_blinda_con_dinero_que_aun_no_ha_llegado():
    e = Escena(eventos=historial(3), saldo=500_000, saldo_futuro=40_000_000)
    assert acciones(e.correr(ingreso(10_000_000)), "blindar") == []


def test_no_se_blinda_a_quien_se_va():
    e = Escena(eventos=historial(9))
    assert acciones(e.correr(), "blindar")
    r = e.correr(rec("venta", "vender", None, 15))
    assert acciones(r, "blindar") == []
    assert r.inputs["defensa"]["jugadores"] == []
    assert r.inputs["gasto"] == 0


def oferta_a_rival(importe, jid=40):
    return rec("oferta_rival", "ofrecer", importe, jid)


def ingreso(importe):
    """Una oferta recibida que se acepta: dinero que llegará, no que hay hoy."""
    return rec("oferta_recibida", "aceptar", importe, 900)


def test_las_ofertas_a_rivales_ocupan_la_plaza_libre_que_necesitaria_un_clausulazo():
    pocas = [*MIS, *[perfil(100 + i, "DEF", 4.0) for i in range(24 - len(MIS))]]
    e = escena_ataque(mis=pocas)  # una sola plaza libre
    assert len(acciones(e.correr(), "clausular")) == 1
    r = e.correr(oferta_a_rival(1_000_000))
    assert acciones(r, "clausular") == []
    assert r.inputs["ataque"]["maximo"] == 0
    assert r.inputs["contexto"]["ofertas_rivales"] == 1


def test_las_ofertas_a_rivales_gastan_el_dinero_que_necesitaria_un_clausulazo():
    e = escena_ataque(saldo=12_000_000)  # 9M de cláusula + 2M de reserva caben
    assert len(acciones(e.correr(), "clausular")) == 1
    r = e.correr(oferta_a_rival(2_000_000))
    assert acciones(r, "clausular") == []
    assert r.inputs["contexto"]["presupuesto"] == 10_000_000
    assert r.inputs["contexto"]["importe_ofertas_rivales"] == 2_000_000


def test_con_una_plaza_y_dinero_para_una_cosa_solo_se_recomienda_una():
    pocas = [*MIS, *[perfil(100 + i, "DEF", 4.0) for i in range(24 - len(MIS))]]
    e = escena_ataque(mis=pocas, saldo=11_500_000)
    oferta = oferta_a_rival(1_000_000)
    r = e.correr(oferta)
    hechas = [*acciones(r, "clausular")] + [oferta]
    assert len(hechas) == 1
    assert r.inputs["gasto"] + oferta.importe <= 11_500_000


def test_sin_plazas_libres_no_se_clausula():
    # 25 jugadores: la plantilla de 18 más 7 de relleno.
    llena = [*MIS, *[perfil(100 + i, "DEF", 4.0) for i in range(25 - len(MIS))]]
    e = escena_ataque(mis=llena)
    assert acciones(e.correr(), "clausular") == []
    pocas = [*MIS, *[perfil(100 + i, "DEF", 4.0) for i in range(24 - len(MIS))]]
    assert len(acciones(escena_ataque(mis=pocas).correr(), "clausular")) == 1
    r = escena_ataque(mis=pocas).correr(puja(1_000_000, 20))
    assert acciones(r, "clausular") == []


def test_el_bonus_de_rival_directo_puede_decidir():
    # Sin bonus: beneficio justo por debajo del umbral. Con el bonus pasa.
    for ep in (12.2, 12.5, 12.8):
        rivales = rivales_con(a=[del_rival(30, ep=ep)])
        lejos = acciones(escena_ataque(rivales=rivales).correr(), "clausular")
        cerca = escena_ataque(rivales=rivales, distancias={RIVAL: -10}).correr()
        if not lejos and acciones(cerca, "clausular"):
            (c,) = acciones(cerca, "clausular")
            assert c.detalle["rival_directo"] is True
            assert any("rival directo (a 10 pts)" in f.descripcion for f in c.factores)
            return
    pytest.fail("ningún EP de la prueba cae entre el umbral y el umbral + bonus")


def test_un_rival_lejano_no_cuenta_como_directo():
    rivales = rivales_con(a=[del_rival(30)])
    e = escena_ataque(rivales=rivales, distancias={RIVAL: 300})
    (c,) = acciones(e.correr(), "clausular")
    assert c.detalle["rival_directo"] is False
    base = escena_ataque(rivales=rivales, distancias={RIVAL: 10}).correr()
    (directo,) = acciones(base, "clausular")
    bonus = CONFIG["clausulas"]["bonus_rival_directo"]
    assert directo.score - c.score == pytest.approx(bonus)


def test_sin_datos_de_clausula_del_rival_no_se_puede_evaluar():
    p, d = del_rival(30)
    d["clausula"] = None
    e = escena_ataque(rivales=rivales_con(a=[(p, d)]))
    assert acciones(e.correr(), "clausular") == []


def test_los_parametros_del_ataque_salen_de_config():
    otra = deepcopy(CONFIG)
    otra["clausulas"]["umbral_beneficio_ataque"] = 50_000_000
    assert acciones(escena_ataque(config=otra).correr(), "clausular") == []
    otra = deepcopy(CONFIG)
    otra["clausulas"]["pasos_blindaje_tras_robo"] = 2
    (c,) = acciones(escena_ataque(config=otra).correr(), "clausular")
    assert c.detalle["blindaje_previsto"] == 3_600_000
    otra = deepcopy(CONFIG)
    otra["liga"]["clausulazos_hechos_max_dia"] = 0
    assert acciones(escena_ataque(config=otra).correr(), "clausular") == []


def test_mejor_combinacion_busca_la_mejor_y_no_la_voraz():
    def a(jid, manager, clausula, beneficio):
        return Ataque(jid, manager, f"J{jid}", clausula, 0, 0, False, None,
                      beneficio, 1.0, "R", CORTE)  # fmt: skip

    cands = [a(1, 1, 10, 5.0), a(2, 2, 6, 4.0), a(3, 3, 6, 4.0), a(4, 3, 1, 2.5)]
    # Con 12 de presupuesto: 2 + 3 (8) y no el 1 (5); el 4 es del mismo rival que el 3.
    assert {c.jugador_id for c in mejor_combinacion(cands, 3, 12)} == {2, 3}
    assert [c.jugador_id for c in mejor_combinacion(cands, 1, 12)] == [1]
    assert mejor_combinacion(cands, 0, 12) == []
    assert mejor_combinacion(cands, 3, 0) == []


# --- Defensa y ataque juntos ---------------------------------------------------------


def test_defensa_y_ataque_comparten_el_saldo_y_se_guardan_como_json():
    rivales = rivales_con(a=[del_rival(30)])
    # Con 11M: el blindaje (1,2M o más) deja menos de 9M para la cláusula del rival.
    e = Escena(eventos=historial(3), rivales=rivales, saldo=9_500_000)
    r = e.correr()
    assert len(acciones(r, "blindar")) == 1
    assert acciones(r, "clausular") == []
    sobrado = Escena(eventos=historial(3), rivales=rivales, saldo=30_000_000).correr()
    assert len(acciones(sobrado, "blindar")) == 1
    assert len(acciones(sobrado, "clausular")) == 1
    assert sobrado.inputs["gasto"] == sum(x.importe for x in sobrado.recomendaciones)
    json.dumps(sobrado.inputs)
    assert sobrado.inputs["contexto"]["presupuesto"] == 30_000_000
    assert sobrado.inputs["ataque"]["maximo"] == 3


def test_la_tasa_se_mide_sobre_los_dias_de_feed_conocidos_si_son_menos_que_la_ventana():
    # El feed empieza hace 6 días: 3 clausulazos en 6 días y 4 managers, no en 30.
    eventos = [
        clausulazo(i, OTRO, RIVAL, antes=timedelta(days=d))
        for i, d in enumerate((2, 4, 6))
    ]
    ctx = contexto_liga(Escena(eventos=eventos).sit, CONFIG)
    assert ctx.tasa == pytest.approx(3 / (6 * 4))
    # Con feed de sobra (40 días) se usa la ventana de 30.
    ctx = contexto_liga(Escena(eventos=historial(3)).sit, CONFIG)
    assert ctx.tasa == pytest.approx(3 / (30 * 4))


def test_la_tasa_divide_por_un_dia_como_minimo():
    eventos = [clausulazo(1, OTRO, RIVAL, antes=timedelta(hours=1))]
    ctx = contexto_liga(Escena(eventos=eventos).sit, CONFIG)
    assert ctx.tasa == pytest.approx(1 / (1 * 4))


def test_sin_datos_de_clausula_de_mi_plantilla_no_hay_defensa():
    r = Escena(eventos=historial(9), mis_cl={}).correr()
    assert r.recomendaciones == ()
    assert r.inputs["defensa"]["jugadores"] == []


def test_una_lectura_antigua_sin_floor_supone_el_paso_cero():
    antigua = datos_clausula(15) | {"clausula_floor": None, "clausula_paso": None,
                                    "escudo": None}  # fmt: skip
    e = Escena(eventos=historial(9), mis_cl={15: antigua})
    (v,) = e.defensa().jugadores
    assert (v.floor, v.paso, v.clausula, v.protegido) == (
        6_000_000,
        0,
        9_000_000,
        False,
    )


def test_clausular_respeta_la_reserva_minima_y_blindar_puede_usarla():
    # 9M de cláusula: con 10M el ataque dejaría 1M (< 2M de reserva) y no se propone.
    assert acciones(escena_ataque(saldo=10_000_000).correr(), "clausular") == []
    assert acciones(escena_ataque(saldo=11_000_000).correr(), "clausular")


def test_no_se_propone_clausular_al_jugador_al_que_ya_se_sugiere_ofrecer():
    # D5 propone ofrecer por el 30 (más barato si acepta): no se repite como
    # clausulazo, pero el otro candidato (31) sigue disponible.
    rivales = rivales_con(a=[del_rival(30, ep=16)], b=[del_rival(31, ep=14)])
    e = escena_ataque(rivales=rivales, saldo=40_000_000)
    assert {c.jugador_id for c in acciones(e.correr(), "clausular")} == {30, 31}
    r = e.correr(oferta_a_rival(1_000_000, jid=30))
    assert {c.jugador_id for c in acciones(r, "clausular")} == {31}


def test_no_se_propone_clausular_al_jugador_por_el_que_ya_se_puja():
    rivales = rivales_con(a=[del_rival(30, ep=16)], b=[del_rival(31, ep=14)])
    e = escena_ataque(rivales=rivales, saldo=40_000_000)
    r = e.correr(puja(1_000_000, 30))
    assert {c.jugador_id for c in acciones(r, "clausular")} == {31}


def test_aceptar_una_oferta_libera_una_plaza_para_clausular():
    rivales = rivales_con(a=[del_rival(30, ep=16)], b=[del_rival(31, ep=14)])
    pocas = [*MIS, *[perfil(100 + i, "DEF", 4.0) for i in range(24 - len(MIS))]]
    e = escena_ataque(mis=pocas, rivales=rivales, saldo=40_000_000)  # una plaza
    assert len(acciones(e.correr(), "clausular")) == 1
    r = e.correr(ingreso(1_000_000))
    assert len(acciones(r, "clausular")) == 2
    assert r.inputs["ataque"]["maximo"] == 2


# --- Riesgo por rival ----------------------------------------------------------------

BASE = {"POR": 0.2, "DEF": 0.2, "MED": 0.2, "DEL": 0.2}


def modelo_con(necesidades=None, distancias=None):
    """Modelo de rivales con las `necesidades` (manager → posición → 0-1) dadas."""
    necesidades, distancias = necesidades or {}, distancias or {}
    perfiles = {
        m: PerfilRival(
            m, 0, 1.08, 0.1, 0.0, necesidades.get(m, BASE), None, distancias.get(m), 0.0
        )
        for m in (RIVAL, OTRO, TERCERO)
    }
    nombres = {RIVAL: "Rival", OTRO: "Otro", TERCERO: "Tercero"}
    return ModeloRivales(perfiles, 1.08, 0.1, 0, 0.0, nombres)


def defensa_con(e, modelo_rivales):
    return preparar_defensa(e.sit, e.perfiles, e.feats, PRECIO, CONFIG, modelo_rivales)


def test_quien_clausula_mas_es_la_mayor_amenaza_y_sin_historial_no_es_cero():
    e = Escena(eventos=historial(9))  # los 9 clausulazos los hace OTRO
    por_id = {a.manager_id: a for a in defensa_con(e, modelo_con()).amenazas}
    assert por_id[OTRO].clausulazos == 9
    assert por_id[OTRO].tasa > por_id[RIVAL].tasa > 0
    assert por_id[RIVAL].tasa == pytest.approx(por_id[TERCERO].tasa)


def test_ritmo_de_cada_rival_suavizado_hacia_la_liga():
    """λ_r = (n_r + m · tasa) / (días + m), y contra mí λ_r / rivales: si clausula,
    puede elegir a cualquiera de los demás."""
    e = Escena(eventos=historial(9))
    ctx = contexto_liga(e.sit, CONFIG)
    m = CONFIG["clausulas"]["prior_dias"]
    por_id = {a.manager_id: a for a in cl.amenazas(ctx, modelo_con(), CONFIG)}
    assert por_id[OTRO].tasa == pytest.approx((9 + m * ctx.tasa) / (30 + m) / 3)
    assert por_id[RIVAL].tasa == pytest.approx((0 + m * ctx.tasa) / (30 + m) / 3)
    assert all(p == pytest.approx(1) for p in por_id[RIVAL].pesos.values())


def test_los_pesos_reparten_el_ritmo_de_cada_rival_entre_posiciones_sin_inflarlo():
    necesita_del = {RIVAL: {**BASE, "DEL": 1.0}}
    defensa = defensa_con(Escena(eventos=historial(9)), modelo_con(necesita_del))
    pesos = {a.manager_id: a.pesos for a in defensa.amenazas}
    assert pesos[RIVAL]["DEL"] > 1 > pesos[RIVAL]["MED"]
    assert all(p == pytest.approx(1) for p in pesos[OTRO].values())
    for p in pesos.values():
        assert sum(p.values()) / len(p) == pytest.approx(1)


def test_un_delantero_corre_mas_riesgo_si_el_que_clausula_necesita_delanteros():
    e = Escena(eventos=historial(9))
    otro_necesita = defensa_con(e, modelo_con({OTRO: {**BASE, "DEL": 1.0}}))
    nadie_necesita = defensa_con(e, modelo_con())
    assert (
        riesgos_clausula(otro_necesita, CONFIG)[15]
        > riesgos_clausula(nadie_necesita, CONFIG)[15]
    )


def test_un_rival_directo_me_elige_mas_a_mi_que_a_los_demas():
    """RIVAL y TERCERO no tienen clausulazos (mismo ritmo), pero RIVAL va cerca de mí:
    de sus clausulazos me toca una parte f / (f + R − 1) en vez de 1 / R."""
    e = Escena(eventos=historial(9))
    ctx = contexto_liga(e.sit, CONFIG)
    por_id = {
        a.manager_id: a
        for a in cl.amenazas(ctx, modelo_con(distancias={RIVAL: 5}), CONFIG)
    }
    f = CONFIG["clausulas"]["multiplicador_rival_directo"]
    assert por_id[RIVAL].tasa / por_id[TERCERO].tasa == pytest.approx(
        (f / (f + 2)) / (1 / 3)
    )
    assert por_id[RIVAL].pesos == por_id[TERCERO].pesos


def test_si_ningun_rival_destaca_no_se_nombra_a_ninguno():
    e = Escena(eventos=historial(9))
    ctx = replace(contexto_liga(e.sit, CONFIG), hechos_por_manager={})
    defensa = replace(
        defensa_con(e, modelo_con()), amenazas=cl.amenazas(ctx, modelo_con(), CONFIG)
    )
    assert cl.amenaza_principal(defensa.jugadores[0], defensa) is None


def test_el_blindaje_dice_quien_mas_lo_querria():
    e = Escena(eventos=historial(9))
    defensa = defensa_con(e, modelo_con())
    r = recomendar_clausulas(
        e.sit,
        defensa,
        e.perfiles,
        e.perfiles_rivales,
        e.feats,
        PRECIO,
        e.modelo,
        plan_de(e.sit, config=CONFIG),
        CONFIG,
    )
    (b,) = acciones(r, "blindar")
    textos = [f.descripcion for f in b.factores]
    assert any(
        t.startswith("Quien más lo querría: Otro (9 clausulazos en 30 días")
        for t in textos
    )


def test_no_blinda_si_la_ganancia_no_llega_al_umbral():
    (b,) = acciones(Escena(eventos=historial(9)).correr(), "blindar")
    config = deepcopy(CONFIG)
    config["clausulas"]["umbral_beneficio_defensa"] = round(b.score) + 1
    assert (
        acciones(Escena(eventos=historial(9), config=config).correr(), "blindar") == []
    )


# --- Bloqueo antes de la jornada ------------------------------------------------------


def expuesto(inicio_jornada):
    (v,) = (
        Escena(eventos=historial(9), inicio_jornada=inicio_jornada).defensa().jugadores
    )
    return v.dias_expuesto


def test_las_24_h_antes_de_la_jornada_no_cuentan_como_riesgo():
    assert expuesto(None) == 7  # sin inicio conocido, todo el horizonte
    assert expuesto(CORTE + timedelta(days=3)) == 6  # bloqueo [2 d, 3 d)
    # Solo la parte del bloqueo dentro del horizonte: 12 h de 24, 6,5 días.
    assert expuesto(CORTE + timedelta(days=7, hours=12)) == 6
    assert expuesto(CORTE + timedelta(days=9)) == 7  # bloqueo fuera del horizonte
    # Con la jornada en curso, cuenta el bloqueo de la siguiente (una por semana).
    assert expuesto(CORTE - timedelta(days=1)) == 6


def test_el_riesgo_baja_con_el_bloqueo():
    libre = Escena(eventos=historial(9))
    con = Escena(eventos=historial(9), inicio_jornada=CORTE + timedelta(days=3))
    p = p_robo(libre, 15, 9 / (30 * 4))
    assert riesgos_clausula(con.defensa(), CONFIG)[15] == pytest.approx(
        1 - (1 - p) ** 6
    )


def test_el_bloqueo_y_la_proteccion_no_se_descuentan_dos_veces():
    # Protegido 3 días y bloqueo [2 d, 3 d): solo se pierden 3 días, quedan 4.
    e = Escena(
        eventos=historial(9),
        mis_cl={15: datos_clausula(15, protegido_hasta=CORTE + timedelta(days=3))},
        inicio_jornada=CORTE + timedelta(days=3),
    )
    (v,) = e.defensa().jugadores
    assert v.dias_expuesto == 4


def test_sin_horas_de_bloqueo_en_config_no_hay_bloqueo():
    config = deepcopy(CONFIG)
    config["liga"]["clausulas_bloqueo_horas"] = 0
    e = Escena(eventos=historial(9), config=config, inicio_jornada=CORTE)
    assert cl.bloqueos(e.sit, CORTE + timedelta(days=30), config) == []


def test_en_el_bloqueo_no_se_recomienda_clausular():
    inicio = CORTE + timedelta(hours=5)
    r = escena_ataque(inicio_jornada=inicio).correr()
    assert acciones(r, "clausular") == []
    assert r.inputs["ataque"]["bloqueado_hasta"] == inicio.isoformat()
    json.dumps(r.inputs)
    # Fuera del bloqueo, sí.
    assert acciones(escena_ataque().correr(), "clausular")
    assert escena_ataque().correr().inputs["ataque"]["bloqueado_hasta"] is None


def test_si_el_bloqueo_empieza_antes_de_un_dia_el_clausulazo_lleva_hora_limite():
    # Empieza a las CORTE + 6 h = 18:00 UTC = 20:00 en Madrid (CEST).
    r = escena_ataque(inicio_jornada=CORTE + timedelta(hours=30)).correr()
    (c,) = acciones(r, "clausular")
    textos = [f.descripcion for f in c.factores]
    assert (
        "Hazlo antes del 18/10 a las 20:00: luego no se puede clausular hasta que "
        "empiece la jornada" in textos
    )
    # Si queda más de un día, no hace falta.
    (c,) = acciones(
        escena_ataque(inicio_jornada=CORTE + timedelta(days=3)).correr(), "clausular"
    )
    assert not any("Hazlo antes" in f.descripcion for f in c.factores)


def test_con_la_jornada_empezada_el_clausulado_no_puntua_en_ella():
    (antes,) = acciones(escena_ataque().correr(), "clausular")
    (empezada,) = acciones(
        escena_ataque(inicio_jornada=CORTE - timedelta(hours=1)).correr(), "clausular"
    )
    assert empezada.detalle["valor_justo"] < antes.detalle["valor_justo"]
    assert any("ya ha empezado" in f.descripcion for f in empezada.factores)
    assert not any("ya ha empezado" in f.descripcion for f in antes.factores)


def test_en_el_bloqueo_el_blindaje_dice_que_puede_esperar():
    inicio = CORTE + timedelta(hours=5)
    (b,) = acciones(
        Escena(eventos=historial(9), inicio_jornada=inicio).correr(), "blindar"
    )
    textos = [f.descripcion for f in b.factores]
    # CORTE + 5 h = 19:00 en Madrid (CEST).
    assert (
        "Nadie puede clausular hasta el 18/10 a las 19:00 (empieza la jornada): "
        "puedes esperar a entonces" in textos
    )


def test_el_bloqueo_usa_el_calendario_real():
    # En curso desde ayer y la siguiente entre semana, a los 3 días: bloqueo [2 d, 3 d).
    inicios = (CORTE - timedelta(days=1), CORTE + timedelta(days=3))
    e = Escena(eventos=historial(9), inicio_jornada=inicios[0], inicios=inicios)
    assert cl.bloqueos(e.sit, CORTE + timedelta(days=7), CONFIG) == [
        (CORTE + timedelta(days=2), CORTE + timedelta(days=3))
    ]
    # Más allá del calendario conocido, una por semana.
    assert cl.bloqueos(e.sit, CORTE + timedelta(days=10), CONFIG)[-1] == (
        CORTE + timedelta(days=9),
        CORTE + timedelta(days=10),
    )


def test_con_la_jornada_empezada_mi_jugador_vale_menos_para_la_defensa():
    (antes,) = Escena(eventos=historial(9)).defensa().jugadores
    (empezada,) = (
        Escena(eventos=historial(9), inicio_jornada=CORTE - timedelta(hours=1))
        .defensa()
        .jugadores
    )
    assert empezada.valor_justo < antes.valor_justo


def test_con_horizonte_de_una_jornada_no_se_queda_sin_jornadas():
    config = deepcopy(CONFIG)
    config["horizonte_jornadas"] = 1
    sit = situacion(MIS, proxima_jornada=JornadaProxima(108, 8, CORTE))
    assert cl.jornadas_tras_la_actual(sit, config) is None
    assert cl.jornadas_tras_la_actual(sit, CONFIG) == range(
        1, CONFIG["horizonte_jornadas"]
    )
