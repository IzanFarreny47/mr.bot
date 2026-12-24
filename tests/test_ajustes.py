from datetime import UTC, datetime

import pytest

from core import ajustes
from core.config import cargar_config

AHORA = datetime(2026, 11, 7, 12, tzinfo=UTC)


def test_guardar_un_ajuste_incluso_vacio(tmp_path):
    ruta = tmp_path / "ajustes.yaml"
    ajustes.guardar(("mercado", "reserva_minima"), 2_000_000, ruta)
    ajustes.guardar(("notificaciones", "max_pujas"), 8, ruta)
    assert ajustes.leer(ruta) == {
        "mercado": {"reserva_minima": 2_000_000},
        "notificaciones": {"max_pujas": 8},
    }
    # Vacío también se guarda: gana a config.yaml (fin_ciclo: null = la temporada).
    ajustes.guardar(("liga", "fin_ciclo"), None, ruta)
    assert ajustes.leer(ruta)["liga"] == {"fin_ciclo": None}


def test_los_ajustes_van_encima_de_la_config():
    ajustes.guardar(("notificaciones", "max_pujas"), 13)  # en DATA_DIR (de los tests)
    assert cargar_config()["notificaciones"]["max_pujas"] == 13


@pytest.mark.parametrize(
    ("texto", "hora"), [("8", "08:00"), ("08:30", "08:30"), ("7.15", "07:15")]
)
def test_horas(texto, hora):
    assert ajustes.a_hora(texto) == hora


def test_franjas_y_jornadas():
    assert ajustes.a_franja("23:00-07:30") == ["23:00", "07:30"]
    assert ajustes.a_franja("0 a 8") == ["00:00", "08:00"]
    with pytest.raises(ValueError):
        ajustes.a_hora("25:00")
    assert ajustes.a_jornada("15", 38) == 15
    assert ajustes.a_jornada("ninguna", 38) is None
    with pytest.raises(ValueError):
        ajustes.a_jornada("39", 38)
    assert ajustes.a_euros_o_cero("0") == 0


def test_silenciar():
    hasta = ajustes.silenciar("2h", AHORA)
    config = {"notificaciones": {"silenciar_hasta": hasta}}
    assert ajustes.silenciado_hasta(config, AHORA) == "hasta el 07/11 15:00"
    despues = datetime(2026, 11, 7, 15, tzinfo=UTC)
    assert ajustes.silenciado_hasta(config, despues) is None
    siempre = {"notificaciones": {"silenciar_hasta": ajustes.SIEMPRE}}
    assert ajustes.silenciado_hasta(siempre, AHORA) == "hasta que lo quites"
    assert ajustes.silenciar("quitar", AHORA) is None


def test_un_ajustes_yaml_roto_no_tumba_nada(tmp_path):
    ruta = tmp_path / "ajustes.yaml"
    ruta.write_text("esto: [no se cierra", encoding="utf-8")
    assert ajustes.leer(ruta) == {}
    ruta.write_text("- una lista", encoding="utf-8")
    assert ajustes.leer(ruta) == {}


def test_silencio_con_valores_raros():
    # YAML convierte una fecha sin comillas en datetime; sin zona cuenta como UTC.
    assert ajustes.silenciado(datetime(2026, 11, 7, 13), AHORA)  # noqa: DTZ001
    assert ajustes.silenciado("2026-11-07T13:00", AHORA)
    assert not ajustes.silenciado("mañana", AHORA)  # no se entiende: sin silenciar
    assert ajustes.silenciado(ajustes.SIEMPRE, AHORA)


def test_cero_no_es_un_importe_para_vender():
    with pytest.raises(ValueError):
        ajustes.a_euros("0M")


def test_una_calibracion_del_menu_sin_un_peso_nuevo_lo_deja_a_cero():
    """Sus pesos se ajustaron sin él: con el de serie, las estrellas valdrían de más."""
    serie = {"log_valor": 0.41, "millon_caro": 0.43, "DEF": 0.03}
    config = {
        "puntos_esperados": {"calibrado_hasta": "2026-11-23", "previa_precio": serie}
    }
    menu = {
        "puntos_esperados": {
            "calibrado_hasta": "2026-12-14",
            "previa_precio": {"log_valor": 0.58, "DEF": 0.1},
        }
    }
    limpio = ajustes.sin_modelos_viejos(config, menu)["puntos_esperados"]
    assert limpio["previa_precio"] == {
        "log_valor": 0.58,
        "millon_caro": 0.0,
        "DEF": 0.1,
    }
    viejo = {
        "puntos_esperados": {
            **menu["puntos_esperados"],
            "calibrado_hasta": "2026-11-01",
        }
    }
    assert ajustes.sin_modelos_viejos(config, viejo)["puntos_esperados"] == {}
