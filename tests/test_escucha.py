from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from core import escucha
from core.ajustes import a_euros
from core.escucha import Escucha, botones_menu
from core.notifier import LIMITE, ErrorTelegram
from tests.builders import CONFIG_MODELOS as CONFIG

AHORA = datetime(2026, 11, 7, 12, tzinfo=UTC)


def cargar_config_prueba():
    """La config de los tests con lo guardado en ajustes.yaml encima."""
    from core import ajustes
    from core.config import combinar_config
    from logic.perfil import aplicar_perfil

    perfiles = {"perfiles": {"conservador": {"umbrales": 2.0}}}
    return aplicar_perfil(combinar_config({**CONFIG, **perfiles}, ajustes.leer()))


class TelegramFalso:
    chat_id = "42"

    def __init__(self, novedades=(), pendientes=()):
        self.salida: list[tuple[str, str, list | None]] = []
        self.novedades = list(novedades)
        self.pendientes = list(pendientes)  # lo que llegó con el proceso parado
        self.botones_respondidos = []
        self.avisos: list[str | None] = []

    def mandar(self, texto, botones=None):
        self.salida.append(("mandar", texto, botones))
        return 1

    def editar(self, mensaje_id, texto, botones=None):
        self.salida.append(("editar", texto, botones))

    def responder_boton(self, boton_id, texto=None):
        self.botones_respondidos.append(boton_id)
        self.avisos.append(texto)

    def poner_comandos(self, comandos):
        pass

    def actualizaciones(self, desde, espera):
        if espera == 0:
            pendientes, self.pendientes = self.pendientes, []
            return pendientes
        if not self.novedades:
            raise ErrorTelegram("sin red")
        return [self.novedades.pop(0)]

    def textos(self):
        return [t for _, t, _ in self.salida]


class BdFalsa:
    def __init__(self):
        self.calladas = {}
        self.ejecucion = {
            "tipo": "informe",
            "fin": AHORA,
            "estado": "ok",
            "error": None,
        }

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def ultima_ejecucion(self):
        return self.ejecucion

    def ultima_recogida_buena(self):
        return self.ejecucion["fin"] if self.ejecucion else None

    def liga(self):
        return {"id_community": 1}

    def liga_bien_segun_recogidas(self):
        return True

    def inicio_epoca(self, ahora):
        return None

    def jornadas_todas(self):
        return []

    def callar_venta(self, jid, accion, hasta):
        if hasta is None:
            self.calladas.pop((jid, accion))
        else:
            self.calladas[jid, accion] = hasta

    def ventas_repetidas(self, ahora, dias):
        return set()

    def ventas_calladas(self, ahora):
        return {j for j, hasta in self.calladas.items() if hasta > ahora}

    def buscar_jugadores(self, texto):
        todos = [
            {"id": 1, "nombre": "Pedri", "posicion": "MED", "equipo": "Barcelona"},
            {"id": 2, "nombre": "Pedro Díaz", "posicion": "MED", "equipo": "X"},
        ]
        return [j for j in todos if texto.lower() in j["nombre"].lower()]

    def ficha_jugador(self, jid, ahora):
        return {
            "id": jid,
            "nombre": "Pedri",
            "posicion": "MED",
            "equipo": "Barcelona",
            "valores": [],
            "puntos": [],
            "dueno": None,
            "mercado": None,
        }


def _escucha(telegram=None, bd=None):
    llamadas = []
    bd = bd or BdFalsa()

    def recomendar(config, b, ahora, objetivo=None, guardar=True):
        assert guardar is False  # el menú nunca guarda recomendaciones
        llamadas.append(objetivo)
        return SimpleNamespace(
            precio=None, alertas=["sin datos"], once=None, inputs={}, fecha_corte=AHORA
        )

    e = Escucha(
        telegram or TelegramFalso(),
        lambda: bd,
        CONFIG,
        recomendar,
        lambda r, objetivo: f"plan para {objetivo}",
        recargar=lambda: cargar_config_prueba(),
        ahora=lambda: AHORA,
    )
    return e, llamadas


def _mensaje(texto, chat=42, cuando=AHORA):
    return {
        "update_id": 1,
        "message": {
            "message_id": 5,
            "chat": {"id": chat},
            "date": int(cuando.timestamp()),
            "text": texto,
        },
    }


