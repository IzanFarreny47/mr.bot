"""Datos de juguete para los tests del motor: una mini-liga con tres jugadores.

- Jugador 1 (DEL, equipo 10): 7 jornadas jugadas (salvo la 2, lesionado), con
  estadísticas y valor diario.
- Jugador 2 (POR, equipo 11): solo existe, sin ningún dato.
- Jugador 3 (MED, equipo 10): llegó tarde, 2 jornadas del equipo y 1 partido.
Jornada k: id 100 + k, empieza el 1-sep + 7·(k-1) días y dura dos días.
"""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

from core.database import BaseDatos
from core.models import (
    AlineacionExterna,
    EstadisticasJornada,
    EstadoExterno,
    JugadorCatalogo,
    JugadorDetalle,
    PartidoProximo,
    PuntosJornada,
)
from logic.availability import PrediccionDisponibilidad
from logic.compras import recomendar_compras
from logic.features import (
    DatosLiga,
    DatosMotor,
    Features,
    FeaturesJugador,
    JornadaProxima,
    MediaPosicion,
    Situacion,
)
from logic.plan import PlanDia, plan_inicial
from logic.recommender import ejecutar_motor
from logic.rivals import ModeloRivales, PerfilRival
from logic.tipos import Recomendacion
from logic.valuation import PerfilJugador, precio_punto

BASE = datetime(2026, 9, 1, tzinfo=UTC)
CORTE = datetime(2026, 10, 18, 12, tzinfo=UTC)  # jornadas 1-7 terminadas
LEIDO = datetime(2026, 10, 1, 8, tzinfo=UTC)
FUENTE = "futbolfantasy"

CONFIG = {
    "horizonte_jornadas": 4,
    "ewma_alpha": 0.5,
    "features": {
        "ventanas": [3, 5],
        "dias_volatilidad": 3,
        "min_partidos_media_posicion": 3,
        "suavizado_rival": 20,
        "suavizado_local": 0,
        "estadisticas": ["keyPass", "saves"],
    },
    "disponibilidad": {"minutos_titular": 82, "minutos_suplente": 22},
}

# Jugador 1: jornada → (puntos, titular, lesionado); None = su equipo jugó y él no.
_PUNTOS_1 = {
    1: (4, True, False),
    2: (None, False, True),
    3: (6, True, False),
    4: (2, False, False),
    5: (8, True, False),
    6: (10, True, False),
    7: (6, True, False),
}
# jornada → (minutos, nota, local, valor_inicio, estadísticas)
_STATS_1 = {
    1: (90, 7.0, True, 3_000_000, {"keyPass": 2}),
    3: (80, 7.5, False, 3_000_000, {"keyPass": 1}),
    4: (20, 6.0, True, 3_000_000, {}),
    5: (90, 8.0, False, 3_000_000, {"keyPass": 3}),
    6: (90, 9.0, True, 3_000_000, {"keyPass": 2}),
    7: (90, 7.0, False, 3_500_000, {"keyPass": 2}),
}
_VALORES_1 = [
    (date(2025, 10, 10), 9_000_000),  # fuera de los 365 días
    (date(2026, 10, 9), 3_500_000),
    (date(2026, 10, 10), 2_000_000),
    (date(2026, 10, 11), 2_000_000),
    (date(2026, 10, 12), 2_000_000),
    (date(2026, 10, 13), 2_200_000),
    (date(2026, 10, 14), 2_400_000),
    (date(2026, 10, 15), 2_400_000),
    (date(2026, 10, 16), 2_600_000),
    (date(2026, 10, 17), 2_700_000),
    (date(2026, 10, 18), 2_800_000),
]


