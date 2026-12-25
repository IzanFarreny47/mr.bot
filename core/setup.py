"""Asistente de instalación: pide los secretos y las reglas de la liga.

Escribe `.env` (solo las tres claves que gestiona) y `config.yaml` (solo lo que
difiere de `config.example.yaml`). No escribe nada hasta el final, así que
cancelar con Ctrl+C no deja la configuración a medias. Nunca muestra los secretos.
"""

from __future__ import annotations

import getpass
import re
from collections.abc import Callable
from pathlib import Path

import requests
import yaml

from core.config import combinar_config
from core.paths import RAIZ, solo_mio
from logic.perfil import ESTILOS

PATRON_TOKEN_TELEGRAM = re.compile(r"\d+:[\w-]{30,}")
PATRON_FORMACION = re.compile(r"\d(-\d){2,3}")
PATRON_HORA = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
CLAVES_ENV = ("MISTER_REFRESH_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
CABECERA_CONFIG = (
    "# Solo contiene lo que difiere de config.example.yaml "
    "(generado por `python main.py setup`).\n"
)
COMO_COPIAR_LA_COOKIE = (
    "  El bot entra en Mister con tu sesión, sin tu contraseña. Para copiarla:",
    "    a) En el ordenador, abre https://mister.mundodeportivo.com en Chrome o Edge",
    "       con tu sesión iniciada y en la liga que quieras vigilar.",
    "    b) Pulsa F12 → pestaña Application (Aplicación) → Cookies → la web de Mister.",
    "       En Firefox: F12 → Almacenamiento → Cookies.",
    "    c) Copia el valor de `refresh-token` (empieza por ey) y pégalo aquí.",
    "  Vale como tu contraseña: no la compartas. Si cierras sesión en la web deja de",
    "  valer y hay que copiarla otra vez.",
)
COMO_CREAR_EL_BOT = (
    "  En Telegram, escribe a @BotFather, manda /newbot y sigue los pasos: al final te",
    "  da un token (123456:ABC...). Lo que pegues aquí no se ve en pantalla.",
)
API_TELEGRAM = "https://api.telegram.org/bot{token}/getUpdates"


# --- Funciones puras (se prueban sin entrada/salida) ---


def diferencias(base: dict, propia: dict) -> dict:
    """Las claves de `propia` que no están en `base` o tienen otro valor."""
    resultado = {}
    for clave, valor in propia.items():
        if isinstance(valor, dict) and isinstance(base.get(clave), dict):
            interno = diferencias(base[clave], valor)
            if interno:
                resultado[clave] = interno
        elif clave not in base or base[clave] != valor:
            resultado[clave] = valor
    return resultado


def leer_env(texto: str) -> dict[str, str]:
    """Pares CLAVE=valor de un .env (ignora comentarios y líneas vacías)."""
    valores = {}
    for linea in texto.splitlines():
        m = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*=\s*(.*?)\s*", linea)
        if m and not linea.lstrip().startswith("#"):
            valores[m.group(1)] = m.group(2).strip("\"'")
    return valores


def actualizar_env(texto: str, valores: dict[str, str]) -> str:
    """Cambia (o añade) solo esas claves y conserva el resto de líneas."""
    for clave, valor in valores.items():
        patron = re.compile(rf"(?m)^{re.escape(clave)}=.*$")
        linea = f"{clave}={valor}"
        if patron.search(texto):
            texto = patron.sub(lambda _m, linea=linea: linea, texto)
        else:
            texto = texto.rstrip("\n") + ("\n" if texto.strip() else "") + linea + "\n"
    return texto


def a_entero(texto: str) -> int:
    limpio = texto.strip().replace(".", "").replace(" ", "")
    return int(limpio)


def a_decimal(texto: str) -> float:
    return float(texto.strip().replace(",", "."))


def a_bool(texto: str) -> bool:
    t = texto.strip().lower()
    if t in ("s", "si", "sí", "y", "yes", "true", "1"):
        return True
    if t in ("n", "no", "false", "0"):
        return False
    raise ValueError("no es s/n")


def a_jornada_o_ninguna(texto: str) -> int | None:
    """Una jornada (1 o más), o "ninguna" (también "no" o "-") para None."""
    if texto.strip().lower() in ("ninguna", "ninguno", "no", "n", "-"):
        return None
    return entero_positivo(texto)


def a_lista(texto: str) -> list[str]:
    elementos = [e.strip().strip("\"'") for e in re.split(r"[,;\s]+", texto)]
    elementos = [e for e in elementos if e]
    if not elementos:
        raise ValueError("lista vacía")
    return elementos


def a_formaciones(texto: str) -> list[str]:
    lista = a_lista(texto)
    if not all(PATRON_FORMACION.fullmatch(f) for f in lista):
        raise ValueError("formación no válida")
    return lista


def a_horas(texto: str) -> list[str]:
    lista = a_lista(texto)
    if not all(PATRON_HORA.fullmatch(h) for h in lista):
        raise ValueError("hora no válida")
    return lista


def entero_positivo(texto: str) -> int:
    n = a_entero(texto)
    if n <= 0:
        raise ValueError("debe ser positivo")
    return n


def entero_no_negativo(texto: str) -> int:
    n = a_entero(texto)
    if n < 0:
        raise ValueError("no puede ser negativo")
    return n


def a_perfil(texto: str) -> str:
    t = texto.strip().lower()
    if t not in ESTILOS:
        raise ValueError("perfil desconocido")
    return t


def mostrar(valor) -> str:
    if isinstance(valor, bool):
        return "s" if valor else "n"
    if isinstance(valor, list):
        return ", ".join(str(v) for v in valor)
    return "ninguno" if valor is None else str(valor)


# --- Pasos interactivos ---


class _Cancelado(Exception):
    pass


def _preguntar(entrada, salida, texto, actual, convertir):
    """Pregunta hasta que la respuesta sea válida; Enter conserva `actual`."""
    while True:
        respuesta = entrada(f"{texto} [{mostrar(actual)}]: ").strip()
        if not respuesta:
            return actual
        try:
            return convertir(respuesta)
        except ValueError:
            salida("  No lo entiendo, prueba otra vez.")


def _probar_mister_real(token: str, config: dict) -> int | None:
    from core.api_client import MisterClient

    try:
        cliente = MisterClient(token, **config["api"])
        return sum(1 for m in cliente.get_clasificacion() if m.activo)
    except Exception:
        return None


def _chat_telegram_real(token: str) -> dict | None:
    # Los errores de requests llevan la URL, y la URL el token: no se propagan.
    try:
        r = requests.get(API_TELEGRAM.format(token=token), timeout=20)
        if r.status_code != 200:
            return None
        chats = [
            u["message"]["chat"]
            for u in r.json().get("result", [])
            if "message" in u and u["message"]["chat"].get("type") == "private"
        ]
    except (requests.RequestException, ValueError, KeyError):
        return None
    return chats[-1] if chats else None


def _paso_mister(entrada, secreto, salida, env, config, probar_mister):
    salida("\n1. Sesión de Mister")
    guardado = env.get("MISTER_REFRESH_TOKEN", "")
    marca = "ya guardado, Enter para mantenerlo" if guardado else "sin guardar"
    for linea in COMO_COPIAR_LA_COOKIE:
        salida(linea)
    token = secreto(f"Cookie refresh-token de Mister [{marca}]: ").strip()
    token = token or guardado
    if not token:
        salida("  Sin token: el bot no podrá leer Mister hasta que lo añadas.")
        return "", None
    activos = None
    try:
        activos = probar_mister(token, config)
    except Exception as e:
        salida(f"  Error al probar el token ({type(e).__name__}).")
    if activos is None:
        salida("  No se ha podido comprobar el token con Mister.")
        if not _preguntar(
            entrada, salida, "  ¿Continuar igualmente? (s/n)", False, a_bool
        ):
            raise _Cancelado
    else:
        salida(f"  Token válido: {activos} managers activos en la liga.")
    return token, activos


def _paso_telegram(entrada, secreto, salida, env, chat_telegram):
    salida("\n2. Telegram")
    for linea in COMO_CREAR_EL_BOT:
        salida(linea)
    guardado = env.get("TELEGRAM_BOT_TOKEN", "")
    marca = "ya guardado, Enter para mantenerlo" if guardado else "Enter para saltar"
    while True:
        token = secreto(f"Token del bot de @BotFather [{marca}]: ").strip() or guardado
        if not token or PATRON_TOKEN_TELEGRAM.fullmatch(token):
            break
        salida("  No parece un token de BotFather (123456:ABC...).")
    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    if not token:
        return "", chat_id
    while True:
        entrada("  Escríbele 'hola' a tu bot en Telegram y pulsa Enter aquí: ")
        chat = chat_telegram(token)
        if chat is not None:
            chat_id = str(chat["id"])
            salida("  Chat encontrado.")
            break
        salida("  El bot aún no tiene mensajes (o Telegram no responde).")
        if not _preguntar(entrada, salida, "  ¿Reintentar? (s/n)", True, a_bool):
            break
    return token, chat_id


def _paso_capitan(entrada, salida, tramos):
    descripcion = "; ".join(
        f"hasta {mostrar(t['valor_max'])} x{t['mult']}"
        if t["valor_max"] is not None
        else f"resto x{t['mult']}"
        for t in tramos
    )
    salida(f"  Capitán: {descripcion}")
    if not _preguntar(
        entrada, salida, "  ¿Cambiar los tramos del capitán? (s/n)", False, a_bool
    ):
        return tramos
    nuevos = []
    for i, tramo in enumerate(tramos, start=1):
        if tramo["valor_max"] is None:
            tope = None
        else:
            tope = _preguntar(
                entrada,
                salida,
                f"  Tramo {i}: valor máximo (€)",
                tramo["valor_max"],
                entero_positivo,
            )
        mult = _preguntar(
            entrada, salida, f"  Tramo {i}: multiplicador", tramo["mult"], a_decimal
        )
        nuevos.append({"valor_max": tope, "mult": mult})
    return nuevos


PREGUNTAS_LIGA = (
    ("dinero_por_punto", "€ por punto", entero_positivo),
    ("plantilla_max", "Jugadores máximos en plantilla", entero_positivo),
    ("formaciones", "Formaciones permitidas (separadas por comas)", a_formaciones),
    (
        "proteccion_clausula_dias",
        "Días de protección de la cláusula",
        entero_no_negativo,
    ),
    (
        "clausulas_bloqueo_horas",
        "Horas sin clausulazos antes de la jornada",
        entero_no_negativo,
    ),
    (
        "clausulazos_recibidos_max_dia",
        "Clausulazos recibidos máx. al día",
        entero_no_negativo,
    ),
    (
        "clausulazos_hechos_max_dia",
        "Clausulazos hechos máx. al día",
        entero_no_negativo,
    ),
    ("saldo_negativo_sin_puntos", "Saldo negativo = 0 puntos (s/n)", a_bool),
    (
        "fin_ciclo",
        "Última jornada antes de que la liga se reinicie ('ninguna': la temporada "
        "entera)",
        a_jornada_o_ninguna,
    ),
)


def _paso_reglas(entrada, salida, config, activos):
    salida("\n3. Reglas de la liga (Enter conserva el valor entre corchetes)")
    salida("  También se cambian después desde Telegram: /menu → Ajustes → Reglas.")
    liga = config["liga"]
    liga["managers"] = _preguntar(
        entrada,
        salida,
        "Managers en la liga",
        activos if activos is not None else liga["managers"],
        lambda t: _minimo(entero_positivo(t), 2),
    )
    for clave, texto, convertir in PREGUNTAS_LIGA:
        liga[clave] = _preguntar(entrada, salida, texto, liga[clave], convertir)
        if clave == "formaciones":
            liga["capitan"] = _paso_capitan(entrada, salida, liga["capitan"])
    config["horarios"]["mercados"] = _preguntar(
        entrada,
        salida,
        "Horas de los mercados (HH:MM, separadas por comas)",
        config["horarios"]["mercados"],
        a_horas,
    )


def _minimo(n: int, minimo: int) -> int:
    if n < minimo:
        raise ValueError("demasiado pequeño")
    return n


def _leer_yaml(ruta: Path) -> dict:
    if not ruta.exists():
        return {}
    return yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}


