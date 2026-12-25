"""El menú de Telegram (`python main.py escuchar`): un proceso que espera lo que
escribes al bot y los botones que pulsas, y contesta.

- `/menu` manda el menú: 📋 Hoy ▸ (informe, mercado, ventas, once, cláusulas),
  🔎 Consultar ▸ (jugador, vender para conseguir X, cómo voy) y ℹ️ Estado.
- Cada botón **edita el mismo mensaje** con la respuesta y botones para volver (◀ al
  submenú, 🏠 al menú). Si no cabe en un mensaje, la manda aparte, troceada.
- Hasta que el bot está listo (liga fijada y una recogida), los submenús salen con 🔒
  y solo funcionan ⚙️ Configurar y ℹ️ Estado: Telegram no tiene botones en gris, así
  que al pulsar uno con candado sale un aviso pequeño.
- `/start` (el botón Iniciar de Telegram) y ⚙️ Configurar enseñan los primeros pasos.
- Lo que necesita un dato (el jugador, el importe) lo pide y espera tu respuesta.
- 🔧 Bot ▸: recoger ahora y los modelos (ver la propuesta, aplicarla y deshacerla).
  Tardan: se hacen en otro hilo, de uno en uno, y el menú sigue contestando.

**No toca nada en Mister.** Solo 🔄 Recoger ahora le pide datos, como mucho una vez cada
15 minutos; lo demás usa lo ya recogido y el motor, sin guardar recomendaciones. Solo
contesta a `TELEGRAM_CHAT_ID`: lo
que escriba cualquier otro se ignora. Lo escrito o pulsado mientras el proceso estaba
parado se descarta al arrancar (respondería a algo que ya no pediste).

El motor tarda unos segundos: su resultado se reutiliza hasta la siguiente recogida o
`VIGENCIA_MOTOR` (depende de la hora: bloqueo de cláusulas, mercados que quedan...).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from core import ajustes, epocas, scheduler
from core.ajustes import a_euros
from core.database import BaseDatos
from core.notifier import LIMITE, ErrorTelegram, Notifier, trocear
from core.tiempo import MADRID
from logic import mensajes, perfil
from logic.formato import corto
from logic.recommender import ResultadoMotor

log = logging.getLogger(__name__)

ESPERA_S = 50  # long polling: lo que espera Telegram con la conexión abierta
SALUDO_VALE = timedelta(minutes=10)  # un /start de hace menos se contesta al arrancar
PAUSA_ERROR_S = 15  # sin conexión: se vuelve a probar al rato
VIGENCIA_MOTOR = timedelta(minutes=15)
MIN_NOMBRE = 3  # letras para buscar a un jugador sin pulsar nada
REINICIO_REPETIDO = timedelta(hours=1)  # otro "sí" tan seguido es el mismo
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
    "radar": "📡 Radar",
    "estado": "ℹ️ Estado",
    "configurar": "⚙️ Configurar",
}
_PEDIR = {"jugador": "🔎 Jugador", "vender": "💸 Conseguir dinero"}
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
        ["p:jugador", "p:vender", "s:voy", "s:radar"],
    ),
    "ajustes": (
        "⚙️ Ajustes ▸",
        "⚙️ AJUSTES",
        "Cómo te avisa y cómo juega el bot. Se guarda en este equipo, no en Mister, "
        "y manda sobre config.yaml",
        ["n:avisos", "n:juego", "n:reglas", "n:ciclo"],
    ),
    "bot": (
        "🔧 Bot ▸",
        "🔧 BOT",
        "Pedir datos a Mister ahora (como mucho cada 15 min) y revisar los modelos",
        ["a:recoger", "a:modelos"],
    ),
}
# Lo que tarda: se hace en otro hilo.
_ACCIONES = {"recoger": "🔄 Recoger ahora", "modelos": "🧪 Modelos"}
_ESPERA_ACCION = {
    "recoger": "⏳ Pidiendo los datos a Mister, despacio: tarda unos minutos…",
    "modelos": "⏳ Comparando los modelos con lo que ha pasado: tarda un minuto…",
}
# Los submenús de ⚙️ Ajustes, con los valores de ahora (`Escucha._ajustes`).
_AJUSTES = {
    "avisos": "🔔 Avisos ▸",
    "juego": "🎮 Cómo juega ▸",
    "reglas": "📜 Reglas de la liga ▸",
    "ciclo": "🔄 Ciclo ▸",
}
# Lo que se puede usar sin haber terminado la configuración: ajustar no necesita
# datos de la liga.
SIN_CANDADO = {
    "s:configurar",
    "s:estado",
    "n:ajustes",
    "n:bot",
    "a:recoger",  # la primera recogida es parte de la configuración
    *(f"n:{k}" for k in _AJUSTES),
}
_SIN_CANDADO_TIPOS = {"e", "o", "v"}  # escribir, elegir y guardar un ajuste
# Salvo marcar o deshacer un reinicio: tocan los datos de la liga.
_CON_CANDADO = {"o:reinicio", "o:deshacer", "v:reinicio:si", "v:deshacer:si"}
_CON_CANDADO |= {"v:modelos:aplicar", "v:modelos:deshacer"}
_TEXTO_PEDIR = {
    "jugador": "🔎 Escribe el nombre (o parte) del jugador",
    "vender": "💸 ¿Cuánto quieres tener? Escribe el importe (p. ej. <code>5M</code>, "
    "<code>500k</code> o <code>5000000</code>)",
}
AYUDA = (
    "Escribe /menu y pulsa los botones, o el nombre de un jugador para ver su ficha. "
    "No pujo, no vendo ni toco nada en Mister: "
    "solo leo."
)
AVISO_CANDADO = "🔒 Primero termina la configuración (⚙️ Configurar)"


def _boton(texto: str, dato: str) -> dict:
    return {"text": texto, "callback_data": dato}


def _texto_opcion(dato: str) -> str:
    tipo, _, valor = dato.partition(":")
    return {"s": _SECCIONES, "p": _PEDIR, "n": _AJUSTES, "a": _ACCIONES}[tipo][valor]


def _en_filas(botones: list[dict]) -> list[list[dict]]:
    return [botones[i : i + 2] for i in range(0, len(botones), 2)]


def botones_menu(listo: bool = True) -> list[list[dict]]:
    """El menú principal. Sin terminar la configuración, todo lleva candado menos
    ⚙️ Configurar y ℹ️ Estado (Telegram no tiene botones en gris)."""
    principales = []
    for clave, (boton, *_) in SUBMENUS.items():
        libre = listo or f"n:{clave}" in SIN_CANDADO  # ajustar no necesita datos
        principales.append(
            _boton(
                boton if libre else f"🔒 {boton}", f"n:{clave}" if libre else CANDADO
            )
        )
    filas = _en_filas(principales)
    abajo = [_boton(_SECCIONES["estado"], "s:estado")]
    if not listo:
        abajo.insert(0, _boton(_SECCIONES["configurar"], "s:configurar"))
    return [*filas, abajo]


def botones_submenu(clave: str) -> list[list[dict]]:
    *_, opciones = SUBMENUS[clave]
    filas = _en_filas([_boton(_texto_opcion(o), o) for o in opciones])
    return [*filas, [_boton("◀ Atrás", MENU)]]


# Lo que un usuario nuevo tiene que mirar (los primeros pasos).
_BOTONES_REVISAR = [
    _boton(_AJUSTES[k], f"n:{k}") for k in ("reglas", "juego", "avisos")
]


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


# Desde qué submenú de ajustes se cambia cada uno (para volver a él).
_MENU_DE_AJUSTE = {
    "silencio": "avisos",
    "informe": "avisos",
    "recordatorio": "avisos",
    "silenciar": "avisos",
    "reserva": "juego",
    "pujas": "juego",
    "estilo": "juego",
    "fin_ciclo": "ciclo",
    "reinicio": "ciclo",
    "deshacer": "ciclo",
    **dict.fromkeys(ajustes.REGLAS, "reglas"),
}


def _en_hilo(trabajo: Callable[[], None]) -> None:
    threading.Thread(target=trabajo, daemon=True, name="menu").start()


@dataclass
class Escucha:
    """Lo que el proceso recuerda: qué dato está esperando y el último resultado del
    motor (vale hasta la siguiente recogida)."""

    notifier: Notifier
    abrir_bd: Callable[[], BaseDatos]
    config: dict
    recomendar: Callable[..., ResultadoMotor]  # core.tareas.recomendar
    plan_venta: Callable[[ResultadoMotor, int], str]  # el texto de "vender para X"
    recargar: Callable[[], dict] | None = None  # la config, tras cambiar un ajuste
    recoger: Callable[[], str] | None = None  # 🔄 Recoger ahora: qué contestar
    # (bd, config, ahora) → revisiones y parámetros propuestos (core.recalibracion)
    proponer: Callable[..., tuple[list, dict]] | None = None
    lanzar: Callable[[Callable[[], None]], None] = _en_hilo
    ahora: Callable[[], datetime] = lambda: datetime.now(UTC)
    esperando: str | None = None
    _cache: tuple[Any, ResultadoMotor] | None = field(default=None, repr=False)
    _ocupado: str | None = field(default=None, repr=False)  # la acción en marcha
    _propuesta: dict = field(default_factory=dict, repr=False)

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
        desde, descartado = None, False
        while not parar():
            try:
                if not descartado:
                    # Sin red al arrancar no se sabe qué botones son viejos: se
                    # espera a poder descartarlos, no se obedecen.
                    desde, descartado = self._descartar_pendientes(), True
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
        seguir. Salvo que lo último sea un /start o /menu recién escrito: quien acaba
        de instalarlo lo manda mientras el proceso aún está arrancando."""
        pendientes = self.notifier.actualizaciones(None, 0)
        if not pendientes:
            return None
        ultima = pendientes[-1]
        saludo = self._saludo_reciente(ultima)
        descartados = len(pendientes) - saludo
        if descartados:
            log.info("Descartados %s mensajes de cuando estaba parado", descartados)
        return ultima["update_id"] + (0 if saludo else 1)

    def _saludo_reciente(self, novedad: dict) -> bool:
        mensaje = novedad.get("message") or {}
        if (mensaje.get("text") or "").strip() not in ("/start", "/menu"):
            return False
        escrito = datetime.fromtimestamp(mensaje.get("date", 0), UTC)
        return self.ahora() - escrito < SALUDO_VALE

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
        if dato.partition(":")[0] in _SIN_CANDADO_TIPOS and dato not in _CON_CANDADO:
            return False
        with self.abrir_bd() as bd:
            return bool(self.pendiente(bd))

    def escrito(self, texto: str) -> None:
        if texto.startswith("/"):
            comando = texto[1:].split()[0].split("@")[0].lower() if texto[1:] else ""
            self.esperando = None
            if comando == "menu":
                self._mandar_menu()
            elif comando == "start":
                self.notifier.mandar(*self._configurar())
            else:
                self.notifier.mandar(AYUDA, [[_boton("🏠 Menú", MENU)]])
            return
        if self.esperando is not None and self.esperando.startswith("e:"):
            self._escrito_ajuste(self.esperando[2:], texto)
            return
        if self.esperando is not None and self.bloqueado(f"p:{self.esperando}"):
            self.esperando = None  # se ha bloqueado mientras esperaba (otra liga...)
            self.notifier.mandar(AVISO_CANDADO, boton_volver())
            return
        if self.esperando == "jugador":
            self._buscar(texto)
        elif self.esperando == "vender":
            self._vender(texto)
        elif len(texto) >= MIN_NOMBRE and not self.bloqueado("p:jugador"):
            # Escribir un nombre sin más abre su ficha: sin pasar por tres botones.
            self._buscar(texto)
        else:
            self.notifier.mandar(AYUDA, [[_boton("🏠 Menú", MENU)]])

    def pulsado(self, dato: str, mensaje_id: int) -> None:
        """Hace lo del botón (el candado ya se ha mirado en `atender`)."""
        tipo, _, valor = dato.partition(":")
        if dato == MENU:
            self.esperando = None
            texto, botones = self._menu()
            self.responder(mensaje_id, texto, botones)
        elif tipo == "n" and valor in _AJUSTES:
            self.esperando = None
            self.responder(mensaje_id, *self._ajustes(valor))
        elif tipo == "e" and valor in ajustes.ESCRITOS:
            self.esperando = dato
            menu = _MENU_DE_AJUSTE[valor]
            pregunta = ajustes.ESCRITOS[valor].pregunta
            self.responder(mensaje_id, pregunta, boton_volver(f"n:{menu}"))
        elif tipo == "o":
            self.esperando = None
            self.responder(mensaje_id, *self._opciones(valor))
        elif tipo == "v":
            self.esperando = None
            clave, _, eleccion = valor.partition(":")
            if clave == "modelos":
                texto = self._cambiar_modelos(eleccion)
                self.responder(mensaje_id, texto, boton_volver("n:bot"))
                return
            hecho = self._elegido(clave, eleccion)
            menu = _MENU_DE_AJUSTE.get(clave, "ajustes")
            self.responder(mensaje_id, *self._ajustes(menu, hecho))
        elif tipo == "n" and valor in SUBMENUS:
            self.esperando = None
            _, titulo, explicacion, _ = SUBMENUS[valor]
            texto = mensajes.submenu(titulo, explicacion)
            self.responder(mensaje_id, texto, botones_submenu(valor))
        elif tipo == "a" and valor in _ACCIONES:
            self.esperando = None
            self._accion(valor, mensaje_id)
        elif dato == "s:ventas":
            self.esperando = None
            self.responder(mensaje_id, *self._ventas())
        elif tipo == "c" and valor.isdigit():
            self.esperando = None
            self.responder(mensaje_id, *self._ventas(int(valor)))
        elif tipo == "s" and valor in _SECCIONES:
            self.esperando = None
            if valor == "configurar":
                self.responder(mensaje_id, *self._configurar())
                return
            botones = boton_volver(_submenu_de(dato))
            self.responder(mensaje_id, self.seccion(valor), botones)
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
        # El backfill también deja la liga bien, pero no baja nada de ella.
        if liga is True and bd.ultima_recogida_buena() is not None:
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
            "La primera recogida de datos: pulsa 🔄 Recoger ahora (o espera a la "
            "próxima tarea programada, que la hace sola)"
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
            datos_de = bd.ultima_recogida_buena()
            pendiente = self.pendiente(bd)
        texto = mensajes.menu(datos_de, pendiente)
        return texto, botones_menu(listo=not pendiente)

    def resultado(self, bd: BaseDatos) -> ResultadoMotor:
        """El del motor, rehecho si ha habido una recogida desde el último o si tiene
        más de `VIGENCIA_MOTOR`."""
        ahora = self.ahora()
        clave = bd.ultima_recogida_buena()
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
                from core.tareas import ventas_dichas

                return mensajes.informe(
                    r, self.config, **ventas_dichas(bd, r, self.config)
                )
        if cual == "radar":
            return mensajes.radar(r)
        if cual == "mercado":
            return mensajes.mercado(r, self.config)
        if cual == "clausulas":
            return mensajes.clausulas(r, self.config)
        return mensajes.once(r)

    def _configurar(self) -> tuple[str, list[list[dict]]]:
        """⚙️ Los primeros pasos: lo que falta y lo que conviene revisar, con un botón
        para cada cosa."""
        with self.abrir_bd() as bd:
            pendiente = self.pendiente(bd)
        recoger = [[_boton(_ACCIONES["recoger"], "a:recoger")]] if pendiente else []
        botones = [*recoger, *_en_filas(_BOTONES_REVISAR), *boton_volver()]
        return mensajes.configurar(pendiente), botones

    def _estado(self, bd: BaseDatos) -> str:
        from core.tareas import jornadas_conocidas

        ahora = self.ahora()
        siguiente = scheduler.siguiente(ahora, jornadas_conocidas(bd), self.config)
        # Si la liga está bien se sabe por las recogidas: aquí no se pregunta a
        # Mister (el menú no le hace peticiones).
        liga_ok = self.estado_liga(bd)
        return mensajes.estado_bot(
            bd.ultima_ejecucion(),
            liga_ok,
            bd.inicio_epoca(ahora),
            siguiente,
            bd.ultima_recogida_buena(),
        )

    # --- 🔧 Bot -----------------------------------------------------------------------

    def _accion(self, cual: str, mensaje_id: int) -> None:
        """Lanza en otro hilo algo que tarda; al acabar, edita el mismo mensaje."""
        hacer = {"recoger": self._recoger_ahora, "modelos": self._ver_modelos}[cual]
        volver = boton_volver("n:bot")
        if self._ocupado is not None:
            texto = f"⏳ Aún estoy con {_ACCIONES[self._ocupado]}: espera a que acabe"
            self.responder(mensaje_id, texto, volver)
            return
        self._ocupado = cual

        def trabajo() -> None:
            try:
                texto, botones = hacer()
            except Exception:
                log.exception("Ha fallado %s", _ACCIONES[cual])
                texto = "⚠️ No he podido hacerlo: mira el log del bot"
                botones = []
            finally:
                self._ocupado = None
            try:
                self.responder(mensaje_id, texto, [*botones, *volver])
            except ErrorTelegram as e:
                log.warning("Telegram: %s", e)

        try:
            self.responder(mensaje_id, _ESPERA_ACCION[cual], volver)
            self.lanzar(trabajo)
        except Exception:
            self._ocupado = None  # no ha llegado a empezar
            raise

    def _recoger_ahora(self) -> tuple[str, list[list[dict]]]:
        if self.recoger is None:
            return "Desde aquí no se puede recoger", []
        with self.abrir_bd() as bd:
            faltaba = bool(self.pendiente(bd))
        texto = self.recoger()
        if not faltaba:
            return texto, []
        with self.abrir_bd() as bd:
            if self.pendiente(bd):  # no ha ido bien: el texto ya dice por qué
                return texto, []
        # La primera recogida: lo siguiente es revisar los ajustes.
        texto += "\n\n" + mensajes.configurar([])
        return texto, _en_filas(_BOTONES_REVISAR)

    def _ver_modelos(self) -> tuple[str, list[list[dict]]]:
        if self.proponer is None:
            return "Desde aquí no se pueden revisar los modelos", []
        with self.abrir_bd() as bd:
            revisiones, self._propuesta = self.proponer(bd, self.config, self.ahora())
        botones = []
        if self._propuesta:
            botones.append([_boton("✅ Aplicar la propuesta", "v:modelos:aplicar")])
        if ajustes.modelos_cambiados():
            botones.append([_boton("↩️ Volver a los de serie", "v:modelos:deshacer")])
        return mensajes.modelos(revisiones, self._propuesta, self.config), botones

    def _cambiar_modelos(self, eleccion: str) -> str:
        if eleccion == "aplicar":
            if not self._propuesta:
                return "Esa propuesta ya no vale: pulsa 🧪 Modelos otra vez"
            ajustes.aplicar_modelos(self._propuesta)
            log.info("Modelos recalibrados desde el menú: %s", self._propuesta)
            self._propuesta = {}
            hecho = "✅ Modelos recalibrados. Se puede deshacer en 🧪 Modelos"
        elif eleccion == "deshacer" and ajustes.deshacer_modelos():
            log.info("Modelos del menú quitados: mandan los de la config")
            self._propuesta = {}
            hecho = "↩️ Vuelven a usarse los modelos de serie"
        else:
            return "No había nada que deshacer"
        self._recargar()
        return hecho

    # --- ⚙️ Ajustes ------------------------------------------------------------------

    def _ajustes(
        self, cual: str, hecho: str | None = None
    ) -> tuple[str, list[list[dict]]]:
        """Un submenú de ajustes con los valores de ahora (y lo que se acaba de
        cambiar, arriba). `cual` desconocido: el de ⚙️ Ajustes."""
        if cual not in _AJUSTES:
            _, titulo, explicacion, _ = SUBMENUS["ajustes"]
            texto = mensajes.submenu(titulo, explicacion)
            return (f"✅ {hecho}\n\n" if hecho else "") + texto, botones_submenu(
                "ajustes"
            )
        c = self.config
        mostrar = {k: ajustes.mostrar(c, k) for k in ajustes.ESCRITOS}
        lineas = [f"✅ {hecho}", ""] if hecho else []
        if cual == "avisos":
            silencio = ajustes.silenciado_hasta(c, self.ahora())
            lineas += [
                "🔔 <b>AVISOS</b>",
                f"🔕 Silenciados: {silencio}" if silencio else "🔕 Sin silenciar",
                f"🌙 Silencio nocturno: {mostrar['silencio']}",
                f"⏰ Informe diario: {mostrar['informe']}",
                "🔁 Recordatorio de pujas: "
                + (ajustes.valor(c, ("horarios", "recordatorio")) or "no"),
            ]
            opciones = [
                _boton("🔕 Silenciar…", "o:silenciar"),
                _boton("🌙 Silencio nocturno", "e:silencio"),
                _boton("⏰ Hora del informe", "e:informe"),
                _boton("🔁 Recordatorio", "o:recordatorio"),
            ]
        elif cual == "juego":
            pujas = ajustes.valor(c, ("notificaciones", "max_pujas"))
            emoji, nombre, explicacion = perfil.ESTILOS[perfil.estilo(c)]
            lineas += [
                "🎮 <b>CÓMO JUEGA</b>",
                f"🎯 Estilo: {emoji} {nombre} <i>({explicacion})</i>",
                f"💶 Reserva mínima: {mostrar['reserva']}",
                f"🛒 Pujas en el informe: {pujas}",
            ]
            opciones = [
                _boton("🎯 Estilo de juego", "o:estilo"),
                _boton("💶 Reserva mínima", "e:reserva"),
                _boton("🛒 Pujas en el informe", "o:pujas"),
            ]
        elif cual == "reglas":
            lineas.append("📜 <b>REGLAS DE LA LIGA</b>")
            lineas += [f"{r.nombre}: {mostrar[k]}" for k, r in ajustes.REGLAS.items()]
            lineas.append(
                "<i>Tienen que ser las de tu liga en Mister: el bot calcula con ellas. "
                "Pulsa la que quieras cambiar.</i>"
            )
            opciones = [_boton(r.nombre, f"e:{k}") for k, r in ajustes.REGLAS.items()]
        else:
            with self.abrir_bd() as bd:
                epoca = bd.inicio_epoca(self.ahora())
            lineas += [
                "🔄 <b>CICLO</b>",
                f"🏁 Última jornada del ciclo: {mostrar['fin_ciclo']}",
                "🆕 Época desde el "
                + (f"{epoca.astimezone(MADRID):%d/%m/%Y}" if epoca else "principio"),
            ]
            opciones = [
                _boton("🏁 Última jornada", "e:fin_ciclo"),
                _boton("🆕 Marcar reinicio", "o:reinicio"),
                _boton("↩️ Deshacer reinicio", "o:deshacer"),
            ]
        botones = [
            *_en_filas(opciones),
            [_boton("◀ Atrás", "n:ajustes"), _boton("🏠 Menú", MENU)],
        ]
        return "\n".join(lineas), botones

    def _opciones(self, cual: str) -> tuple[str, list[list[dict]]]:
        """Los botones para elegir un valor (o confirmar algo)."""
        menu = _MENU_DE_AJUSTE.get(cual, "ajustes")
        volver = [_boton("◀ Atrás", f"n:{menu}")]
        if cual == "silenciar":
            opciones = [_boton(t, f"v:silenciar:{k}") for k, t in ajustes.SILENCIOS]
            opciones.append(
                _boton("Hasta que lo quite", f"v:silenciar:{ajustes.SIEMPRE}")
            )
            if ajustes.silenciado_hasta(self.config, self.ahora()):
                opciones.append(_boton("🔔 Quitar el silencio", "v:silenciar:quitar"))
            texto = (
                "🔕 ¿Cuánto tiempo? Mientras tanto todo llega <b>sin sonido</b>, "
                "también lo urgente: el bot sigue trabajando y no te pierdes nada"
            )
            return texto, [*_en_filas(opciones), volver]
        if cual == "estilo":
            actual = perfil.estilo(self.config)
            lineas = ["🎯 <b>ESTILO DE JUEGO</b>"]
            botones = []
            for clave, (emoji, nombre, explicacion) in perfil.ESTILOS.items():
                marca = " ✅" if clave == actual else ""
                lineas.append(f"{emoji} <b>{nombre}</b>{marca}: {explicacion}")
                botones.append([_boton(f"{emoji} {nombre}", f"v:estilo:{clave}")])
            lineas.append(
                "<i>Cambia cuánto pide una puja para recomendarla y cuánto pesan "
                "los puntos frente al dinero. La reserva mínima no la toca.</i>"
            )
            return "\n".join(lineas), [*botones, volver]
        if cual == "pujas":
            opciones = [_boton(str(n), f"v:pujas:{n}") for n in ajustes.MAX_PUJAS]
            texto = "🛒 ¿Cuántas pujas enseña el informe? (🛒 Mercado las enseña todas)"
            return texto, [opciones, volver]
        if cual == "recordatorio":
            opciones = [
                _boton(f"A las {h}", f"v:recordatorio:{h.replace(':', '')}")
                for h in ajustes.RECORDATORIOS
            ]
            opciones.append(_boton("No", "v:recordatorio:no"))
            texto = (
                "🔁 ¿Te recuerdo, <b>sin sonido</b>, las pujas que cierran en el "
                "mercado de la tarde?"
            )
            return texto, [*_en_filas(opciones), volver]
        if cual == "reinicio":
            texto = (
                "🆕 ¿Se ha reiniciado la liga <b>ahora</b>? Empieza una época nueva "
                "(no se borra nada). El bot lo detecta solo cuando bajan los puntos de "
                "todos: esto es por si tu liga reinicia de otra forma"
            )
            si = _boton("✅ Sí, se ha reiniciado", "v:reinicio:si")
            return texto, [[si], volver]
        if cual == "deshacer":
            with self.abrir_bd() as bd:
                epoca = bd.inicio_epoca(self.ahora())
            if epoca is None:
                return "No hay ningún reinicio que deshacer", [volver]
            texto = (
                f"↩️ ¿Quitar el reinicio del {epoca.astimezone(MADRID):%d/%m/%Y %H:%M}? "
                "Vuelve a contar como la misma época"
            )
            return texto, [[_boton("✅ Sí, quitarlo", "v:deshacer:si")], volver]
        return "No conozco ese ajuste", [volver]

    def _elegido(self, clave: str, eleccion: str) -> str | None:
        """Guarda lo elegido con un botón; devuelve qué se ha hecho."""
        ahora = self.ahora()
        if clave == "silenciar" and eleccion in (
            *dict(ajustes.SILENCIOS),
            ajustes.SIEMPRE,
            "quitar",
        ):
            hasta = ajustes.silenciar(eleccion, ahora)
            self._guardar(("notificaciones", "silenciar_hasta"), hasta)
            return (
                "Avisos con sonido otra vez" if hasta is None else "Avisos silenciados"
            )
        if clave == "estilo" and eleccion in perfil.ESTILOS:
            self._guardar(("perfil",), eleccion)
            emoji, nombre, _ = perfil.ESTILOS[eleccion]
            return f"Estilo de juego: {emoji} {nombre}"
        if (
            clave == "pujas"
            and eleccion.isdigit()
            and int(eleccion) in ajustes.MAX_PUJAS
        ):
            self._guardar(("notificaciones", "max_pujas"), int(eleccion))
            return f"El informe enseñará {eleccion} pujas"
        horas = {h.replace(":", ""): h for h in ajustes.RECORDATORIOS}
        if clave == "recordatorio" and (eleccion == "no" or eleccion in horas):
            self._guardar(("horarios", "recordatorio"), horas.get(eleccion))
            if eleccion == "no":
                return "Sin recordatorio de pujas"
            return f"Recordatorio de pujas a las {horas[eleccion]}"
        if clave == "reinicio" and eleccion == "si":
            with self.abrir_bd() as bd:
                ultima = bd.ultima_epoca()
                # Un doble toque (o el botón de antes) no anota dos reinicios.
                if ultima and ahora - ultima["anotada_en"] < REINICIO_REPETIDO:
                    return "Ese reinicio ya estaba anotado"
                bd.anotar_epoca(ahora, "manual", ahora)
            return "Reinicio anotado: empieza una época nueva"
        if clave == "deshacer" and eleccion == "si":
            with self.abrir_bd() as bd:
                quitada = epocas.deshacer_epoca(bd, ahora, self.config)
            return "Reinicio quitado" if quitada else "No había ningún reinicio"
        return None

    def _escrito_ajuste(self, clave: str, texto: str) -> None:
        escrito = ajustes.ESCRITOS.get(clave)
        if escrito is None:
            self.esperando = None
            return
        try:
            nuevo = escrito.convertir(texto, self.config)
        except ValueError:
            menu = _MENU_DE_AJUSTE[clave]
            self.notifier.mandar(
                "No lo entiendo. " + escrito.pregunta, boton_volver(f"n:{menu}")
            )
            return
        self.esperando = None
        self._guardar(escrito.claves, nuevo)
        hecho = f"{escrito.nombre}: {escrito.mostrar(nuevo)}"
        self.notifier.mandar(*self._ajustes(_MENU_DE_AJUSTE[clave], hecho))

    def _guardar(self, claves: tuple[str, ...], valor: Any) -> None:
        """Guarda un ajuste y recarga la config (y el motor, que depende de ella)."""
        ajustes.guardar(claves, valor)
        self._recargar()
        log.info("Ajuste cambiado desde el menú: %s", ".".join(claves))

    def _recargar(self) -> None:
        if self.recargar is not None:
            self.config = self.recargar()
        self._cache = None

    def _ventas(self, cambiar: int | None = None) -> tuple[str, list[list[dict]]]:
        """🏷️ Ventas, con un botón por jugador para que el informe no lo repita (o para
        que lo vuelva a decir). `cambiar`: el que se acaba de pulsar."""
        ahora = self.ahora()
        with self.abrir_bd() as bd:
            r = self.resultado(bd)
            pendientes = mensajes.ventas_pendientes(r)
            calladas = bd.ventas_calladas(ahora)
            dias = self.config["notificaciones"]["callar_venta_dias"]
            for jid, _, accion in pendientes:
                if jid == cambiar:
                    ya = mensajes.callada(jid, accion, calladas)
                    hasta = None if ya else ahora + timedelta(days=dias)
                    bd.callar_venta(jid, accion, hasta)
                    calladas = bd.ventas_calladas(ahora)
        botones = [
            _boton(
                f"{'🔔' if mensajes.callada(jid, accion, calladas) else '🔕'} {nombre}",
                f"c:{jid}",
            )
            for jid, nombre, accion in pendientes
        ]
        volver = boton_volver(_submenu_de("s:ventas"))
        return mensajes.ventas(r, calladas), [*_en_filas(botones), *volver]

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
            r = self.resultado(bd)
        perfil = r.inputs.get("jugadores", {}).get(jugador_id)
        que_hacer = mensajes.veredicto(r, jugador_id)
        return mensajes.ficha_jugador(ficha, perfil, ahora, que_hacer)

    def _vender(self, texto: str) -> None:
        try:
            objetivo = a_euros(texto)
        except ValueError:
            objetivo = None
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
