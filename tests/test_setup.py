import os
import shutil
from pathlib import Path

import pytest
import yaml

from core.paths import RAIZ
from core.setup import actualizar_env, asistente, diferencias, leer_env

TOKEN_MISTER = "eyJ-secreto-mister"
TOKEN_TG = "123456:" + "A" * 35


class Consola:
    """Entrada/salida falsas: respuestas por fragmento del texto de la pregunta."""

    def __init__(self, respuestas=None, secretos=None, cancelar_en=None):
        self.respuestas = {k: list(v) for k, v in (respuestas or {}).items()}
        self.secretos = list(secretos or [TOKEN_MISTER, TOKEN_TG])
        self.cancelar_en = cancelar_en
        self.lineas: list[str] = []
        self.preguntas: list[str] = []

    def entrada(self, texto):
        self.preguntas.append(texto)
        if self.cancelar_en and self.cancelar_en in texto:
            raise KeyboardInterrupt
        for fragmento, cola in self.respuestas.items():
            if fragmento in texto and cola:
                return cola.pop(0)
        return ""

    def secreto(self, texto):
        return self.secretos.pop(0)

    def salida(self, texto):
        self.lineas.append(texto)


@pytest.fixture
def raiz(tmp_path: Path) -> Path:
    for nombre in ("config.example.yaml", ".env.example"):
        shutil.copy(RAIZ / nombre, tmp_path / nombre)
    return tmp_path


def ejecutar(raiz, consola, activos=5, chat=None):
    chat = {"id": 777, "first_name": "Ana"} if chat is None else chat
    return asistente(
        entrada=consola.entrada,
        secreto=consola.secreto,
        salida=consola.salida,
        raiz=raiz,
        probar_mister=lambda token, config: activos,
        chat_telegram=lambda token: chat,
    )


def test_todo_enter_escribe_secretos_y_solo_diferencias(raiz):
    consola = Consola()
    assert ejecutar(raiz, consola, activos=5) == 0
    env = leer_env((raiz / ".env").read_text(encoding="utf-8"))
    if os.name == "posix":  # lleva los tokens: solo para su dueño
        assert (raiz / ".env").stat().st_mode & 0o777 == 0o600
    assert env["MISTER_REFRESH_TOKEN"] == TOKEN_MISTER
    assert env["TELEGRAM_BOT_TOKEN"] == TOKEN_TG
    assert env["TELEGRAM_CHAT_ID"] == "777"
    texto = (raiz / "config.yaml").read_text(encoding="utf-8")
    assert texto.startswith("# Solo contiene lo que difiere")
    assert yaml.safe_load(texto) == {"liga": {"managers": 5}}


def test_sin_cambios_config_vacio(raiz):
    assert ejecutar(raiz, Consola(), activos=8) == 0
    texto = (raiz / "config.yaml").read_text(encoding="utf-8")
    assert not yaml.safe_load(texto)


def test_conserva_otras_lineas_del_env_y_el_token_guardado(raiz):
    (raiz / ".env").write_text(
        "# mi nota\nOTRA=1\nMISTER_REFRESH_TOKEN=viejo\n", encoding="utf-8"
    )
    consola = Consola(secretos=["", ""])  # Enter: mantener el de Mister
    assert ejecutar(raiz, consola) == 0
    texto = (raiz / ".env").read_text(encoding="utf-8")
    assert "# mi nota\nOTRA=1\n" in texto
    assert leer_env(texto)["MISTER_REFRESH_TOKEN"] == "viejo"


def test_conserva_claves_del_config_existente(raiz):
    (raiz / "config.yaml").write_text(
        "mercado:\n  paso_puja: 20000\n", encoding="utf-8"
    )
    assert ejecutar(raiz, Consola(), activos=8) == 0
    propia = yaml.safe_load((raiz / "config.yaml").read_text(encoding="utf-8"))
    assert propia == {"mercado": {"paso_puja": 20000}}


def test_ctrl_c_no_escribe_nada(raiz):
    consola = Consola(cancelar_en="Jugadores máximos")
    assert ejecutar(raiz, consola) == 1
    assert not (raiz / ".env").exists()
    assert not (raiz / "config.yaml").exists()
    assert any("Cancelado" in linea for linea in consola.lineas)


def test_eof_cancela(raiz):
    def entrada(texto):
        raise EOFError

    codigo = asistente(
        entrada=entrada,
        secreto=lambda t: "",
        salida=lambda t: None,
        raiz=raiz,
        probar_mister=lambda t, c: 8,
        chat_telegram=lambda t: None,
    )
    assert codigo == 1
    assert not (raiz / ".env").exists()


