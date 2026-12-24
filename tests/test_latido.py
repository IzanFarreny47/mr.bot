import logging
from types import SimpleNamespace

import pytest
import requests

from core import latido
from core.notifier import ErrorTelegram, Notifier

URL = "https://vigilante.example/abc-123"
BIEN = SimpleNamespace(responde=lambda: True)
SIN_TELEGRAM = SimpleNamespace(responde=lambda: False)


@pytest.fixture
def pedidas(monkeypatch):
    urls = []

    def get(url, timeout):
        urls.append(url)
        r = requests.Response()
        r.status_code = 200
        return r

    monkeypatch.setattr(latido.requests, "get", get)
    return urls


@pytest.mark.parametrize("url", [None, "  ", "http://vigilante.example/abc"])
def test_sin_una_direccion_https_no_llama_a_nadie(monkeypatch, pedidas, url):
    if url is not None:
        monkeypatch.setenv(latido.VARIABLE, url)
    assert latido.latir(BIEN) is False and pedidas == []


def test_late_solo_si_telegram_contesta(monkeypatch, pedidas):
    monkeypatch.setenv(latido.VARIABLE, URL)
    assert latido.latir(SIN_TELEGRAM) is False and pedidas == []
    assert latido.latir(BIEN) and pedidas == [URL]


def test_un_fallo_no_lanza_ni_ensena_la_direccion(monkeypatch, caplog):
    def get(url, timeout):
        raise requests.ConnectionError(f"no llega a {url}")

    monkeypatch.setattr(latido.requests, "get", get)
    monkeypatch.setenv(latido.VARIABLE, URL)
    with caplog.at_level(logging.DEBUG):
        assert latido.latir(BIEN) is False
    assert "ConnectionError" in caplog.text and "abc-123" not in caplog.text


def test_responde_pregunta_por_el_chat(monkeypatch):
    n = Notifier("1:x", "42")
    pedido = []
    monkeypatch.setattr(n, "llamar", lambda metodo, datos: pedido.append(metodo))
    assert n.responde() and pedido == ["getChat"]

    def falla(metodo, datos):
        raise ErrorTelegram("token revocado")

    monkeypatch.setattr(n, "llamar", falla)
    assert n.responde() is False