CONFIG_MODELOS = {
    "horizonte_jornadas": 4,
    "notificaciones": {
        "silencio_nocturno": ["00:00", "08:00"],
        "max_pujas": 5,
        "repetida_tras_dias": 3,
        "callar_venta_dias": 14,
    },
    "descuento_jornadas": 0.85,
    "liga": {
        "dinero_por_punto": 100_000,
        "proteccion_clausula_dias": 1,
        "clausulas_bloqueo_horas": 24,
        "clausulazos_recibidos_max_dia": 1,
        "clausulazos_hechos_max_dia": 3,
        "clausula_multiplicadores": [1.5, 2.0, 2.5, 3.0, 3.5, 4.0],
        "clausula_coste_paso": 0.2,
        "clausula_minima": 1_000_000,
        "jornadas_temporada": 38,
        "fin_ciclo": 15,
        "plantilla_max": 25,
        "formaciones": ["4-4-2", "4-5-1", "4-3-3", "3-4-3", "3-5-2", "5-4-1", "5-3-2"],
        "capitan": [
            {"valor_max": 5_000_000, "mult": 3.0},
            {"valor_max": 10_000_000, "mult": 2.0},
            {"valor_max": None, "mult": 1.5},
        ],
        "minimos_posicion": {"POR": 1, "DEF": 5, "MED": 5, "DEL": 3},
        "minimos_recomendados": {"POR": 2, "DEF": 6, "MED": 6, "DEL": 4},
    },
    "venta": {
        "liquidez_permanente": True,
        "factor_precio_juego": 1.0,
        "umbral_venta": 300_000,
        "factor_bajada": 1.0,
        "umbral_bajada": 0.03,
        "umbral_titularidad": 0.4,
        "umbral_ep_prescindible": 0.5,
        "max_ventas_plan": 4,
        "candidatos_plan": 12,
    },
    "saldo": {"mercados_alarma": 3, "mercados_aviso": 1},
    "ofertas": {
        "umbral_aceptar": 0,
        "factor_trueque": 0.9,
        "factor_rival_directo": 0.3,
        "prima_minima": 0.10,
        "umbral_sugerir": 1_000_000,
        "max_sugerencias": 3,
    },
    "copias": {"carpeta": "copias", "diarias": 7, "semanales": 4},
    "recalibracion": {
        "dias_nuevos_valor": 14,
        "ofertas_nuevas": 100,
        "jornadas_nuevas_puntos": 3,
        "mejora_minima_puntos": 0.005,
        "dias_simulacion": 35,
        "mejora_minima": 0.05,
        "cambio_brusco": 3.0,
        "cambio_prediccion": 0.5,
    },
    "evaluacion": {"jornadas_once": 8, "cobertura_once": 0.9, "dias_plantilla_once": 7},
    "epocas": {"fraccion_reinicio": 0.5, "dias_aviso": 7},
    "horarios": {
        "mercados": ["05:00", "17:00"],
        "informe_diario": "08:00",
        "informe_reintento_min": 30,
        "informe_reintentos": 4,
        "vigilar": ["13:00", "17:15", "21:00"],
        "prejornada_tras_mercado_min": 15,
        "prejornada_horas_antes": 2,
        "reintento_error_min": 15,
        "aviso_sin_datos_h": 6,
        "aviso_sin_datos_cerca_h": 2,
        "reintento_contrato_min": 60,
        "reintento_liga_min": 15,
        "copia_diaria": "03:00",
        "informe_semanal_dia": 0,
        "informe_semanal_hora": "09:00",
        "informe_semanal_dias_evaluacion": 14,
        "despertar_max_min": 15,
    },
    "riesgo": {
        "lambda": 0.3,
        "pesos": {
            "lesion": 0.3,
            "rol": 0.3,
            "valor": 0.2,
            "clausula": 0.1,
            "salida": 0.1,
        },
        "volatilidad_ref": 0.03,
        "extra_techo": 0.3,
    },  # fmt: skip
    "clausulas": {
        "umbral_beneficio_ataque": 1_500_000,
        "bonus_rival_directo": 500_000,
        "dias_historial": 30,
        "factor_valor_rival": 1.0,
        "pendiente_atractivo": 4.0,
        "dias_horizonte": 7,
        "pasos_blindaje_tras_robo": 1,
        "umbral_beneficio_defensa": 0,
        "prior_dias": 15,
        "multiplicador_rival_directo": 1.5,
    },
    "precio_punto": {
        "valor_competitivo": 150_000,
        "rampa_jornadas": 3,
        "valor_dinero_final": 0.1,
        "multiplicador_si_cerca_lider": 1.5,
        "distancia_cerca_lider": 30,
    },
    "alineacion": {"capitan_min_p_juega": 0.7, "alternativas": 2},
    "reglas": {"horas_max_datos": 30},
    "mercado": {
        "margen_seguridad": 0.08,
        "reserva_minima": 2_000_000,
        "max_exposicion_jugador": 0.25,
        "sobrepago_rival_por_defecto": 0.08,
        "top_n_informe": 8,
        "dispersion_pujas_rivales": 0.10,
        "p_sin_pujas": 0.25,
        "paso_puja": 10_000,
        # Apagado por defecto: los tests de la financiación lo encienden.
        "financiar": {
            "activo": False,
            "margen_venta": 0.10,
            "beneficio_minimo": 400_000,
        },
        "umbral_compra_clara": 300_000,
        "umbral_interesante": 50_000,
        "umbral_confianza": 0.5,
        "recorte_confianza": 0.2,
        "umbral_ep_puntuar": 1.0,
        "umbral_revalorizacion": 0.05,
        "umbral_titular_vuelta": 0.6,
        "margen_calendario": 0.05,
    },
    "rivales": {
        "prior_compras": 5,
        "franjas_valor": [1_000_000, 5_000_000, 15_000_000],
        "dias_actividad": 21,
        "necesidad_base": 0.2,
        "q_base": 0.35,
        "q_max": 0.9,
        "umbral_masa": 0.005,
        "masa_previa": 0.5,
        "margen_masa": 1000,
        "peso_necesidad": 0.6,
        "suavizado_actividad": 0.0,
        "peso_tendencia": 0.0,
        "tendencia_max": 0.3,
        "distancia_rival_directo": 40,
        "factor_defensivo": 0.3,
    },
    "disponibilidad": {
        "umbral_alinear": 0.6,
        "factor_duda": 0.5,
        "factor_vuelta_lesion": 0.6,
        "jornadas_vuelta_lesion": 2,
        "pesos": {"alineacion": 0.5, "titularidades": 0.3, "minutos": 0.2},
        "p_titular_sin_datos": 0.3,
        "p_entra_banquillo_defecto": 0.3,
        "jornadas_previas": 1.5,
        "ventana_frecuencias": 5,
        "minutos_titular": 82,
        "minutos_suplente": 22,
        "confianza_sin_fuente": 0.7,
        "dias_validez_fuente": 2,
        "jornadas_confianza_plena": 5,
        "confianza_minima": 0.2,
    },
    "puntos_esperados": {
        "prior_partidos": 5,
        "peso_rival": 1.0,
        "media_sin_datos": 4.0,
        "peso_forma": 0.5,
        "forma_min": 0.6,
        "forma_max": 1.4,
        "puntos_minimos": -3,
        "partidos_confianza_plena": 8,
    },
    "tendencia_umbrales_pct_dia": {
        "subida_fuerte": 3.0,
        "sube": 0.8,
        "baja": -0.8,
        "bajada_picado": -3.0,
    },
    "tendencia_valor": {
        # Inercia de prueba: a 1 día, 0,5 × d1 + 0,1 × d3; a 7 días, 2 × d1 + 0,5 × d3.
        "pesos_1d": {
            "d1": 0.5,
            "d3": 0.1,
            "d7": 0.0,
            "d1_sube": 0.0,
            "racha": 0.0,
            "volatilidad": 0.0,
            "dist_max": 0.0,
            "dist_min": 0.0,
            "constante": 0.0,
        },
        "pesos_7d": {
            "d1": 2.0,
            "d3": 0.5,
            "d7": 0.0,
            "d1_sube": 0.0,
            "racha": 0.0,
            "volatilidad": 0.0,
            "dist_max": 0.0,
            "dist_min": 0.0,
            "constante": 0.0,
        },
        "sorpresa": {
            "eur_punto_1d": [20_000, 10_000],
            "eur_punto_7d": [50_000, 30_000, 10_000],
            "max_fraccion_valor": 0.05,
            "valor_max": 20_000_000,
            "jornadas_previas": 2,
            "media_previa": 2.0,
        },
        "peso_titularidad": 0.02,
        "peso_lesion": 0.03,
        "baja_reciente": {"peso": 0.0, "dias": 3, "valor_maximo": 8_000_000},
        "max_pct_dia": 0.15,
        "max_pct_7d": 0.5,
        "techo_dist_max": 0.03,
        "suelo_dist_min": 0.05,
        "volatilidad_ref": 0.02,
        "confianza_pocos_datos": 0.5,
    },
}