def _boton(dato, chat=42):
    return {
        "update_id": 2,
        "callback_query": {
            "id": "b1",
            "data": dato,
            "message": {"message_id": 5, "chat": {"id": chat}},
        },
    }


def test_menu_manda_los_submenus():
    e, _ = _escucha()
    e.atender(_mensaje("/menu"))
    ((tipo, texto, botones),) = e.notifier.salida
    assert tipo == "mandar" and "MENÚ" in texto
    datos = {b["callback_data"] for fila in botones for b in fila}
    assert datos == {"n:hoy", "n:consultar", "n:ajustes", "n:bot", "s:estado"}
    assert all(len(fila) <= 2 for fila in botones_menu())


def test_un_submenu_y_volver_a_el():
    e, _ = _escucha()
    e.atender(_boton("n:hoy"))
    _, texto, botones = e.notifier.salida[-1]
    datos = [b["callback_data"] for fila in botones for b in fila]
    assert "HOY" in texto and "s:mercado" in datos and datos[-1] == "m"
    e.atender(_boton("s:mercado"))
    atras = [b["callback_data"] for b in e.notifier.salida[-1][2][0]]
    assert atras == ["n:hoy", "m"]  # ◀ Atrás al submenú y 🏠 Menú


def test_sin_terminar_la_configuracion_todo_lleva_candado():
    bd = BdFalsa()
    bd.liga_bien_segun_recogidas = lambda: None  # aún no ha recogido nada
    e, llamadas = _escucha(bd=bd)
    e.atender(_mensaje("/menu"))
    _, texto, botones = e.notifier.salida[-1]
    etiquetas = [b["text"] for fila in botones for b in fila]
    assert "Configurar" in texto and "⚙️ Configurar" in etiquetas
    assert all(t.startswith("🔒") for t in etiquetas[:2])
    assert "⚙️ Ajustes ▸" in etiquetas  # ajustar no necesita datos: sin candado
    salida = len(e.notifier.salida)
    for dato in ("l", "s:mercado", "p:jugador", "n:hoy"):
        e.atender(_boton(dato))
    assert len(e.notifier.salida) == salida and llamadas == []  # no hace nada
    assert e.notifier.avisos[-1].startswith("🔒")
    e.atender(_boton("s:configurar"))
    assert "primera recogida" in e.notifier.textos()[-1]
    e.atender(_boton("s:estado"))  # el estado sí se puede ver
    assert "ESTADO" in e.notifier.textos()[-1]


def test_con_la_sesion_en_otra_liga_tambien_hay_candado():
    bd = BdFalsa()
    bd.liga_bien_segun_recogidas = lambda: False
    e, _ = _escucha(bd=bd)
    e.atender(_boton("s:configurar"))
    assert "otra liga" in e.notifier.textos()[-1]
    assert e.bloqueado("s:once")


def test_lo_que_se_escribe_tambien_respeta_el_candado():
    bd = BdFalsa()
    e, llamadas = _escucha(bd=bd)
    e.atender(_boton("p:vender"))
    bd.liga_bien_segun_recogidas = lambda: False  # la sesión se va a otra liga
    e.escrito("5M")
    assert llamadas == [] and e.esperando is None
    assert e.notifier.textos()[-1].startswith("🔒")


def test_un_menu_viejo_con_candado_se_rehace_si_ya_esta_listo():
    e, _ = _escucha()
    e.atender(_boton("l"))
    assert e.notifier.avisos[-1] is None  # sin aviso de candado
    _, texto, botones = e.notifier.salida[-1]
    assert "MENÚ" in texto and not botones[0][0]["text"].startswith("🔒")


def test_si_las_recogidas_fallan_lo_dice():
    bd = BdFalsa()
    bd.liga_bien_segun_recogidas = lambda: None
    bd.ejecucion = {**bd.ejecucion, "estado": "error", "error": "ContratoRoto: x"}
    e, _ = _escucha(bd=bd)
    e.atender(_boton("s:configurar"))
    assert "han fallado" in e.notifier.textos()[-1]


def test_solo_contesta_a_su_chat():
    e, _ = _escucha()
    e.atender(_mensaje("/menu", chat=666))
    e.atender(_boton("s:once", chat=666))
    assert e.notifier.salida == []


