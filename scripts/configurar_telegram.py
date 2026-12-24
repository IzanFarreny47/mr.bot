"""Guarda en .env el chat de Telegram al que el bot mandará los avisos.

Antes: crea el bot con @BotFather, pon su token en TELEGRAM_BOT_TOKEN (.env) y
mándale un mensaje cualquiera ("hola") desde tu Telegram.
Uso: python scripts/configurar_telegram.py
No muestra el token ni el id del chat: solo escribe TELEGRAM_CHAT_ID en .env.
"""

import os
import re
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from core.paths import solo_mio  # noqa: E402

ENV = RAIZ / ".env"
API = "https://api.telegram.org/bot{token}/{metodo}"


def _ultimo_chat_privado(token: str) -> dict | None:
    # Los errores de requests llevan la URL, y la URL el token: no se muestran.
    try:
        r = requests.get(API.format(token=token, metodo="getUpdates"), timeout=20)
    except requests.RequestException as e:
        raise SystemExit(f"Sin conexión con Telegram ({type(e).__name__})") from None
    if r.status_code == 401:
        raise SystemExit("Telegram no reconoce el token: revisa TELEGRAM_BOT_TOKEN")
    if r.status_code != 200:
        raise SystemExit(f"Telegram responde HTTP {r.status_code}")
    chats = [
        u["message"]["chat"]
        for u in r.json().get("result", [])
        if "message" in u and u["message"]["chat"].get("type") == "private"
    ]
    return chats[-1] if chats else None


def _guardar(chat_id: int) -> None:
    texto = ENV.read_text(encoding="utf-8")
    linea = f"TELEGRAM_CHAT_ID={chat_id}"
    if re.search(r"(?m)^TELEGRAM_CHAT_ID=.*$", texto):
        texto = re.sub(r"(?m)^TELEGRAM_CHAT_ID=.*$", linea, texto)
    else:
        texto = texto.rstrip("\n") + "\n" + linea + "\n"
    ENV.write_text(texto, encoding="utf-8")
    solo_mio(ENV)  # lleva los tokens


def main() -> int:
    load_dotenv(ENV)
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not re.fullmatch(r"\d+:[\w-]{30,}", token):
        print("Falta TELEGRAM_BOT_TOKEN en .env (o no parece un token de BotFather)")
        return 1
    chat = _ultimo_chat_privado(token)
    if chat is None:
        print("Tu bot aún no tiene mensajes: escríbele 'hola' en Telegram y repite")
        return 1
    _guardar(int(chat["id"]))
    nombre = chat.get("first_name") or "tu chat"
    print(f"Chat de {nombre} guardado en .env (TELEGRAM_CHAT_ID)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