def features_jugador(**cambios) -> FeaturesJugador:
    """Un delantero con historial normal (10 jornadas, titular fijo); `cambios`
    sobrescribe cualquier campo."""
    base = {
        "jugador_id": 1,
        "nombre": "Delantero",
        "posicion": "DEL",
        "equipo_id": 10,
        "jornadas_equipo": 10,
        "partidos": 10,
        "titularidades": 9,
        "media_jornada": 5.0,
        "media_partido": 5.0,
        "ewma": 5.0,
        "desviacion": 3.0,
        "pct_jugo_ult": 1.0,
        "pct_titular_ult": 0.8,
        "pct_minutos_ult": 0.8,
    }
    return FeaturesJugador(**{**base, **cambios})


def contexto(
    jugadores=(), *, fecha_externa: date | None = date(2026, 10, 18), **cambios
) -> Features:
    """Contexto con medias por posición (DEL 4, desviación 3) y datos externos de
    hoy (CORTE) por defecto."""
    base = {
        "fecha_corte": CORTE,
        "jugadores": {j.jugador_id: j for j in jugadores},
        "medias_posicion": {"DEL": MediaPosicion(4.0, 3.0, 20, 200)},
        "fuerza_rival": {},
        "factor_local": {},
        "fecha_datos_externos": fecha_externa,
    }
    return Features(**{**base, **cambios})