def test_lo_de_cuando_estaba_parado_se_descarta():
    hace_rato = AHORA - timedelta(hours=1)
    viejo = {**_mensaje("/menu", cuando=hace_rato), "update_id": 7}
    telegram = TelegramFalso([{**_mensaje("/ayuda"), "update_id": 8}], [viejo])
    e, _ = _escucha(telegram)
    vueltas = iter([False, True])
    e.bucle(parar=lambda: next(vueltas), dormir=lambda s: None)
    assert len(telegram.salida) == 1 and "MENÚ" not in telegram.textos()[0]


def test_un_start_escrito_mientras_arrancaba_si_se_contesta():
    class Telegram(TelegramFalso):
        def actualizaciones(self, desde, espera):
            if espera:
                self.desde = desde
            return super().actualizaciones(desde, espera)

    boton = {**_boton("v:reinicio:si"), "update_id": 6}
    start = {**_mensaje("/start"), "update_id": 7}
    telegram = Telegram([start], [boton, start])
    e, _ = _escucha(telegram)
    vueltas = iter([False, True])
    e.bucle(parar=lambda: next(vueltas), dormir=lambda s: None)
    assert telegram.desde == 7  # el botón de antes no se obedece; el /start, sí
    assert len(telegram.salida) == 1 and "CONFIGURACIÓN" in telegram.textos()[0]


def test_si_falla_quitar_el_relojito_el_boton_funciona_igual():
    telegram = TelegramFalso()

    def falla(boton_id, texto=None):
        raise ErrorTelegram("query is too old")

    telegram.responder_boton = falla
    e, _ = _escucha(telegram)
    e.atender(_boton("s:estado"))
    assert "ESTADO" in telegram.textos()[-1]


def test_un_boton_edita_el_mensaje_y_el_motor_se_reutiliza_hasta_otra_recogida():
    bd = BdFalsa()
    e, llamadas = _escucha(bd=bd)
    e.atender(_boton("s:mercado"))
    e.atender(_boton("s:once"))
    assert [t for t, _, _ in e.notifier.salida] == ["editar", "editar"]
    assert e.notifier.botones_respondidos == ["b1", "b1"]
    assert llamadas == [None]  # una sola vez
    bd.ejecucion = {**bd.ejecucion, "fin": AHORA + timedelta(hours=1)}
    e.atender(_boton("s:ventas"))
    assert llamadas == [None, None]
    # Sin recogida nueva, también se rehace pasado un rato (depende de la hora).
    e.ahora = lambda: AHORA + escucha.VIGENCIA_MOTOR + timedelta(minutes=1)
    e.atender(_boton("s:ventas"))
    assert llamadas == [None, None, None]


def test_lo_largo_se_manda_aparte_troceado():
    e, _ = _escucha()
    e.responder(5, "x\n" * LIMITE, [[{"text": "🏠", "callback_data": "m"}]])
    tipos = [t for t, _, _ in e.notifier.salida]
    assert "editar" not in tipos and len(tipos) >= 2
    assert e.notifier.salida[-1][2] is not None  # el botón, en el último


def test_buscar_un_jugador():
    e, _ = _escucha()
    e.atender(_boton("p:jugador"))
    assert e.esperando == "jugador"
    e.escrito("pedr")  # dos: elige con botones
    assert "¿Cuál" in e.notifier.textos()[-1]
    datos = [b["callback_data"] for fila in e.notifier.salida[-1][2] for b in fila]
    assert datos[:2] == ["j:1", "j:2"]
    e.escrito("pedri")  # uno: su ficha
    assert "Pedri" in e.notifier.textos()[-1] and e.esperando is None
    e.atender(_boton("p:jugador"))
    e.escrito("nadie")
    assert "No encuentro" in e.notifier.textos()[-1]


def test_vender_para_un_importe():
    e, llamadas = _escucha()
    e.atender(_boton("p:vender"))
    e.escrito("no sé")
    assert "No entiendo" in e.notifier.textos()[-1] and e.esperando == "vender"
    e.escrito("5,5M")
    assert "plan para 5500000" in e.notifier.textos()[-1]
    assert llamadas == [5_500_000] and e.esperando is None


def test_texto_sin_menu_responde_la_ayuda():
    e, _ = _escucha()
    e.escrito("ok")
    assert "/menu" in e.notifier.textos()[-1]


