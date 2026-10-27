import pytest

from core.database import BaseDatos


@pytest.fixture
def bd():
    with BaseDatos(":memory:") as base:
        yield base
