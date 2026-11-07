"""El menú de Telegram (`python main.py escuchar`): un proceso que espera lo que
escribes al bot y los botones que pulsas, y contesta.

- `/menu` manda el menú: 📋 Hoy ▸ (informe, mercado, ventas, once, cláusulas),
  🔎 Consultar ▸ (jugador, vender para conseguir X, cómo voy) y ℹ️ Estado.
- Cada botón **edita el mismo mensaje** con la respuesta y botones para volver (◀ al
  submenú, 🏠 al menú). Si no cabe en un mensaje, la manda aparte, troceada.
- Hasta que el bot está listo (liga fijada y una recogida), los submenús salen con 🔒
  y solo funcionan ⚙️ Configurar y ℹ️ Estado: Telegram no tiene botones en gris, así
  que al pulsar uno con candado sale un aviso pequeño.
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
CANDADO = "l"  # un botón con candado: aún falta configurar
_SECCIONES = {
    "informe": "📊 Informe",
    "mercado": "🛒 Mercado",
    "ventas": "🏷️ Ventas",
    "once": "🧩 Once",
    "clausulas": "🛡️ Cláusulas",
    "voy": "📈 Cómo voy",
    "estado": "ℹ️ Estado",
    "configurar": "⚙️ Configurar",
}
_PEDIR = {"jugador": "🔎 Jugador", "vender": "💸 Vender para…"}
# Submenús: (botón, título, explicación, opciones). Las opciones son `s:<sección>` o
# `p:<dato que pide>`.
SUBMENUS = {
    "hoy": (
        "📋 Hoy ▸",
        "📋 HOY",
        "Lo que toca hacer, con los datos de la última recogida",
        ["s:informe", "s:mercado", "s:ventas", "s:once", "s:clausulas"],
    ),
    "consultar": (
        "🔎 Consultar ▸",
        "🔎 CONSULTAR",
        "Pregunta por un jugador, por una venta o por cómo vas",
        ["p:jugador", "p:vender", "s:voy"],
    ),
}
# Lo que se puede usar sin haber terminado la configuración.
SIN_CANDADO = {"s:configurar", "s:estado"}
_TEXTO_PEDIR = {
    "jugador": "🔎 Escribe el nombre (o parte) del jugador",
    "vender": "💸 ¿Cuánto quieres tener? Escribe el importe (p. ej. <code>5M</code>, "
    "<code>500k</code> o <code>5000000</code>)",
}
AYUDA = (
    "Escribe /menu y pulsa los botones. Solo enseño lo que ya sé: no pujo, no vendo "
    "ni toco nada en Mister."
)
AVISO_CANDADO = "🔒 Primero termina la configuración (⚙️ Configurar)"


def _boton(texto: str, dato: str) -> dict:
    return {"text": texto, "callback_data": dato}


def _texto_opcion(dato: str) -> str:
    tipo, _, valor = dato.partition(":")
    return (_SECCIONES if tipo == "s" else _PEDIR)[valor]


def _en_filas(botones: list[dict]) -> list[list[dict]]:
    return [botones[i : i + 2] for i in range(0, len(botones), 2)]


def botones_menu(listo: bool = True) -> list[list[dict]]:
    """El menú principal. Sin terminar la configuración, todo lleva candado menos
    ⚙️ Configurar y ℹ️ Estado (Telegram no tiene botones en gris)."""
    principales = [
        _boton(boton if listo else f"🔒 {boton}", f"n:{clave}" if listo else CANDADO)
        for clave, (boton, *_) in SUBMENUS.items()
    ]
    filas = _en_filas(principales)
    abajo = [_boton(_SECCIONES["estado"], "s:estado")]
    if not listo:
        abajo.insert(0, _boton(_SECCIONES["configurar"], "s:configurar"))
    return [*filas, abajo]


def botones_submenu(clave: str) -> list[list[dict]]:
    *_, opciones = SUBMENUS[clave]
    filas = _en_filas([_boton(_texto_opcion(o), o) for o in opciones])
    return [*filas, [_boton("◀ Atrás", MENU)]]


def boton_volver(atras: str = MENU) -> list[list[dict]]:
    """Volver: al submenú de donde se vino (`n:<submenú>`) y al menú."""
    if atras == MENU:
        return [[_boton("🏠 Menú", MENU)]]
    return [[_boton("◀ Atrás", atras), _boton("🏠 Menú", MENU)]]


def _submenu_de(dato: str) -> str:
    """Desde qué submenú se llega a una opción (para el botón de volver)."""
    for clave, (*_, opciones) in SUBMENUS.items():
        if dato in opciones:
            return f"n:{clave}"
    return MENU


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
        if not boton:
            self.escrito((mensaje.get("text") or "").strip())
            return
        dato = boton.get("data", "")
        bloqueado = self.bloqueado(dato)
        # Primero se quita el relojito (y se enseña el aviso del candado): lo que
        # viene puede tardar unos segundos (el motor).
        try:
            self.notifier.responder_boton(
                boton["id"], AVISO_CANDADO if bloqueado else None
            )
        except ErrorTelegram as e:
            log.warning("Telegram: %s", e)
        if bloqueado:
            return
        if dato == CANDADO:  # un menú viejo con candado, y ya está listo
            dato = MENU
        self.pulsado(dato, mensaje["message_id"])

    def bloqueado(self, dato: str) -> bool:
        if dato == MENU or dato in SIN_CANDADO:
            return False
        with self.abrir_bd() as bd:
            return bool(self.pendiente(bd))

    def escrito(self, texto: str) -> None:
        if texto.startswith("/"):
            comando = texto[1:].split()[0].split("@")[0].lower() if texto[1:] else ""
            self.esperando = None
            if comando in ("menu", "start"):
                self._mandar_menu()
            else:
                self.notifier.mandar(AYUDA, [[_boton("🏠 Menú", MENU)]])
            return
        if self.esperando is not None and self.bloqueado(f"p:{self.esperando}"):
            self.esperando = None  # se ha bloqueado mientras esperaba (otra liga...)
            self.notifier.mandar(AVISO_CANDADO, boton_volver())
            return
        if self.esperando == "jugador":
            self._buscar(texto)
        elif self.esperando == "vender":
            self._vender(texto)
        else:
            self.notifier.mandar(AYUDA, [[_boton("🏠 Menú", MENU)]])

    def pulsado(self, dato: str, mensaje_id: int) -> None:
        """Hace lo del botón (el candado ya se ha mirado en `atender`)."""
        tipo, _, valor = dato.partition(":")
        if dato == MENU:
            self.esperando = None
            texto, botones = self._menu()
            self.responder(mensaje_id, texto, botones)
        elif tipo == "n" and valor in SUBMENUS:
            self.esperando = None
            _, titulo, explicacion, _ = SUBMENUS[valor]
            texto = mensajes.submenu(titulo, explicacion)
            self.responder(mensaje_id, texto, botones_submenu(valor))
        elif tipo == "s" and valor in _SECCIONES:
            self.esperando = None
            self.responder(
                mensaje_id, self.seccion(valor), boton_volver(_submenu_de(dato))
            )
        elif tipo == "p" and valor in _PEDIR:
            self.esperando = valor
            self.responder(
                mensaje_id, _TEXTO_PEDIR[valor], boton_volver(_submenu_de(dato))
            )
        elif tipo == "j" and valor.isdigit():
            self.esperando = None
            atras = _submenu_de("p:jugador")
            self.responder(mensaje_id, self._ficha(int(valor)), boton_volver(atras))

    # --- ¿Está listo? -----------------------------------------------------------------

    @staticmethod
    def estado_liga(bd: BaseDatos) -> bool | None:
        """Si la sesión está en la liga del bot según las recogidas (None: aún no se
        sabe). Lo usan el candado y ℹ️ Estado."""
        return None if bd.liga() is None else bd.liga_bien_segun_recogidas()

    def pendiente(self, bd: BaseDatos) -> list[str]:
        """Lo que falta para que el bot pueda recomendar, en el orden de hacerlo."""
        liga = self.estado_liga(bd)
        if liga is True:
            return []
        if liga is False:
            return [
                "La sesión de Mister está en otra liga: vuelve a la tuya en la web "
                "(o, si es a propósito, <code>python main.py liga --cambiar</code>)"
            ]
        ultima = bd.ultima_ejecucion()
        if ultima is not None and ultima["estado"] == "error":
            return [
                "Una recogida de datos que funcione: las últimas han fallado (mira "
                "ℹ️ Estado y el log del bot)"
            ]
        return [
            "La primera recogida de datos: se hace sola en la próxima tarea "
            "programada (o en el ordenador: <code>python main.py recoger</code>)"
        ]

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
        texto, botones = self._menu()
        self.notifier.mandar(texto, botones)

    def _menu(self) -> tuple[str, list[list[dict]]]:
        with self.abrir_bd() as bd:
            ultima = bd.ultima_ejecucion()
            pendiente = self.pendiente(bd)
        texto = mensajes.menu(ultima["fin"] if ultima else None, pendiente)
        return texto, botones_menu(listo=not pendiente)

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
            if cual == "configurar":
                return mensajes.configurar(self.pendiente(bd))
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
        liga_ok = self.estado_liga(bd)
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
                boton_volver(_submenu_de("p:jugador")),
            )
            return
        if len(encontrados) == 1:
            self.esperando = None
            self.notifier.mandar(
                self._ficha(encontrados[0]["id"]),
                boton_volver(_submenu_de("p:jugador")),
            )
            return
        botones = [
            [_boton(f"{j['nombre']} · {j['posicion']}", f"j:{j['id']}")]
            for j in encontrados
        ]
        self.notifier.mandar(
            "¿Cuál de ellos?", botones + boton_volver(_submenu_de("p:jugador"))
        )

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
                boton_volver(_submenu_de("p:vender")),
            )
            return
        self.esperando = None
        with self.abrir_bd() as bd:
            r = self.recomendar(self.config, bd, self.ahora(), objetivo, guardar=False)
        cabecera = f"💸 <b>VENDER PARA TENER {corto(objetivo)}</b>"
        texto = cabecera + "\n" + mensajes.e(self.plan_venta(r, objetivo))
        self._mandar(texto, boton_volver(_submenu_de("p:vender")))