def test_escribir_un_nombre_sin_pulsar_nada_abre_la_ficha():
    e, _ = _escucha()
    e.escrito("pedri")
    assert "Pedri" in e.notifier.textos()[-1]
    e.escrito("nadie")
    assert "No encuentro" in e.notifier.textos()[-1]


@pytest.mark.parametrize(
    ("texto", "euros"),
    [
        ("5M", 5_000_000),
        ("5,5 m", 5_500_000),
        ("500k", 500_000),
        ("5.000.000", 5_000_000),
        ("5000000 €", 5_000_000),
        ("0", None),
        ("cinco", None),
        ("5,5", None),  # ¿millones? no se adivina
        ("300", None),
        ("1.5", None),
    ],
)
def test_importes(texto, euros):
    if euros is None:
        with pytest.raises(ValueError):
            a_euros(texto)
    else:
        assert a_euros(texto) == euros


def test_el_bucle_sigue_si_falla_telegram_o_un_mensaje(monkeypatch):
    telegram = TelegramFalso([_mensaje("/menu")])
    e, _ = _escucha(telegram)
    vueltas = iter([False, False, True])
    pausas = []
    e.bucle(parar=lambda: next(vueltas), dormir=pausas.append)
    assert any("MENÚ" in t for t in telegram.textos())
    assert pausas == [escucha.PAUSA_ERROR_S]  # la segunda vuelta, sin red

    def roto(*a):
        raise RuntimeError("bd rota")

    telegram = TelegramFalso([_mensaje("/menu")])
    e, _ = _escucha(telegram)
    monkeypatch.setattr(e, "escrito", roto)
    vueltas = iter([False, True])
    e.bucle(parar=lambda: next(vueltas), dormir=lambda s: None)
    assert "No he podido" in telegram.textos()[-1]


def test_sin_red_al_arrancar_no_obedece_botones_viejos():
    telegram = TelegramFalso([_mensaje("/menu")], pendientes=[_mensaje("viejo")])
    originales, fallos = telegram.actualizaciones, [ErrorTelegram("sin red")]

    def actualizaciones(desde, espera):
        if fallos:
            raise fallos.pop()
        return originales(desde, espera)

    telegram.actualizaciones = actualizaciones
    e, _ = _escucha(telegram)
    atendidos = []
    e.atender = atendidos.append
    vueltas = iter([False, False, True])
    e.bucle(parar=lambda: next(vueltas), dormir=lambda s: None)
    assert telegram.pendientes == []  # el viejo, descartado
    assert [n["message"]["text"] for n in atendidos] == ["/menu"]


def test_ajustes_silenciar_y_quitar():
    e, _ = _escucha()
    e.atender(_boton("n:avisos"))
    assert "Sin silenciar" in e.notifier.textos()[-1]
    e.atender(_boton("o:silenciar"))
    datos = [b["callback_data"] for fila in e.notifier.salida[-1][2] for b in fila]
    assert "v:silenciar:2h" in datos and "v:silenciar:quitar" not in datos
    e.atender(_boton("v:silenciar:2h"))
    texto = e.notifier.textos()[-1]
    assert "✅ Avisos silenciados" in texto and "hasta el 07/11 15:00" in texto
    assert e.config["notificaciones"]["silenciar_hasta"].startswith("2026-11-07T14:00")
    e.atender(_boton("v:silenciar:quitar"))
    assert "Sin silenciar" in e.notifier.textos()[-1]


def test_ajuste_escrito_valida_y_guarda():
    e, llamadas = _escucha()
    e.atender(_boton("e:reserva"))
    assert e.esperando == "e:reserva"
    e.escrito("muchísimo")
    assert e.notifier.textos()[-1].startswith("No lo entiendo")
    e.escrito("1,5M")
    assert "✅ Reserva mínima: 1,5M" in e.notifier.textos()[-1]
    assert e.config["mercado"]["reserva_minima"] == 1_500_000
    assert e.esperando is None
    e.atender(_boton("e:fin_ciclo"))
    e.escrito("40")  # pasada la temporada
    assert e.notifier.textos()[-1].startswith("No lo entiendo")
    e.escrito("ninguna")
    assert e.config["liga"]["fin_ciclo"] is None