def asistente(
    *,
    entrada: Callable[[str], str] = input,
    secreto: Callable[[str], str] = getpass.getpass,
    salida: Callable[[str], None] = print,
    raiz: Path = RAIZ,
    probar_mister: Callable[[str, dict], int | None] = _probar_mister_real,
    chat_telegram: Callable[[str], dict | None] = _chat_telegram_real,
) -> int:
    """Pregunta y escribe `.env` y `config.yaml` al final. Devuelve el código."""
    ruta_env = raiz / ".env"
    ruta_config = raiz / "config.yaml"
    base = _leer_yaml(raiz / "config.example.yaml")
    config = combinar_config(base, _leer_yaml(ruta_config))
    config = yaml.safe_load(yaml.safe_dump(config))  # copia profunda
    texto_env = (
        ruta_env.read_text(encoding="utf-8")
        if ruta_env.exists()
        else (raiz / ".env.example").read_text(encoding="utf-8")
        if (raiz / ".env.example").exists()
        else ""
    )
    env = leer_env(texto_env) if ruta_env.exists() else {}

    salida("Asistente de instalación de Mister Bot (Ctrl+C para cancelar).")
    try:
        token_mister, activos = _paso_mister(
            entrada, secreto, salida, env, config, probar_mister
        )
        token_tg, chat_id = _paso_telegram(entrada, secreto, salida, env, chat_telegram)
        if "perfil" in config:
            salida("\n   Perfil de riesgo")
            config["perfil"] = _preguntar(
                entrada,
                salida,
                f"Estilo de juego ({' | '.join(ESTILOS)})",
                config["perfil"],
                a_perfil,
            )
        _paso_reglas(entrada, salida, config, activos)
    except (KeyboardInterrupt, EOFError, _Cancelado):
        salida("\nCancelado, no se ha guardado nada.")
        return 1

    valores = {
        "MISTER_REFRESH_TOKEN": token_mister,
        "TELEGRAM_BOT_TOKEN": token_tg,
        "TELEGRAM_CHAT_ID": chat_id,
    }
    ruta_env.write_text(
        actualizar_env(texto_env, {k: v for k, v in valores.items() if v}),
        encoding="utf-8",
    )
    solo_mio(ruta_env)
    propias = diferencias(base, config)
    ruta_config.write_text(
        CABECERA_CONFIG + yaml.safe_dump(propias, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    salida("\nListo.")
    salida(f"  Mister: {'token guardado' if token_mister else 'sin token'}")
    salida(f"  Telegram: {'configurado' if token_tg and chat_id else 'sin configurar'}")
    salida(f"  Cambios respecto a config.example.yaml: {len(propias)} secciones")
    salida("\nSiguientes pasos:")
    salida(
        "  1. python main.py backfill   (el histórico y los datos de tu liga; ~30 min)"
    )
    salida("  2. Déjalo funcionando solo: deploy/README.md. Para probarlo ya, en dos")
    salida("     terminales: python main.py servicio  y  python main.py escuchar")
    salida("  3. Escribe /start a tu bot en Telegram: ahí se ajusta el resto")
    return 0