def inicio(k: int) -> datetime:
    return BASE + timedelta(days=7 * (k - 1))


def fin(k: int) -> datetime:
    return inicio(k) + timedelta(days=2)


def pj(k: int, puntos=None, *, jugo_equipo=True, titular=False, lesionado=False):
    """Jornada k de un jugador del equipo 10 (el rival es 20 + k)."""
    return PuntosJornada(
        jornada_id=100 + k,
        numero=k,
        puntos=puntos,
        equipo_jugo=jugo_equipo,
        titular=titular,
        rival_id=20 + k,
        lesionado=lesionado,
        inicio=inicio(k),
        fin=fin(k),
    )


def estadistica(jugador_id: int, k: int, minutos, nota, local, valor_inicio, stats):
    puntos = {1: _PUNTOS_1, 3: {7: (5,)}}[jugador_id].get(k, (None,))[0]
    return EstadisticasJornada(
        jugador_id=jugador_id,
        jornada_id=100 + k,
        partido_id=k,
        equipo_id=10,
        rival_id=20 + k,
        local=local,
        goles_favor=1,
        goles_contra=0,
        puntos=puntos,
        valor_inicio=valor_inicio,
        minutos=minutos,
        nota=nota,
        estadisticas=stats,
    )


def _ficha(jugador_id, nombre, posicion, puntos_jornadas, valores=(), proximo=None):
    return JugadorDetalle(
        jugador_id=jugador_id,
        nombre=nombre,
        posicion=posicion,
        equipo_id=10,
        valor=0,
        valor_anterior=0,
        puntos=0,
        media=0.0,
        estado=None,
        lesion=None,
        dueno_id=None,
        clausula=0,
        historico_valor=tuple(valores),
        puntos_jornadas=tuple(puntos_jornadas),
        proximo_partido=proximo,
    )


def poblar(bd: BaseDatos, *, con_futuro: bool = False) -> None:
    """Rellena la BD. `con_futuro` añade datos posteriores a CORTE que no deben
    cambiar ninguna variable."""
    jornadas_1 = [
        pj(k, p, titular=t, lesionado=les) for k, (p, t, les) in _PUNTOS_1.items()
    ]
    futuras = [pj(k, jugo_equipo=False) for k in range(9, 14)]
    octava = pj(8, 15, titular=True) if con_futuro else pj(8, jugo_equipo=False)
    valores = list(_VALORES_1)
    if con_futuro:
        valores.append((date(2026, 10, 19), 9_000_000))
    proximo = PartidoProximo(108, 10, 28, inicio(8))
    bd.guardar_ficha(
        _ficha(
            1, "Delantero A", "DEL", [*jornadas_1, octava, *futuras], valores, proximo
        ),
        LEIDO,
    )
    jornadas_3 = [
        pj(6),
        pj(7, 5),
        *[pj(k, jugo_equipo=False) for k in (*range(1, 6), *range(8, 14))],
    ]
    bd.guardar_ficha(_ficha(3, "Medio C", "MED", jornadas_3), LEIDO)
    bd.guardar_jugadores(
        [JugadorCatalogo(2, "Portero B", "POR", 11, 1, 1, 0, 0.0, None, None, None)],
        LEIDO,
    )

    for k, (minutos, nota, local, vi, stats) in _STATS_1.items():
        bd.guardar_estadisticas(
            estadistica(1, k, minutos, nota, local, vi, stats), LEIDO
        )
    bd.guardar_estadisticas(estadistica(3, 7, 45, 6.0, True, 1_000_000, {}), LEIDO)
    bd.marcar_sin_estadisticas(1, 2, LEIDO)
    if con_futuro:
        bd.guardar_estadisticas(estadistica(1, 8, 90, 9.9, True, 3_000_000, {}), LEIDO)

    _poblar_externos(bd, con_futuro)