def test_ajustes_sin_candado():
    bd = BdFalsa()
    bd.liga_bien_segun_recogidas = lambda: None  # aún no ha recogido nada
    e, _ = _escucha(bd=bd)
    for dato in ("n:ajustes", "n:juego", "o:pujas", "v:pujas:8"):
        assert not e.bloqueado(dato)
    e.atender(_boton("v:pujas:8"))
    assert e.config["notificaciones"]["max_pujas"] == 8


def test_marcar_y_deshacer_un_reinicio():
    bd = BdFalsa()
    bd.epocas = []
    bd.inicio_epoca = lambda ahora: max(bd.epocas, default=None)
    bd.anotar_epoca = lambda inicio, origen, anotada: bd.epocas.append(inicio)
    bd.ultima_epoca = lambda: (
        {"inicio": bd.epocas[-1], "anotada_en": bd.epocas[-1]} if bd.epocas else None
    )
    e, _ = _escucha(bd=bd)
    e.atender(_boton("o:deshacer"))
    assert "No hay ningún reinicio" in e.notifier.textos()[-1]
    e.atender(_boton("o:reinicio"))
    e.atender(_boton("v:reinicio:si"))
    assert bd.epocas == [AHORA] and "Reinicio anotado" in e.notifier.textos()[-1]
    e.atender(_boton("v:reinicio:si"))  # doble toque: no anota otro
    assert bd.epocas == [AHORA] and "ya estaba anotado" in e.notifier.textos()[-1]
    # Con la sesión en otra liga, no se puede marcar.
    bd.liga_bien_segun_recogidas = lambda: False
    assert e.bloqueado("v:reinicio:si") and not e.bloqueado("v:pujas:5")


def test_un_ajuste_desconocido_vuelve_a_ajustes():
    e, _ = _escucha()
    e.atender(_boton("v:nada:1"))
    assert "AJUSTES" in e.notifier.textos()[-1]


def test_elegir_el_estilo_de_juego():
    e, _ = _escucha()
    e.atender(_boton("n:juego"))
    assert "Ganar la liga" in e.notifier.textos()[-1]
    e.atender(_boton("o:estilo"))
    datos = [b["callback_data"] for fila in e.notifier.salida[-1][2] for b in fila]
    assert "v:estilo:conservador" in datos
    e.atender(_boton("v:estilo:conservador"))
    assert "✅ Estilo de juego: 🛡️ Conservador" in e.notifier.textos()[-1]
    assert e.config["perfil"] == "conservador"
    # Y llega al motor: los umbrales de compra, el doble.
    base = CONFIG["mercado"]["umbral_compra_clara"]
    assert e.config["mercado"]["umbral_compra_clara"] == 2 * base
    e.atender(_boton("v:estilo:kamikaze"))  # uno que no existe: no se guarda
    assert e.config["perfil"] == "conservador"


def _datos(e):
    return [b["callback_data"] for fila in e.notifier.salida[-1][2] for b in fila]


def _escucha_directa(**cambios):
    """Como `_escucha`, pero lo que iría en otro hilo se hace en el momento."""
    e, _ = _escucha(bd=cambios.pop("bd", None))
    e.lanzar = lambda trabajo: trabajo()
    for clave, valor in cambios.items():
        setattr(e, clave, valor)
    return e


def test_las_reglas_se_ven_y_se_cambian_desde_el_menu():
    from core import ajustes

    e, _ = _escucha()
    e.atender(_boton("n:reglas"))
    assert "REGLAS DE LA LIGA" in e.notifier.textos()[-1]
    assert {f"e:{k}" for k in ajustes.REGLAS} < set(_datos(e))
    e.atender(_boton("e:r_capitan"))
    e.escrito("5M x3, resto")
    assert e.notifier.textos()[-1].startswith("No lo entiendo")
    e.escrito("4M x3, resto x1,5")
    assert e.config["liga"]["capitan"] == [
        {"valor_max": 4_000_000, "mult": 3.0},
        {"valor_max": None, "mult": 1.5},
    ]
    assert "4M" in e.notifier.textos()[-1] and "n:ajustes" in _datos(e)