def test_numero_malo_vuelve_a_preguntar(raiz):
    consola = Consola(respuestas={"Jugadores máximos": ["abc", "-3", "30"]})
    assert ejecutar(raiz, consola, activos=8) == 0
    propia = yaml.safe_load((raiz / "config.yaml").read_text(encoding="utf-8"))
    assert propia == {"liga": {"plantilla_max": 30}}
    assert sum("Jugadores máximos" in p for p in consola.preguntas) == 3


def test_listas_y_bool(raiz):
    consola = Consola(
        respuestas={
            "Formaciones": ["4-4-2, 4-3-3"],
            "Saldo negativo": ["n"],
            "Horas de los mercados": ["25:00", "06:00, 18:00"],
        }
    )
    assert ejecutar(raiz, consola, activos=8) == 0
    propia = yaml.safe_load((raiz / "config.yaml").read_text(encoding="utf-8"))
    assert propia == {
        "liga": {
            "formaciones": ["4-4-2", "4-3-3"],
            "saldo_negativo_sin_puntos": False,
        },
        "horarios": {"mercados": ["06:00", "18:00"]},
    }


def test_capitan_cambiado(raiz):
    consola = Consola(
        respuestas={
            "Cambiar los tramos": ["s"],
            "Tramo 1: multiplicador": ["2,5"],
        }
    )
    assert ejecutar(raiz, consola, activos=8) == 0
    propia = yaml.safe_load((raiz / "config.yaml").read_text(encoding="utf-8"))
    assert propia["liga"]["capitan"][0] == {"valor_max": 5000000, "mult": 2.5}
    assert propia["liga"]["capitan"][2] == {"valor_max": None, "mult": 1.5}


def test_token_telegram_invalido_se_repite(raiz):
    consola = Consola(secretos=[TOKEN_MISTER, "malo", TOKEN_TG])
    assert ejecutar(raiz, consola) == 0
    env = leer_env((raiz / ".env").read_text(encoding="utf-8"))
    assert env["TELEGRAM_BOT_TOKEN"] == TOKEN_TG


def test_mister_falla_y_no_se_continua(raiz):
    consola = Consola(respuestas={"Continuar igualmente": ["n"]})
    assert ejecutar(raiz, consola, activos=None) == 1
    assert not (raiz / ".env").exists()


def test_los_secretos_no_salen_por_pantalla(raiz):
    consola = Consola()
    ejecutar(raiz, consola)
    todo = "\n".join(consola.lineas + consola.preguntas)
    assert TOKEN_MISTER not in todo
    assert TOKEN_TG not in todo
    assert "777" not in todo


def test_error_de_prueba_solo_muestra_la_clase(raiz):
    def falla(token, config):
        raise RuntimeError(f"fallo con {token}")

    consola = Consola(respuestas={"Continuar igualmente": ["s"]})
    codigo = asistente(
        entrada=consola.entrada,
        secreto=consola.secreto,
        salida=consola.salida,
        raiz=raiz,
        probar_mister=falla,
        chat_telegram=lambda t: {"id": 1},
    )
    assert codigo == 0
    todo = "\n".join(consola.lineas)
    assert "RuntimeError" in todo
    assert TOKEN_MISTER not in todo


def test_diferencias():
    base = {"a": 1, "b": {"c": 2, "d": 3}, "l": [1, 2]}
    propia = {"a": 1, "b": {"c": 2, "d": 4}, "l": [1], "nuevo": 5}
    assert diferencias(base, propia) == {"b": {"d": 4}, "l": [1], "nuevo": 5}


def test_actualizar_env():
    texto = "# c\nA=1\nB=2\n"
    nuevo = actualizar_env(texto, {"B": "9", "C": "x"})
    assert nuevo == "# c\nA=1\nB=9\nC=x\n"


def test_fin_ciclo_acepta_una_jornada_o_ninguna():
    from core.setup import a_jornada_o_ninguna

    assert a_jornada_o_ninguna("15") == 15
    assert a_jornada_o_ninguna("ninguna") is None
    assert a_jornada_o_ninguna("-") is None
    with pytest.raises(ValueError):
        a_jornada_o_ninguna("0")


def test_explica_como_conseguir_los_tokens_y_que_viene_despues(raiz):
    consola = Consola()
    assert ejecutar(raiz, consola) == 0
    texto = "\n".join(consola.lineas)
    for clave in ("refresh-token", "F12", "@BotFather", "/newbot"):
        assert clave in texto
    siguiente = texto.split("Siguientes pasos")[1]
    for orden in ("backfill", "servicio", "escuchar", "/start"):
        assert orden in siguiente
