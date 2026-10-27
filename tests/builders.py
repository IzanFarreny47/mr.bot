"""Datos de juguete para los tests del motor: una mini-liga con tres jugadores.

- Jugador 1 (DEL, equipo 10): 7 jornadas jugadas (salvo la 2, lesionado), con
  estadísticas y valor diario.
- Jugador 2 (POR, equipo 11): solo existe, sin ningún dato.
- Jugador 3 (MED, equipo 10): llegó tarde, 2 jornadas del equipo y 1 partido.
Jornada k: id 100 + k, empieza el 1-sep + 7·(k-1) días y dura dos días.
"""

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
from logic.features import Features, FeaturesJugador, MediaPosicion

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
        "estadisticas": ["keyPass", "saves"],
    },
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
    "descuento_jornadas": 0.85,
    "liga": {
        "dinero_por_punto": 100_000,
        "proteccion_clausula_dias": 1,
        "clausulazos_recibidos_max_dia": 1,
        "clausulazos_hechos_max_dia": 3,
        "clausula_multiplicadores": [1.5, 2.0, 2.5, 3.0, 3.5, 4.0],
        "clausula_coste_paso": 0.2,
        "clausula_minima": 1_000_000,
        "jornadas_temporada": 38,
        "reinicio_jornada": 16,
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
        "umbral_bajada": 0.03,
        "umbral_titularidad": 0.4,
        "umbral_ep_prescindible": 0.5,
        "max_ventas_plan": 4,
        "candidatos_plan": 12,
    },
    "saldo": {"mercados_aviso": 1},
    "ofertas": {
        "umbral_aceptar": 0,
        "factor_trueque": 0.9,
        "factor_rival_directo": 0.3,
        "prima_minima": 0.10,
        "umbral_sugerir": 1_000_000,
        "max_sugerencias": 3,
    },
    "horarios": {"mercados": ["05:00", "17:00"]},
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
        "peso_necesidad": 0.6,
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
        "minutos_titular": 82,
        "minutos_suplente": 22,
        "confianza_sin_fuente": 0.7,
        "dias_validez_fuente": 2,
        "jornadas_confianza_plena": 5,
        "confianza_minima": 0.2,
    },
    "puntos_esperados": {
        "prior_partidos": 5,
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
        "peso_ayer": 0.5,
        "peso_media_3d": 0.3,
        "peso_sorpresa": 0.002,
        "peso_titularidad": 0.02,
        "peso_lesion": 0.03,
        "dias_efecto_jornada": 3,
        "decae_efecto_jornada": 0.6,
        "amortiguacion": 0.85,
        "max_pct_dia": 0.15,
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
