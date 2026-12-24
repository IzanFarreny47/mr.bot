import logging

import pytest
import requests

from core import latido

URL = "https://vigilante.example/abc-123"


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


def test_sin_configurar_no_llama_a_nadie(monkeypatch, pedidas):
    monkeypatch.delenv(latido.VARIABLE, raising=False)
    assert latido.latir() is False
    monkeypatch.setenv(latido.VARIABLE, "  ")
    assert latido.latir() is False
    assert pedidas == []


def test_late_bien_y_mal(monkeypatch, pedidas):
    monkeypatch.setenv(latido.VARIABLE, URL + "/")
    assert latido.latir() and latido.latir(bien=False)
    assert pedidas == [URL, URL + "/fail"]


def test_solo_https(monkeypatch, pedidas):
    monkeypatch.setenv(latido.VARIABLE, "http://vigilante.example/abc")
    assert latido.latir() is False and pedidas == []


def test_un_fallo_no_lanza_ni_ensena_la_direccion(monkeypatch, caplog):
    def get(url, timeout):
        raise requests.ConnectionError(f"no llega a {url}")

    monkeypatch.setattr(latido.requests, "get", get)
    monkeypatch.setenv(latido.VARIABLE, URL)
    with caplog.at_level(logging.DEBUG):
        assert latido.latir() is False
    assert "ConnectionError" in caplog.text and "abc-123" not in caplog.text
