"""Manda una alerta urgente de prueba al chat de Telegram configurado en .env.

Uso: python scripts/probar_telegram.py
No muestra el token ni el id del chat.
"""

import sys
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from core.config import cargar_config  # noqa: E402
from core.notifier import ErrorTelegram, Notifier  # noqa: E402
from logic.mensajes import prueba  # noqa: E402


def main() -> int:
    load_dotenv(RAIZ / ".env")
    notifier = Notifier.desde_entorno(cargar_config())
    if notifier is None:
        print("Falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en el .env")
        return 1
    try:
        notifier.enviar(prueba(), urgente=True)
    except ErrorTelegram as e:
        print(e)
        return 1
    print("Alerta de prueba enviada")
    return 0


if __name__ == "__main__":
    sys.exit(main())
