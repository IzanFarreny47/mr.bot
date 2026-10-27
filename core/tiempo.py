"""Zona horaria de la liga: los momentos van en UTC; los días son días de Madrid."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")


def dia_madrid(momento: datetime) -> date:
    """Día natural (hora de Madrid) al que pertenece un momento."""
    return momento.astimezone(MADRID).date()