def _poblar_externos(bd: BaseDatos, con_futuro: bool) -> None:
    bd.guardar_mapeo_jugadores(
        FUENTE, {"a": (1, "exacto", 1.0), "c": (3, "exacto", 1.0)}, LEIDO
    )

    def estados(estado, prob=None, vuelta=None):
        return [
            EstadoExterno(FUENTE, "a", "A", "eq", estado, prob, None, None, vuelta),
            EstadoExterno(FUENTE, "x", "X", "eq", "lesion"),  # sin emparejar
        ]

    def alineacion(rol_a, prob_a):
        return [
            AlineacionExterna(FUENTE, "1-a-b", "a", "eq", rol_a, prob_a),
            AlineacionExterna(FUENTE, "1-a-b", "c", "eq", "suplente", 0.2),
            AlineacionExterna(FUENTE, "1-a-b", "x", "eq", "titular", 0.7),
        ]

    antiguo = datetime(2026, 10, 10, 9, tzinfo=UTC)
    ultimo = datetime(2026, 10, 17, 9, tzinfo=UTC)
    tarde = datetime(2026, 10, 19, 8, tzinfo=UTC)
    bd.guardar_estados_externos(estados("lesion"), antiguo)
    bd.guardar_estados_externos(estados("duda", 0.5, "2 semanas"), ultimo)
    bd.guardar_alineaciones_externas(alineacion("suplente", 0.1), antiguo)
    bd.guardar_alineaciones_externas(alineacion("titular", 0.9), ultimo)
    if con_futuro:
        bd.guardar_estados_externos(estados("disponible", 1.0), tarde)
        bd.guardar_alineaciones_externas(alineacion("suplente", 0.3), tarde)


# --- Motor: perfiles, plantillas y situaciones de juguete -------------------------

RIVAL, OTRO, TERCERO = (
    900005,
    900006,
    900007,
)  # managers rivales de las ligas de juguete
PRECIO = precio_punto(CONFIG_MODELOS, 5, None)  # 250.000 € por punto, dinero a 1


def perfil(jid, posicion, ep, valor=6_000_000, delta_7d=0, p=1.0, jornadas=4):
    return PerfilJugador(
        jid, posicion, valor, delta_7d, p, ep - 2, (ep,) * jornadas, valor
    )


def mi_plantilla(delanteros=(6.0, 4.0, 4.0, 1.0)):
    """2 POR, 6 DEF, 6 MED (todos EP 4, 6M: x2) y los delanteros indicados (ids 15+)."""
    posiciones = ["POR"] * 2 + ["DEF"] * 6 + ["MED"] * 6
    jugadores = [perfil(i + 1, pos, 4.0) for i, pos in enumerate(posiciones)]
    jugadores += [perfil(15 + i, "DEL", ep) for i, ep in enumerate(delanteros)]
    return jugadores


def plantilla_chica():
    """16 jugadores: 2 POR, 5 DEF, 5 MED, 4 DEL, con EP y valores distintos."""
    return [
        perfil(1, "POR", 5.0, 4_000_000),
        perfil(2, "POR", 2.0, 3_000_000, delta_7d=-300_000),
        *[perfil(3 + i, "DEF", ep, 5_000_000) for i, ep in enumerate((4, 4, 4, 3, 3))],
        *[perfil(8 + i, "MED", ep, 5_000_000) for i, ep in enumerate((5, 4, 4, 3, 3))],
        perfil(13, "DEL", 7.0, 8_000_000),
        perfil(14, "DEL", 5.0, 6_000_000),
        perfil(15, "DEL", 3.0, 4_000_000, delta_7d=-100_000),
        perfil(16, "DEL", 1.0, 2_000_000),
    ]


