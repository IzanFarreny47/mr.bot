import pytest

from core.database import BaseDatos


@pytest.fixture
def bd():
    with BaseDatos(":memory:") as base:
        yield base


@pytest.fixture(autouse=True)
def _sin_telegram(monkeypatch):
    """Ningún test manda mensajes de verdad aunque el .env tenga Telegram."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)


@pytest.fixture(autouse=True)
def _datos_aparte(monkeypatch, tmp_path):
    """Ningún test escribe en la carpeta de datos de verdad (copias, logs, BD)."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "datos"))
    monkeypatch.delenv("LATIDO_URL", raising=False)  # ningún test avisa de verdad
