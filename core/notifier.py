"""Envío de mensajes por Telegram (Bot API con `requests`): troceado, silencio nocturno
y avisos sin repetir. No sabe nada del motor: recibe textos ya hechos, en el HTML de
Telegram (`logic/mensajes.py`)."""

from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import requests

from core.tiempo import MADRID

if TYPE_CHECKING:
    from core.database import BaseDatos

log = logging.getLogger(__name__)

LIMITE = 4096  # caracteres por mensaje que admite Telegram
_URL = "https://api.telegram.org/bot{token}/{metodo}"


class ErrorTelegram(Exception):
    """Telegram no ha aceptado el mensaje. Nunca lleva el token en el texto.
    `enviados`: trozos del mismo texto que sí llegaron antes del fallo."""

    enviados: int = 0


@dataclass(frozen=True, slots=True)
class Aviso:
    """Un aviso que no se repite: se manda solo si su `firma` (lo que lo motiva)
    cambia desde el último envío de su `clave`. Sin firma, la situación ya no se da
    y se olvida el envío anterior: si vuelve, se avisa otra vez."""

    clave: str
    texto: str = ""
    firma: Any = None
    urgente: bool = True
    # La firma es una lista de cosas (jugadores en riesgo, bajas): solo es nuevo si
    # entra alguna; que salga una no hace sonar nada.
    por_elementos: bool = False


def _bloques(texto: str) -> list[str]:
    """Las líneas de `texto`, con cada <blockquote>...</blockquote> de varias líneas
    unido en un solo bloque."""
    bloques: list[str] = []
    abierto: list[str] | None = None
    for linea in texto.split("\n"):
        if abierto is not None:
            abierto.append(linea)
            if "</blockquote>" in linea:
                bloques.append("\n".join(abierto))
                abierto = None
        elif "<blockquote" in linea and "</blockquote>" not in linea:
            abierto = [linea]
        else:
            bloques.append(linea)
    if abierto is not None:
        bloques += abierto
    return bloques


def _partir_plegable(bloque: str, limite: int) -> list[str]:
    """Un <blockquote> más largo que `limite`, en varios que caben, por líneas y
    cerrado cada uno."""
    apertura = bloque[: bloque.index(">") + 1]
    cierre = "</blockquote>"
    interior = bloque[len(apertura) : -len(cierre)].split("\n")
    sitio = limite - len(apertura) - len(cierre)
    partes: list[list[str]] = [[]]
    for linea in interior:
        if partes[-1] and len("\n".join([*partes[-1], linea])) > sitio:
            partes.append([])
        partes[-1].append(linea)
    return [apertura + "\n".join(p) + cierre for p in partes]


def trocear(texto: str, limite: int = LIMITE) -> list[str]:
    """Parte `texto` en trozos de `limite` caracteres como mucho, por líneas, para no
    cortar una etiqueta HTML: las plantillas cierran cada etiqueta en la línea en que
    la abren, salvo los <blockquote>, que van enteros en un trozo (y si no caben, en
    varios bloques cerrados). Solo una línea que no cabe sola se corta por la mitad."""
    trozos: list[str] = []
    actual = ""
    bloques = [
        parte
        for bloque in _bloques(texto)
        for parte in (
            _partir_plegable(bloque, limite)
            if len(bloque) > limite and bloque.startswith("<blockquote")
            else [bloque]
        )
    ]
    for bloque in bloques:
        while len(bloque) > limite:
            if actual:
                trozos.append(actual)
                actual = ""
            trozos.append(bloque[:limite])
            bloque = bloque[limite:]
        candidato = f"{actual}\n{bloque}" if actual else bloque
        if len(candidato) > limite:
            trozos.append(actual)
            candidato = bloque
        actual = candidato
    if actual.strip():
        trozos.append(actual)
    return trozos


def en_silencio(momento: datetime, ventana: list[str] | tuple[str, str]) -> bool:
    """Si `momento` (con zona) cae en la ventana ["HH:MM", "HH:MM"] de Madrid. La
    ventana puede cruzar la medianoche (["23:00", "08:00"])."""
    hora = momento.astimezone(MADRID).strftime("%H:%M")
    inicio, fin = ventana
    if inicio <= fin:
        return inicio <= hora < fin
    return hora >= inicio or hora < fin


def _escrita(firma: Any) -> str:
    """La firma como se guarda: legible, para poder decir qué ha cambiado."""
    return json.dumps(firma, sort_keys=True, ensure_ascii=False, default=str)