@pytest.mark.parametrize(
    ("clave", "malo", "bueno", "valor"),
    [
        ("r_punto", "cien", "100k", 100_000),
        ("r_punto", "", "0", 0),
        ("r_plantilla", "5", "25", 25),
        ("r_formaciones", "4-4-3", "4-4-2, 3-4-3, 4-4-2", ["4-4-2", "3-4-3"]),
        ("r_proteccion", "-1", "0", 0),
        ("r_bloqueo", "1000", "24", 24),
        ("r_recibidos", "x", "1", 1),
        ("r_hechos", "x", "3", 3),
        ("r_mercados", "25:00", "17:00, 05:00", ["05:00", "17:00"]),
        ("r_capitan", "resto x1, 5M x3", "resto x2", [{"valor_max": None, "mult": 2}]),
        ("r_capitan", "10M x2, 5M x3, resto x1", "5M x3 resto x1", None),
    ],
)
def test_cada_regla_valida_lo_escrito(clave, malo, bueno, valor):
    from core.ajustes import REGLAS

    with pytest.raises(ValueError):
        REGLAS[clave].convertir(malo, CONFIG)
    nuevo = REGLAS[clave].convertir(bueno, CONFIG)
    assert valor is None or nuevo == valor
    assert REGLAS[clave].mostrar(nuevo)


def test_recoger_ahora_edita_el_mensaje_al_acabar_y_va_de_una_en_una():
    e = _escucha_directa(recoger=lambda: "✅ Datos al día")
    e.atender(_boton("a:recoger"))
    assert [t[:1] for t in e.notifier.textos()] == ["⏳", "✅"]
    trabajos = []
    e.lanzar = trabajos.append  # se queda en marcha
    e.atender(_boton("a:recoger"))
    e.atender(_boton("a:modelos"))
    assert len(trabajos) == 1 and "Aún estoy con" in e.notifier.textos()[-1]
    trabajos[0]()
    assert e._ocupado is None


def test_si_la_accion_falla_lo_dice_y_se_puede_repetir():
    def falla():
        raise RuntimeError("x")

    e = _escucha_directa(recoger=falla)
    e.atender(_boton("a:recoger"))
    assert e.notifier.textos()[-1].startswith("⚠️") and e._ocupado is None

    def sin_hilo(trabajo):
        raise RuntimeError("no hay hilos")

    e.lanzar = sin_hilo
    with pytest.raises(RuntimeError):
        e.atender(_boton("a:recoger"))
    assert e._ocupado is None


def test_la_primera_recogida_se_puede_pedir_con_candado():
    bd = BdFalsa()
    bd.liga_bien_segun_recogidas = lambda: None
    e = _escucha_directa(bd=bd, recoger=lambda: "✅ Datos al día")
    e.atender(_boton("s:configurar"))
    assert "a:recoger" in _datos(e)
    assert not e.bloqueado("a:recoger") and not e.bloqueado("n:reglas")
    assert e.bloqueado("a:modelos") and e.bloqueado("v:modelos:aplicar")


def test_modelos_ver_aplicar_y_deshacer():
    from core.recalibracion import Revision

    propuesta = {
        "rivales": {"q_base": [0.1, 0.2, 0.3], "calibrado_hasta": "2026-11-07"}
    }
    revisiones = [Revision("M5", "propuesta", "compran más de lo que dice")]
    e = _escucha_directa(proponer=lambda bd, config, ahora: (revisiones, propuesta))
    antes = e.config["rivales"]["q_base"]
    e.atender(_boton("a:modelos"))
    assert "0.1, 0.2, 0.3" in e.notifier.textos()[-1]
    assert "v:modelos:aplicar" in _datos(e)
    assert "v:modelos:deshacer" not in _datos(e)
    e.atender(_boton("v:modelos:aplicar"))
    assert e.config["rivales"]["q_base"] == [0.1, 0.2, 0.3]
    e.atender(_boton("v:modelos:aplicar"))  # doble toque
    assert "ya no vale" in e.notifier.textos()[-1]
    e.atender(_boton("a:modelos"))
    assert "v:modelos:deshacer" in _datos(e)
    e.atender(_boton("v:modelos:deshacer"))
    assert e.config["rivales"]["q_base"] == antes
    e.atender(_boton("v:modelos:deshacer"))
    assert "No había nada" in e.notifier.textos()[-1]


def test_todos_los_botones_caben_en_lo_que_admite_telegram():
    e, _ = _escucha()
    for dato in ("m", "n:hoy", "n:bot", "n:reglas", "n:avisos", "o:silenciar"):
        e.atender(_boton(dato))
        assert all(len(d.encode()) <= 64 for d in _datos(e))


