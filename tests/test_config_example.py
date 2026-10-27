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
        "horizonte_jornadas",
        "descuento_jornadas",
        "ewma_alpha",
        "features",
        "precio_punto",
        "riesgo",
        "mercado",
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