def _hash(texto: str) -> str:
    """Como se guardaban las firmas hasta diciembre de 2026."""
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def anterior(bd: BaseDatos, clave: str) -> Any:
    """La firma del último aviso de esa clave, o None si no hay (o es de las antiguas,
    que no se pueden leer)."""
    texto = bd.firma_aviso(clave)
    if texto is None or re.fullmatch(r"[0-9a-f]{64}", texto):
        return None
    try:
        return json.loads(texto)
    except ValueError:
        return None


def elementos_nuevos(bd: BaseDatos, aviso: Aviso) -> list:
    """De un aviso `por_elementos`, los que no estaban la última vez."""
    antes = anterior(bd, aviso.clave) or []
    ahora = json.loads(_escrita(aviso.firma)) or []
    return [x for x in ahora if x not in antes]


def dar_por_avisado(bd: BaseDatos, aviso: Aviso, momento: datetime) -> None:
    """Anota `aviso` como enviado sin mandarlo (sin un Notifier: p. ej. desde una
    orden que no tiene Telegram)."""
    bd.guardar_aviso(aviso.clave, _escrita(aviso.firma), momento)


_SIN_FORMATO = "can't parse entities"  # así lo dice la Bot API


class Notifier:
    """Manda mensajes al chat de `TELEGRAM_CHAT_ID`. Los urgentes suenan siempre; los
    informes, en la ventana de silencio nocturno, llegan sin sonido."""

    def __init__(
        self,
        token: str,
        chat_id: str,
        silencio: list[str] | tuple[str, str] = ("00:00", "08:00"),
        *,
        pausa_s: float = 1.0,
        sesion: requests.Session | None = None,
        dormir: Callable[[float], None] = time.sleep,
        ahora: Callable[[], datetime] = lambda: datetime.now(UTC),
        silenciar_hasta: str | None = None,
    ) -> None:
        self._silenciar_hasta = silenciar_hasta  # ⚙️ Ajustes: todo sin sonido
        self._token = token
        self._chat_id = chat_id
        self._silencio = silencio
        self._pausa_s = pausa_s  # Telegram admite ~1 mensaje por segundo en un chat
        self._sesion = sesion or requests.Session()
        self._dormir = dormir
        self._ahora = ahora
        self._enviados = 0

    @classmethod
    def desde_entorno(cls, config: dict, **kwargs: Any) -> Notifier | None:
        """Con TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID en el entorno (.env); si falta
        alguno, None: el bot funciona igual, sin mandar nada."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        if not token or not chat_id:
            return None
        silencio = config["notificaciones"]["silencio_nocturno"]
        silenciar = config["notificaciones"].get("silenciar_hasta")
        return cls(token, chat_id, silencio, silenciar_hasta=silenciar, **kwargs)

    def enviar(
        self, texto: str, *, urgente: bool = False, sin_sonido: bool = False
    ) -> int:
        """Manda `texto` (HTML de Telegram) troceado si hace falta. Devuelve cuántos
        mensajes ha mandado. `sin_sonido`: a cualquier hora."""
        sin_sonido = (
            sin_sonido
            or self.silenciado()
            or (not urgente and en_silencio(self._ahora(), self._silencio))
        )
        trozos = trocear(texto)
        for i, trozo in enumerate(trozos):
            if self._enviados:
                self._dormir(self._pausa_s)
            try:
                self._post(trozo, sin_sonido)
            except ErrorTelegram as e:
                e.enviados = i
                raise
            self._enviados += 1
        return len(trozos)

    def avisar(self, bd: BaseDatos, aviso: Aviso) -> bool:
        """Manda `aviso` si ha cambiado desde la última vez; devuelve si lo ha hecho."""
        if aviso.firma is None:
            self.anotar(bd, aviso)  # ya no se da: se olvida
            return False
        if not self.es_nuevo(bd, aviso):
            log.info("Aviso %s sin cambios: no se repite", aviso.clave)
            return False
        self.enviar(aviso.texto, urgente=aviso.urgente)
        self.anotar(bd, aviso)
        return True

    @staticmethod
    def es_nuevo(bd: BaseDatos, aviso: Aviso) -> bool:
        """Si la situación del aviso se da y no se ha avisado ya de ella."""
        if aviso.firma is None:
            return False
        guardada, ahora = bd.firma_aviso(aviso.clave), _escrita(aviso.firma)
        if guardada in (ahora, _hash(ahora)):
            return False
        return not aviso.por_elementos or bool(elementos_nuevos(bd, aviso))

    def silenciado(self) -> bool:
        """Silenciado desde ⚙️ Ajustes: todo llega, pero sin sonido (también lo
        urgente: así no se pierde nada si se olvida quitarlo)."""
        from core.ajustes import silenciado

        return silenciado(self._silenciar_hasta, self._ahora())

    def anotar(self, bd: BaseDatos, aviso: Aviso) -> None:
        """Da `aviso` por enviado (p. ej. en un informe); sin firma, lo olvida."""
        if aviso.firma is None:
            bd.borrar_aviso(aviso.clave)
        else:
            bd.guardar_aviso(aviso.clave, _escrita(aviso.firma), self._ahora())

    def _post(self, texto: str, sin_sonido: bool) -> None:
        self.llamar(
            "sendMessage",
            {
                "chat_id": self._chat_id,
                "text": texto,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "disable_notification": sin_sonido,
            },
        )

    def llamar(self, metodo: str, datos: dict, timeout: float = 20) -> Any:
        """Única salida a la Bot API: devuelve `result`. Los errores nunca llevan el
        token (va en la URL)."""
        try:
            r = self._sesion.post(
                _URL.format(token=self._token, metodo=metodo),
                data=datos,
                timeout=timeout,
            )
        except requests.RequestException as e:
            # El texto de la excepción lleva la URL, y la URL el token: no se copia.
            raise ErrorTelegram(
                f"Sin conexión con Telegram ({type(e).__name__})"
            ) from None
        try:
            respuesta = r.json()
        except ValueError:
            respuesta = {}
        if r.status_code != 200 or not respuesta.get("ok"):
            descripcion = respuesta.get("description", f"HTTP {r.status_code}")
            if "parse_mode" in datos and _SIN_FORMATO in descripcion.lower():
                # Reintentarlo igual fallaría siempre: mejor feo que nada.
                log.error(
                    "Telegram no entiende el formato (%s): va sin él", descripcion
                )
                plano = {k: v for k, v in datos.items() if k != "parse_mode"}
                plano["text"] = html.unescape(re.sub(r"<[^>]*>", "", datos["text"]))
                return self.llamar(metodo, plano, timeout)
            raise ErrorTelegram(f"Telegram rechaza el mensaje: {descripcion}")
        return respuesta.get("result")

    # --- Menú (core/escucha.py) ---------------------------------------------------

    @property
    def chat_id(self) -> str:
        return str(self._chat_id)

    def actualizaciones(self, desde: int | None, espera_s: int) -> list[dict]:
        """Lo nuevo en el chat (mensajes y botones pulsados), esperando hasta
        `espera_s` segundos si no hay nada (long polling)."""
        datos: dict[str, Any] = {
            "timeout": espera_s,
            "allowed_updates": json.dumps(["message", "callback_query"]),
        }
        if desde is not None:
            datos["offset"] = desde
        return self.llamar("getUpdates", datos, timeout=espera_s + 15) or []

    def mandar(self, texto: str, botones: list[list[dict]] | None = None) -> int:
        """Un mensaje (sin trocear: cabe en uno) con botones debajo; su id."""
        datos = {
            "chat_id": self._chat_id,
            "text": texto,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if botones:
            datos["reply_markup"] = json.dumps({"inline_keyboard": botones})
        return self.llamar("sendMessage", datos)["message_id"]

    def editar(
        self, mensaje_id: int, texto: str, botones: list[list[dict]] | None = None
    ) -> None:
        """Cambia el texto (y los botones) de un mensaje ya mandado."""
        datos = {
            "chat_id": self._chat_id,
            "message_id": mensaje_id,
            "text": texto,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if botones:
            datos["reply_markup"] = json.dumps({"inline_keyboard": botones})
        try:
            self.llamar("editMessageText", datos)
        except ErrorTelegram as e:
            if "not modified" not in str(e):  # el mismo texto: no es un fallo
                raise

    def responder_boton(self, boton_id: str, texto: str | None = None) -> None:
        """Quita el relojito del botón pulsado; con `texto`, Telegram lo enseña en un
        aviso pequeño encima del chat (p. ej. el de un botón con candado)."""
        datos = {"callback_query_id": boton_id}
        if texto:
            datos["text"] = texto
        self.llamar("answerCallbackQuery", datos)

    def responde(self) -> bool:
        """Si Telegram contesta y conoce el chat: si no, no llegaría ningún aviso
        (tampoco los de error). Lo mira el latido (`core/latido.py`)."""
        try:
            self.llamar("getChat", {"chat_id": self.chat_id})
        except ErrorTelegram as e:
            log.warning("Telegram no responde: %s", e)
            return False
        return True

    def poner_comandos(self, comandos: list[tuple[str, str]]) -> None:
        """Los comandos que Telegram sugiere al escribir "/"."""
        lista = [{"command": c, "description": d} for c, d in comandos]
        self.llamar("setMyCommands", {"commands": json.dumps(lista)})
