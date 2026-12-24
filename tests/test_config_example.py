from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]


def test_config_example_es_yaml_valido_con_las_secciones_del_plan():
    config = yaml.safe_load((RAIZ / "config.example.yaml").read_text(encoding="utf-8"))

    secciones = {
        "perfil",
        "api",
        "backfill",
        "recogida",
        "fuentes",
        "liga",
        "venta",
        "saldo",
        "ofertas",
        "horizonte_jornadas",
        "descuento_jornadas",
        "ewma_alpha",
        "features",
        "precio_punto",
        "alineacion",
        "reglas",
        "riesgo",
        "mercado",
        "rivales",
        "tendencia_umbrales_pct_dia",
        "disponibilidad",
        "puntos_esperados",
        "tendencia_valor",
        "clausulas",
        "horarios",
        "notificaciones",
    }
    assert secciones <= config.keys()
    assert config["liga"]["capitan"][-1] == {"valor_max": None, "mult": 1.5}
    assert config["liga"]["jornadas_temporada"] == 38
    assert config["precio_punto"].keys() == {
        "valor_competitivo",
        "rampa_jornadas",
        "valor_dinero_final",
        "multiplicador_si_cerca_lider",
        "distancia_cerca_lider",
    }
    assert config["alineacion"].keys() == {"capitan_min_p_juega", "alternativas"}
    assert config["reglas"].keys() == {"horas_max_datos"}
    assert (
        config["precio_punto"]["valor_competitivo"] + config["liga"]["dinero_por_punto"]
        == 250_000
    )


def test_config_example_tiene_los_parametros_de_mercado_de_d1():
    config = yaml.safe_load((RAIZ / "config.example.yaml").read_text(encoding="utf-8"))
    assert config["mercado"].keys() >= {
        "margen_seguridad",
        "reserva_minima",
        "max_exposicion_jugador",
        "sobrepago_rival_por_defecto",
        "top_n_informe",
        "dispersion_pujas_rivales",
        "p_sin_pujas",
        "paso_puja",
        "umbral_compra_clara",
        "umbral_interesante",
        "umbral_confianza",
        "recorte_confianza",
        "umbral_ep_puntuar",
        "umbral_revalorizacion",
        "umbral_titular_vuelta",
        "margen_calendario",
    }


def test_config_example_tiene_los_parametros_de_d2_y_d6():
    config = yaml.safe_load((RAIZ / "config.example.yaml").read_text(encoding="utf-8"))
    assert config["venta"].keys() == {
        "liquidez_permanente",
        "factor_precio_juego",
        "umbral_venta",
        "factor_bajada",
        "umbral_bajada",
        "umbral_titularidad",
        "umbral_ep_prescindible",
        "max_ventas_plan",
        "candidatos_plan",
    }
    assert config["saldo"].keys() == {"mercados_alarma", "mercados_aviso"}


def test_config_example_tiene_los_parametros_de_d5():
    config = yaml.safe_load((RAIZ / "config.example.yaml").read_text(encoding="utf-8"))
    assert config["ofertas"] == {
        "umbral_aceptar": 0,
        "factor_trueque": 0.9,
        "factor_rival_directo": 0.3,
        "prima_minima": 0.10,
        "umbral_sugerir": 1_000_000,
        "max_sugerencias": 3,
    }


def test_config_example_tiene_los_parametros_de_m4_y_d4():
    config = yaml.safe_load((RAIZ / "config.example.yaml").read_text(encoding="utf-8"))
    assert config["riesgo"].keys() == {
        "lambda",
        "pesos",
        "volatilidad_ref",
        "extra_techo",
    }
    assert config["riesgo"]["pesos"].keys() == {
        "lesion",
        "rol",
        "valor",
        "clausula",
        "salida",
    }
    assert config["clausulas"].keys() == {
        "umbral_beneficio_ataque",
        "bonus_rival_directo",
        "dias_historial",
        "factor_valor_rival",
        "pendiente_atractivo",
        "dias_horizonte",
        "pasos_blindaje_tras_robo",
        "horizonte_ataque",
        "umbral_beneficio_defensa",
        "prior_dias",
        "multiplicador_rival_directo",
    }
    assert config["liga"].keys() >= {
        "proteccion_clausula_dias",
        "clausulas_bloqueo_horas",
        "clausulazos_recibidos_max_dia",
        "clausulazos_hechos_max_dia",
        "clausula_multiplicadores",
        "clausula_coste_paso",
        "clausula_minima",
    }


def test_config_example_tiene_los_parametros_de_m5():
    config = yaml.safe_load((RAIZ / "config.example.yaml").read_text(encoding="utf-8"))
    assert config["rivales"].keys() == {
        "prior_compras",
        "franjas_valor",
        "dias_actividad",
        "necesidad_base",
        "q_base",
        "calibrado_hasta",
        "q_max",
        "umbral_masa",
        "masa_previa",
        "margen_masa",
        "peso_necesidad",
        "peso_tendencia",
        "tendencia_max",
        "suavizado_actividad",
        "distancia_rival_directo",
        "factor_defensivo",
    }


def test_las_calibraciones_de_config_example_cuadran_con_el_codigo():
    """Unos pesos por franja (uno más que límites) y con todas las variables."""
    from logic.availability import VARIABLES_CORRECCION
    from logic.market_trend import VARIABLES

    config = yaml.safe_load((RAIZ / "config.example.yaml").read_text(encoding="utf-8"))
    m3 = config["tendencia_valor"]
    for h in (1, 7):
        assert len(m3[f"pesos_{h}d"]) == len(m3["franjas_valor"]) + 1
        assert all(w.keys() == {*VARIABLES, "constante"} for w in m3[f"pesos_{h}d"])
    m1 = config["disponibilidad"]["correccion"]
    assert m1.keys() == {"con_fuente", "sin_fuente"}
    assert all(w.keys() == {*VARIABLES_CORRECCION, "constante"} for w in m1.values())
    rivales = config["rivales"]
    assert len(rivales["q_base"]) == len(rivales["franjas_valor"]) + 1