def disponibilidad(jid=1, p_disponible=1.0, p_titular=None) -> PrediccionDisponibilidad:
    """Disponibilidad de juguete: `p_titular` (y P(jugar)) por defecto igual a
    `p_disponible`."""
    p_titular = p_disponible if p_titular is None else p_titular
    return PrediccionDisponibilidad(
        jid, p_disponible, p_titular, p_titular, 80, 1.0, ()
    )


def situacion(mis, *, saldo=1_000_000, saldo_futuro=..., **cambios) -> Situacion:
    """Mi situación (manager 99) con la plantilla `mis` (perfiles). El saldo futuro
    es el actual salvo que se indique; `cambios` rellena cualquier otro campo."""
    return Situacion(
        CORTE,
        mi_id=99,
        mis_jugadores=tuple(p.jugador_id for p in mis),
        saldo=saldo,
        saldo_futuro=saldo if saldo_futuro is ... else saldo_futuro,
        **cambios,
    )


def contexto_de(perfiles, *, nombre="J{}", extras=(), **cambios) -> Features:
    """Contexto con un delantero genérico por cada perfil (misma posición e id)."""
    return contexto(
        [
            features_jugador(
                jugador_id=p.jugador_id,
                nombre=nombre.format(p.jugador_id),
                posicion=p.posicion,
            )
            for p in perfiles
        ]
        + list(extras),
        **cambios,
    )


def liga(eventos=(), rivales=None, activos=(RIVAL, OTRO, TERCERO)) -> DatosLiga:
    """Liga con yo (99) y los managers `activos`; `rivales`: manager → jugadores."""
    managers = [{"id": 99, "nombre": "Yo", "es_yo": True}]
    managers += [{"id": m, "nombre": f"M{m}", "es_yo": False} for m in activos]
    return DatosLiga(
        managers=tuple(managers),
        eventos=tuple(eventos),
        jugadores_rivales={m: tuple(js) for m, js in (rivales or {}).items()},
    )


def modelo(distancias=None) -> ModeloRivales:
    """Modelo de rivales neutro; `distancias`: manager → puntos de diferencia."""
    distancias = distancias or {}
    perfiles = {
        m: PerfilRival(m, 0, 1.08, 0.1, 0.0, {}, None, distancias.get(m), 0.0)
        for m in (RIVAL, OTRO, TERCERO)
    }
    return ModeloRivales(perfiles, 1.08, 0.1, 0, 0.0, {RIVAL: "Rival"})


def rec(tipo, accion, importe=None, jid=100) -> Recomendacion:
    """Una recomendación mínima, para probar qué hace cada una sobre el plan."""
    return Recomendacion(tipo, accion, jid, importe, 1.0, 1.0, (), {})


AYER = timedelta(hours=20)  # CORTE − 20 h: ayer en Madrid
HACE_UN_RATO = timedelta(hours=2)  # hoy en Madrid


def clausulazo(eid, comprador, vendedor, antes=AYER, jugador=500):
    """Evento del feed: un clausulazo de `comprador` a `vendedor` hace `antes`."""
    return {
        "evento_id": eid,
        "jugador_id": jugador,
        "fecha": CORTE - antes,
        "tipo": "clausulazo",
        "comprador_id": comprador,
        "vendedor_id": vendedor,
        "precio": 9_000_000,
    }


def puja(importe, jid=100) -> Recomendacion:
    return rec("puja", "pujar", importe, jid)


def plan_de(sit: Situacion, *recomendaciones, config=CONFIG_MODELOS) -> PlanDia:
    """El plan del día de `sit` tras aplicar `recomendaciones` (p. ej. pujas)."""
    return plan_inicial(sit, config).con(recomendaciones)


# --- Motor entero: una mini-liga de 15 jugadores ---------------------------------

CONFIG_MOTOR = {**CONFIG, **CONFIG_MODELOS}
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


def situacion_motor(**cambios) -> Situacion:
    base = {
        "fecha_corte": CORTE,
        "mi_id": 99,
        "mis_jugadores": tuple(range(1, 16)),
        "saldo": 5_000_000,
        "saldo_futuro": 5_000_000,
        "mis_puntos": 100,
        "puntos_lider": 100,
        "distancia_cabeza": 0,  # empatados en cabeza: el punto, × 1,5
        "proxima_jornada": JornadaProxima(108, 8, inicio(8)),
        "datos_leidos_en": CORTE - timedelta(hours=2),
    }
    return Situacion(**{**base, **cambios})


