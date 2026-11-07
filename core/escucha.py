"""El menú de Telegram (`python main.py escuchar`): un proceso que espera lo que
escribes al bot y los botones que pulsas, y contesta.

- `/menu` manda el menú con botones: informe, mercado, ventas, once, cláusulas, cómo
  voy, vender para conseguir X, buscar un jugador y el estado del bot.
- Cada botón **edita el mismo mensaje** con la respuesta y un botón para volver al
  menú (si no cabe en un mensaje, la manda aparte, troceada).
- Lo que necesita un dato (el jugador, el importe) lo pide y espera tu respuesta.

Solo enseña: **no toca nada en Mister** ni le pide nada (usa lo que ya ha recogido el
bot y el motor, sin guardar recomendaciones). Solo contesta a `TELEGRAM_CHAT_ID`: lo
que escriba cualquier otro se ignora. Lo escrito o pulsado mientras el proceso estaba
parado se descarta al arrancar (respondería a algo que ya no pediste).

El motor tarda unos segundos: su resultado se reutiliza hasta la siguiente recogida o
`VIGENCIA_MOTOR` (depende de la hora: bloqueo de cláusulas, mercados que quedan...).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from core import scheduler
from core.database import BaseDatos
from core.notifier import LIMITE, ErrorTelegram, Notifier, trocear
from logic import mensajes
from logic.formato import corto
from logic.recommender import ResultadoMotor

log = logging.getLogger(__name__)

ESPERA_S = 50  # long polling: lo que espera Telegram con la conexión abierta
PAUSA_ERROR_S = 15  # sin conexión: se vuelve a probar al rato
VIGENCIA_MOTOR = timedelta(minutes=15)
COMANDOS = [("menu", "Abre el menú"), ("ayuda", "Qué puedo hacer")]

MENU = "m"
_SECCIONES = {
    "informe": "📊 Informe",
    "mercado": "🛒 Mercado",
    "ventas": "🏷️ Ventas",
    "once": "🧩 Once",
    "clausulas": "🔒 Cláusulas",
    "voy": "📈 Cómo voy",
}
_PEDIR = {"jugador": "🔎 Jugador", "vender": "💸 Vender para…"}
_TEXTO_PEDIR = {
    "jugador": "🔎 Escribe el nombre (o parte) del jugador",
    "vender": "💸 ¿Cuánto quieres tener? Escribe el importe (p. ej. <code>5M</code>, "
    "<code>500k</code> o <code>5000000</code>)",
}
AYUDA = (
    "Escribe /menu y pulsa los botones. Solo enseño lo que ya sé: no pujo, no vendo "
    "ni toco nada en Mister."
)


def _boton(texto: str, dato: str) -> dict:
    return {"text": texto, "callback_data": dato}


def botones_menu() -> list[list[dict]]:
    opciones = [_boton(t, f"s:{k}") for k, t in _SECCIONES.items()]
    opciones += [_boton(t, f"p:{k}") for k, t in _PEDIR.items()]
    opciones.append(_boton("ℹ️ Estado", "s:estado"))
    return [opciones[i : i + 2] for i in range(0, len(opciones), 2)]


def boton_volver() -> list[list[dict]]:
    return [[_boton("🏠 Menú", MENU)]]


def a_euros(texto: str) -> int | None:
    """ "5M", "5,5 M", "500k", "5.000.000" o "5000000" en euros; None si no lo es.
    Sin M ni k son euros: "5,5" o "300" (¿millones?) no se aceptan, para no calcular
    un plan para 55 €."""
    t = texto.strip().lower().replace(" ", "").replace("€", "")
    coincide = re.fullmatch(r"(\d[\d.,]*)(m|k)?", t)
    if coincide is None:
        return None
    numero, sufijo = coincide.groups()
    if sufijo is None:  # euros: los puntos y comas solo separan miles
        if not re.fullmatch(r"\d{1,3}([.,]\d{3})+|\d+", numero):
            return None
        euros = int(re.sub(r"[.,]", "", numero))
        if euros < 1000:
            return None
    else:
        if len(re.findall(r"[.,]", numero)) > 1:
            return None
        euros = round(float(numero.replace(",", ".")) * (1e6 if sufijo == "m" else 1e3))
    return euros if euros > 0 else None


@dataclass
class Escucha:
    """Lo que el proceso recuerda: qué dato está esperando y el último resultado del
    motor (vale hasta la siguiente recogida)."""

    notifier: Notifier
    abrir_bd: Callable[[], BaseDatos]
    config: dict
    recomendar: Callable[..., ResultadoMotor]  # core.tareas.recomendar
    plan_venta: Callable[[ResultadoMotor, int], str]  # el texto de "vender para X"
    ahora: Callable[[], datetime] = lambda: datetime.now(UTC)
    esperando: str | None = None
    _cache: tuple[Any, ResultadoMotor] | None = field(default=None, repr=False)

    # --- El bucle -----------------------------------------------------------------

    def bucle(
        self,
        parar: Callable[[], bool] = lambda: False,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        try:
            self.notifier.poner_comandos(COMANDOS)
        except ErrorTelegram as e:
            log.warning("No se han podido poner los comandos: %s", e)
        desde = self._descartar_pendientes()
        while not parar():
            try:
                novedades = self.notifier.actualizaciones(desde, ESPERA_S)
            except ErrorTelegram as e:
                log.warning("Telegram: %s; reintento en %s s", e, PAUSA_ERROR_S)
                dormir(PAUSA_ERROR_S)
                continue
            for novedad in novedades:
                desde = novedad["update_id"] + 1
                try:
                    self.atender(novedad)
                except Exception:
                    log.exception("Fallo al atender un mensaje del menú")
                    self._mandar_seguro("⚠️ No he podido hacerlo: mira el log del bot")

    def _descartar_pendientes(self) -> int | None:
        """Lo que llegó con el proceso parado no se contesta: devuelve desde dónde
        seguir."""
        try:
            pendientes = self.notifier.actualizaciones(None, 0)
        except ErrorTelegram as e:
            log.warning("Telegram: %s", e)
            return None
        if not pendientes:
            return None
        log.info("Descartados %s mensajes de cuando estaba parado", len(pendientes))
        return pendientes[-1]["update_id"] + 1

    def _mandar_seguro(self, texto: str) -> None:
        try:
            self.notifier.mandar(texto, boton_volver())
        except ErrorTelegram as e:
            log.warning("Telegram: %s", e)

    # --- Qué ha llegado -------------------------------------------------------------

    def atender(self, novedad: dict) -> None:
        boton = novedad.get("callback_query")
        mensaje = boton["message"] if boton else novedad.get("message")
        if (
            not mensaje
            or str(mensaje.get("chat", {}).get("id")) != self.notifier.chat_id
        ):
            return  # de otro chat: no se contesta
        if boton:
            try:
                self.notifier.responder_boton(boton["id"])
            except ErrorTelegram as e:  # solo quita el relojito: se sigue igual
                log.warning("Telegram: %s", e)
            self.pulsado(boton.get("data", ""), mensaje["message_id"])
            return
        self.escrito((mensaje.get("text") or "").strip())

    def escrito(self, texto: str) -> None:
        if texto.startswith("/"):
            comando = texto[1:].split()[0].split("@")[0].lower() if texto[1:] else ""
            self.esperando = None
            if comando in ("menu", "start"):
                self._mandar_menu()
            else:
                self.notifier.mandar(AYUDA, [[_boton("🏠 Menú", MENU)]])
            return
        if self.esperando == "jugador":
            self._buscar(texto)
        elif self.esperando == "vender":
            self._vender(texto)
        else:
            self.notifier.mandar(AYUDA, [[_boton("🏠 Menú", MENU)]])

    def pulsado(self, dato: str, mensaje_id: int) -> None:
        tipo, _, valor = dato.partition(":")
        if dato == MENU:
            self.esperando = None
            self.responder(mensaje_id, self._texto_menu(), botones_menu())
        elif tipo == "s" and valor in (*_SECCIONES, "estado"):
            self.esperando = None
            self.responder(mensaje_id, self.seccion(valor), boton_volver())
        elif tipo == "p" and valor in _PEDIR:
            self.esperando = valor
            self.responder(mensaje_id, _TEXTO_PEDIR[valor], boton_volver())
        elif tipo == "j" and valor.isdigit():
            self.esperando = None
            self.responder(mensaje_id, self._ficha(int(valor)), boton_volver())

    # --- Respuestas -----------------------------------------------------------------

    def responder(self, mensaje_id: int, texto: str, botones: list[list[dict]]) -> None:
        """Edita el mensaje del menú si cabe; si no, lo manda aparte troceado."""
        if len(texto) <= LIMITE:
            self.notifier.editar(mensaje_id, texto, botones)
        else:
            self._mandar(texto, botones)

    def _mandar(self, texto: str, botones: list[list[dict]]) -> None:
        """Un mensaje nuevo, troceado si hace falta (los botones, en el último)."""
        trozos = trocear(texto)
        for trozo in trozos[:-1]:
            self.notifier.mandar(trozo)
        self.notifier.mandar(trozos[-1], botones)

    def _mandar_menu(self) -> None:
        self.notifier.mandar(self._texto_menu(), botones_menu())

    def _texto_menu(self) -> str:
        with self.abrir_bd() as bd:
            ultima = bd.ultima_ejecucion()
        return mensajes.menu(ultima["fin"] if ultima else None)

    def resultado(self, bd: BaseDatos) -> ResultadoMotor:
        """El del motor, rehecho si ha habido una recogida desde el último o si tiene
        más de `VIGENCIA_MOTOR`."""
        ahora = self.ahora()
        clave = bd.ultima_ejecucion()
        if (
            self._cache is None
            or self._cache[0] != clave
            or ahora - self._cache[1].fecha_corte > VIGENCIA_MOTOR
        ):
            r = self.recomendar(self.config, bd, ahora, guardar=False)
            self._cache = (clave, r)
        return self._cache[1]

    def seccion(self, cual: str) -> str:
        with self.abrir_bd() as bd:
            if cual == "estado":
                return self._estado(bd)
            if cual == "voy":
                from core.tareas import texto_semanal

                return texto_semanal(bd, self.config, self.ahora())
            r = self.resultado(bd)
        if cual == "informe":
            return mensajes.informe(r, self.config)
        if cual == "mercado":
            return mensajes.mercado(r, self.config)
        if cual == "ventas":
            return mensajes.ventas(r)
        if cual == "clausulas":
            return mensajes.clausulas(r, self.config)
        return mensajes.once(r)

    def _estado(self, bd: BaseDatos) -> str:
        from core.tareas import jornadas_conocidas

        ahora = self.ahora()
        siguiente = scheduler.siguiente(ahora, jornadas_conocidas(bd), self.config)
        # Si la liga está bien se sabe por las recogidas: aquí no se pregunta a
        # Mister (el menú no le hace peticiones).
        liga_ok = None if bd.liga() is None else bd.liga_bien_segun_recogidas()
        return mensajes.estado_bot(
            bd.ultima_ejecucion(), liga_ok, bd.inicio_epoca(ahora), siguiente
        )

    def _buscar(self, texto: str) -> None:
        with self.abrir_bd() as bd:
            encontrados = bd.buscar_jugadores(texto)
        if not encontrados:
            self.notifier.mandar(
                f"No encuentro a nadie con «{mensajes.e(texto)}». Prueba con otra "
                "parte del nombre.",
                boton_volver(),
            )
            return
        if len(encontrados) == 1:
            self.esperando = None
            self.notifier.mandar(self._ficha(encontrados[0]["id"]), boton_volver())
            return
        botones = [
            [_boton(f"{j['nombre']} · {j['posicion']}", f"j:{j['id']}")]
            for j in encontrados
        ]
        self.notifier.mandar("¿Cuál de ellos?", botones + boton_volver())

    def _ficha(self, jugador_id: int) -> str:
        ahora = self.ahora()
        with self.abrir_bd() as bd:
            ficha = bd.ficha_jugador(jugador_id, ahora)
            if ficha is None:
                return "No encuentro a ese jugador"
            perfil = self.resultado(bd).inputs.get("jugadores", {}).get(jugador_id)
        return mensajes.ficha_jugador(ficha, perfil, ahora)

    def _vender(self, texto: str) -> None:
        objetivo = a_euros(texto)
        if objetivo is None:
            self.notifier.mandar(
                "No entiendo el importe. Escríbelo así: <code>5M</code>, "
                "<code>500k</code> o <code>5000000</code>",
                boton_volver(),
            )
            return
        self.esperando = None
        with self.abrir_bd() as bd:
            r = self.recomendar(self.config, bd, self.ahora(), objetivo, guardar=False)
        cabecera = f"💸 <b>VENDER PARA TENER {corto(objetivo)}</b>"
        texto = cabecera + "\n" + mensajes.e(self.plan_venta(r, objetivo))
        self._mandar(texto, boton_volver())