def test_no_me_lo_repitas_se_pone_y_se_quita(monkeypatch):
    from logic import mensajes

    monkeypatch.setattr(mensajes, "ventas_pendientes", lambda r: [(7, "Uno", "vender")])
    bd = BdFalsa()
    e, _ = _escucha(bd=bd)
    e.atender(_boton("s:ventas"))
    assert e.notifier.salida[-1][2][0][0] == {
        "text": "🔕 Uno",
        "callback_data": "c:7",
    }
    e.atender(_boton("c:7"))
    assert bd.calladas == {(7, "vender"): AHORA + timedelta(days=14)}
    assert e.notifier.salida[-1][2][0][0]["text"] == "🔔 Uno"
    e.atender(_boton("c:7"))
    assert bd.calladas == {}


def test_el_recordatorio_se_enciende_y_se_apaga_desde_avisos():
    e, _ = _escucha()
    e.atender(_boton("o:recordatorio"))
    assert "v:recordatorio:1600" in str(e.notifier.salida[-1][2])
    e.atender(_boton("v:recordatorio:1600"))
    assert e.config["horarios"]["recordatorio"] == "16:00"
    assert "🔁 Recordatorio de pujas: 16:00" in e.notifier.textos()[-1]
    e.atender(_boton("v:recordatorio:no"))
    assert e.config["horarios"]["recordatorio"] is None
    e.atender(_boton("v:recordatorio:9999"))  # un botón inventado no guarda nada
    assert e.config["horarios"]["recordatorio"] is None


def test_el_radar_sin_datos_no_rompe():
    e, _ = _escucha()
    e.atender(_boton("s:radar"))
    assert "Aún no hay datos" in e.notifier.textos()[-1]


def test_el_informe_del_menu_tampoco_repite_lo_callado(monkeypatch):
    from logic import mensajes

    bd, visto = BdFalsa(), {}
    bd.calladas = {(7, "vender"): AHORA + timedelta(days=1)}
    monkeypatch.setattr(mensajes, "informe", lambda r, c, **k: str(visto.update(k)))
    e, _ = _escucha(bd=bd)
    e.atender(_boton("s:informe"))
    assert visto == {"repetidas": set(), "calladas": {(7, "vender")}}


def test_tras_el_backfill_sigue_faltando_la_primera_recogida():
    bd = BdFalsa()
    bd.ultima_recogida_buena = lambda: None  # la liga está bien, pero no hay datos
    e, _ = _escucha(bd=bd)
    assert e.bloqueado("s:once")
    e.atender(_boton("s:configurar"))
    assert "primera recogida" in e.notifier.textos()[-1]


def test_start_guia_los_primeros_pasos():
    bd = BdFalsa()
    bd.ultima_recogida_buena = lambda: None
    hecha = []

    def recoger():
        hecha.append(1)
        bd.ultima_recogida_buena = lambda: AHORA
        return "✅ Datos al día"

    e = _escucha_directa(bd=bd, recoger=recoger)
    e.atender(_mensaje("/start"))
    revisar = {"n:reglas", "n:juego", "n:avisos"}
    assert "Falta" in e.notifier.textos()[-1]
    assert {"a:recoger", *revisar} <= set(_datos(e))
    # La primera recogida enseña lo siguiente; las demás, no.
    e.atender(_boton("a:recoger"))
    assert hecha and revisar <= set(_datos(e))
    assert "Datos al día" in e.notifier.textos()[-1]
    assert "Reglas" in e.notifier.textos()[-1]
    e.atender(_boton("a:recoger"))
    assert not revisar & set(_datos(e))
    e.atender(_mensaje("/start"))  # ya listo: sin pedir otra recogida
    assert "a:recoger" not in _datos(e) and revisar <= set(_datos(e))


def test_si_la_primera_recogida_falla_no_dice_que_esta_listo():
    bd = BdFalsa()
    bd.ultima_recogida_buena = lambda: None
    e = _escucha_directa(bd=bd, recoger=lambda: "⚠️ Mister no ha contestado bien")
    e.atender(_boton("a:recoger"))
    assert e.notifier.textos()[-1] == "⚠️ Mister no ha contestado bien"