def motor(datos=None, sit=None, config=CONFIG_MOTOR, ayer=None):
    return ejecutar_motor(
        datos or mini_liga(), ayer, sit or situacion_motor(), config, CORTE
    )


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
    return situacion_motor(
        saldo=saldo, saldo_futuro=saldo, mercado=tuple(ofertas), **cambios
    )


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
    return situacion_motor(liga=liga, **cambios)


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


# En los escenarios de cláusulas D5 no sugiere ofertas a rivales: si no, propondría
# ofrecer por el 16 (más barato si el rival acepta) y ya no se probaría el clausulazo.
CONFIG_CLAUSULAS = deepcopy(CONFIG_MOTOR)
CONFIG_CLAUSULAS["ofertas"]["max_sugerencias"] = 0


def con_clausulas(*, eventos=None, hoy_me_clausulan=False, **cambios):
    """Rival 5 con el 16 (floor 3M: cláusula 4,5M, a precio de ganga). Mi 14 tiene
    floor 3M (cláusula 4,5M) pero para mí vale 10M; el resto, floor 6M."""
    eventos = [clausulazo(i, 5, 6, antes=timedelta(days=2 + i)) for i in range(9)]
    if hoy_me_clausulan:
        eventos.append(clausulazo(99, 5, 99, antes=HACE_UN_RATO))
    else:
        eventos.append(clausulazo(99, 5, 99))  # ayer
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
    return situacion_motor(
        liga=liga,
        saldo=30_000_000,
        saldo_futuro=30_000_000,
        mis_clausulas=mis,
        **cambios,
    )


# --- Mercado (D1) ---------------------------------------------------------------


def oferta_mercado(jid, salida=3_000_000, valor=3_000_000, vendedor=None):
    return {
        "jugador_id": jid,
        "precio_salida": salida,
        "valor": valor,
        "vendedor_id": vendedor,
        "fecha_cierre": CORTE + timedelta(hours=10),
    }


def delantero(jid, ep=6.0, valor=3_000_000, **cambios):
    """Un delantero mejor que los míos: entra en el once y puede ser capitán."""
    return perfil(jid, "DEL", ep, valor, **cambios)


def correr_compras(
    ofertas,
    perfiles,
    *,
    saldo=40_000_000,
    saldo_futuro=...,
    mis=None,
    config=CONFIG_MODELOS,
    modelo=None,
    riesgos=None,
):
    mis = mi_plantilla() if mis is None else mis
    sit = situacion(mis, saldo=saldo, saldo_futuro=saldo_futuro, mercado=tuple(ofertas))
    feats = contexto_de(perfiles.values(), nombre="Fichable {}")
    return recomendar_compras(
        sit, perfiles, list(mis), feats, PRECIO, config, plan_inicial(sit, config),
        modelo, riesgos,
    )  # fmt: skip


def casos_de_puntos(jornadas=10, por_jornada=150, fin_ultima=date(2026, 12, 6)):
    """Casos de `backtest_puntos` con una verdad conocida: juega más cuanto más vale
    (P = logística de −1 + log(valor)) y puntúa 3 + 1 × log(valor en M) si juega."""
    import math
    import random

    from core.backtest_puntos import Caso

    azar = random.Random(7)
    casos = []
    for n in range(jornadas):
        dia = fin_ultima - timedelta(days=7 * (jornadas - 1 - n))
        fin = datetime(dia.year, dia.month, dia.day, 21, tzinfo=UTC)
        for i in range(por_jornada):
            log_valor = azar.uniform(-1.5, 3)
            jugo = azar.random() < 1 / (1 + math.exp(1 - log_valor))
            puntos = 3 + log_valor + azar.gauss(0, 1) if jugo else 0.0
            j = features_jugador(
                jugador_id=i,
                valor=round(1e6 * math.exp(log_valor)),
                partidos=0,
                media_partido=None,
                delta_pct_7d=0.0,
                puntos_ultima=0.0,
            )
            casos.append(
                Caso(
                    n,
                    fin - timedelta(days=3),
                    fin,
                    False,
                    False,
                    j,
                    0.5,
                    0.5,
                    2.0,
                    1.0,
                    puntos,
                    jugo,
                    2.0,
                    0.5,
                )
            )
    return casos
