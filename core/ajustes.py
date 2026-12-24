"""Ajustes que se cambian desde el menú de Telegram (⚙️ Ajustes).

Se guardan en `DATA_DIR/ajustes.yaml`, que se aplica encima de `config.yaml` (y este
encima de `config.example.yaml`): así el menú no reescribe el `config.yaml` del
usuario ni pierde sus comentarios. Solo lo que tiene sentido para un jugador; los
parámetros de los modelos se cambian al recalibrar, con datos.

Nada de esto toca Mister: es la configuración del bot en este equipo.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from core.paths import data_dir
from core.setup import (
    a_formaciones,
    a_horas,
    entero_no_negativo,
)
from core.tiempo import MADRID
from logic.formato import corto, mult

log = logging.getLogger(__name__)

ARCHIVO = "ajustes.yaml"
SIEMPRE = "siempre"  # silenciar hasta que se quite


def ruta_ajustes() -> Path:
    return data_dir() / ARCHIVO


def leer(ruta: Path | None = None) -> dict:
    """Lo guardado; vacío si no hay o si el archivo está roto (editado a mano): un
    ajustes.yaml roto no puede tumbar el bot ni el menú que lo arregla."""
    ruta = ruta or ruta_ajustes()
    if not ruta.exists():
        return {}
    try:
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        log.warning("%s no se puede leer (se ignora): %s", ruta.name, e)
        return {}
    if datos is not None and not isinstance(datos, dict):
        log.warning("%s no tiene la forma esperada (se ignora)", ruta.name)
        return {}
    return datos or {}


def guardar(claves: tuple[str, ...], valor: Any, ruta: Path | None = None) -> None:
    """Pone `valor` en `claves` (p. ej. ("mercado", "reserva_minima")). None también
    se guarda (en `liga.fin_ciclo` significa "la temporada entera"; en
    `silenciar_hasta`, sin silenciar): así gana a lo que diga `config.yaml`.
    Escritura atómica."""
    ruta = ruta or ruta_ajustes()
    datos = leer(ruta)
    nivel = datos
    for clave in claves[:-1]:
        nivel = nivel.setdefault(clave, {})
    nivel[claves[-1]] = valor
    _escribir(datos, ruta)


def _escribir(datos: dict, ruta: Path) -> None:
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(
        "# Lo cambiado desde el menú de Telegram (⚙️ Ajustes). Va encima de "
        "config.yaml.\n" + yaml.safe_dump(datos, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    temporal.replace(ruta)


def quitar(claves: tuple[str, ...], ruta: Path | None = None) -> bool:
    """Quita lo guardado en `claves`: vuelve a mandar `config.yaml`. Dice si había."""
    ruta = ruta or ruta_ajustes()
    datos = leer(ruta)
    nivel = valor(datos, claves[:-1]) if len(claves) > 1 else datos
    if not isinstance(nivel, dict) or claves[-1] not in nivel:
        return False
    del nivel[claves[-1]]
    _escribir(datos, ruta)
    return True


def valor(config: dict, claves: tuple[str, ...]) -> Any:
    nivel: Any = config
    for clave in claves:
        if not isinstance(nivel, dict) or clave not in nivel:
            return None
        nivel = nivel[clave]
    return nivel


# --- Conversiones (texto escrito → valor; ValueError si no vale) -----------------


def a_hora(texto: str) -> str:
    coincide = re.fullmatch(r"(\d{1,2})[:.h]?(\d{2})?", texto.strip().lower())
    if coincide is None:
        raise ValueError("no es una hora")
    horas, minutos = int(coincide[1]), int(coincide[2] or 0)
    if horas > 23 or minutos > 59:
        raise ValueError("no es una hora")
    return f"{horas:02d}:{minutos:02d}"


def a_franja(texto: str) -> list[str]:
    partes = re.split(r"\s*(?:-|–|a|hasta)\s*", texto.strip().lower())
    if len(partes) != 2:
        raise ValueError("no es una franja")
    return [a_hora(partes[0]), a_hora(partes[1])]


def a_euros(texto: str) -> int:
    """ "5M", "5,5 M", "500k", "5.000.000" o "5000000" en euros. Sin M ni k son euros
    enteros: "5,5" o "300" (¿millones?) no se aceptan, para no adivinar."""
    t = texto.strip().lower().replace(" ", "").replace("€", "")
    coincide = re.fullmatch(r"(\d[\d.,]*)(m|k)?", t)
    if coincide is None:
        raise ValueError("no es un importe")
    numero, sufijo = coincide.groups()
    if sufijo is None:  # euros: los puntos y comas solo separan miles
        if not re.fullmatch(r"\d{1,3}([.,]\d{3})+|\d+", numero):
            raise ValueError("no es un importe")
        euros = int(re.sub(r"[.,]", "", numero))
        if euros < 1000:
            raise ValueError("no es un importe")
        return euros
    if len(re.findall(r"[.,]", numero)) > 1:
        raise ValueError("no es un importe")
    euros = round(float(numero.replace(",", ".")) * (1e6 if sufijo == "m" else 1e3))
    if euros <= 0:
        raise ValueError("no es un importe")
    return euros


def a_euros_o_cero(texto: str) -> int:
    return 0 if texto.strip() in ("0", "0€", "0 €") else a_euros(texto)


def a_jornada(texto: str, maxima: int) -> int | None:
    t = texto.strip().lower()
    if t in ("ninguna", "no", "-", "null"):
        return None
    if not t.isdigit() or not 1 <= int(t) <= maxima:
        raise ValueError("no es una jornada")
    return int(t)


_TRAMO_CAPITAN = re.compile(
    r"(?:(resto)|(\d+(?:[.,]\d+)?)\s*(m|k))\s*x\s*(\d+(?:[.,]\d+)?)"
)


def a_capitan(texto: str) -> list[dict]:
    """ "5M x3, 10M x2, resto x1,5" en los tramos de `liga.capitan`: de menor a mayor
    valor y con el resto al final."""
    t = texto.strip().lower()
    encontrados = list(_TRAMO_CAPITAN.finditer(t))
    if not encontrados or re.sub(r"[\s,;]", "", _TRAMO_CAPITAN.sub("", t)):
        raise ValueError("no son tramos")
    tramos = []
    for m in encontrados:
        tope = None if m[1] else a_euros(m[2] + m[3])
        multiplicador = float(m[4].replace(",", "."))
        if not 1 <= multiplicador <= 10:
            raise ValueError("multiplicador raro")
        tramos.append({"valor_max": tope, "mult": multiplicador})
    topes = [x["valor_max"] for x in tramos]
    if topes[-1] is not None or None in topes[:-1] or topes[:-1] != sorted(topes[:-1]):
        raise ValueError("los tramos van de menor a mayor y acaban en resto")
    return tramos


def _entre(minimo: int, maximo: int) -> Callable[[str, dict], int]:
    def convertir(texto: str, _config: dict) -> int:
        n = entero_no_negativo(texto)
        if not minimo <= n <= maximo:
            raise ValueError("fuera de rango")
        return n

    return convertir


# --- Lo que se enseña ----------------------------------------------------------------


def fin_silencio(valor_guardado: Any) -> datetime | str | None:
    """`notificaciones.silenciar_hasta` como momento (con zona; sin zona, UTC),
    `SIEMPRE` o None. Algo que no se entiende cuenta como sin silenciar: un valor
    raro en el YAML no puede impedir que lleguen los avisos."""
    if valor_guardado is None or valor_guardado == SIEMPRE:
        return valor_guardado
    try:
        if isinstance(valor_guardado, datetime):
            momento = valor_guardado
        else:
            momento = datetime.fromisoformat(str(valor_guardado))
    except ValueError:
        log.warning(
            "silenciar_hasta no se entiende (%r): sin silenciar", valor_guardado
        )
        return None
    return momento if momento.tzinfo else momento.replace(tzinfo=UTC)


def silenciado(valor_guardado: Any, ahora: datetime) -> bool:
    """Si ahora está silenciado (lo usan el Notifier y el menú)."""
    fin = fin_silencio(valor_guardado)
    return fin == SIEMPRE or (isinstance(fin, datetime) and ahora < fin)


def silenciado_hasta(config: dict, ahora: datetime) -> str | None:
    """Hasta cuándo están silenciados los avisos, en texto; None si no lo están."""
    guardado = valor(config, ("notificaciones", "silenciar_hasta"))
    if not silenciado(guardado, ahora):
        return None
    fin = fin_silencio(guardado)
    if fin == SIEMPRE:
        return "hasta que lo quites"
    return f"hasta el {fin.astimezone(MADRID):%d/%m %H:%M}"


def silenciar(duracion: str, ahora: datetime) -> str | None:
    """El valor de `notificaciones.silenciar_hasta` para una duración del menú."""
    if duracion == "quitar":
        return None
    if duracion == SIEMPRE:
        return SIEMPRE
    horas = {"2h": 2, "8h": 8, "1d": 24, "3d": 72}[duracion]
    return (
        (ahora + timedelta(hours=horas)).astimezone(UTC).isoformat(timespec="minutes")
    )


@dataclass(frozen=True, slots=True)
class Escrito:
    """Un ajuste que se cambia escribiendo el valor."""

    claves: tuple[str, ...]
    nombre: str
    pregunta: str
    convertir: Callable[[str, dict], Any]  # (texto, config) → valor
    mostrar: Callable[[Any], str]


ESCRITOS: dict[str, Escrito] = {
    "silencio": Escrito(
        ("notificaciones", "silencio_nocturno"),
        "Silencio nocturno",
        "🌙 ¿Entre qué horas llegan los mensajes sin sonido? Escríbelo así: "
        "<code>00:00-08:00</code>",
        lambda t, c: a_franja(t),
        lambda v: f"{v[0]}–{v[1]}",
    ),
    "informe": Escrito(
        ("horarios", "informe_diario"),
        "Informe diario",
        "⏰ ¿A qué hora quieres el informe diario? Escríbelo así: <code>08:00</code>",
        lambda t, c: a_hora(t),
        str,
    ),
    "reserva": Escrito(
        ("mercado", "reserva_minima"),
        "Reserva mínima",
        "💶 ¿Cuánto dinero quieres guardar siempre sin gastar? Escríbelo así: "
        "<code>2M</code>, <code>500k</code> o <code>0</code>",
        lambda t, c: a_euros_o_cero(t),
        lambda v: "nada" if not v else corto(v),
    ),
    "fin_ciclo": Escrito(
        ("liga", "fin_ciclo"),
        "Última jornada del ciclo",
        "🔄 ¿Cuál es la última jornada antes de que la liga se reinicie? Escribe el "
        "número, o <code>ninguna</code> si no se reinicia hasta el final",
        lambda t, c: a_jornada(t, c["liga"]["jornadas_temporada"]),
        lambda v: "la última de la temporada" if v is None else f"J{v}",
    ),
}
# Horas del recordatorio de pujas (antes del mercado de las 17:00).
RECORDATORIOS = ("14:00", "15:00", "16:00", "16:30")
MAX_PUJAS = (3, 5, 8, 10, 15)


def _capitan(tramos: list[dict]) -> str:
    return ", ".join(
        f"{'resto' if t['valor_max'] is None else corto(t['valor_max'])}"
        f" {mult(t['mult'])}"
        for t in tramos
    )


def _regla(clave: str, nombre: str, pregunta: str, convertir, ver=str) -> Escrito:
    return Escrito(("liga", clave), nombre, pregunta, convertir, ver)


# 📜 Las reglas de la liga que usa el motor. `setup` pregunta además los managers y si
# el saldo negativo deja sin puntos, pero hoy nadie los lee: aquí parecería que sirven.
# La clave es corta: va en el botón, y Telegram solo admite 64 bytes.
REGLAS: dict[str, Escrito] = {
    "r_punto": _regla(
        "dinero_por_punto",
        "💶 Dinero por punto",
        "💶 ¿Cuánto dinero da la liga por cada punto? (<code>100k</code>, o "
        "<code>0</code> si no da)",
        lambda t, c: a_euros_o_cero(t),
        lambda v: corto(v) if v else "nada",
    ),
    "r_plantilla": _regla(
        "plantilla_max",
        "🧍 Jugadores como máximo",
        "🧍 ¿Cuántos jugadores puede tener una plantilla como máximo?",
        _entre(11, 100),
    ),
    "r_formaciones": _regla(
        "formaciones",
        "🧩 Formaciones",
        "🧩 ¿Qué formaciones se permiten? Escríbelas separadas por comas: "
        "<code>4-4-2, 4-3-3, 3-5-2</code>",
        lambda t, c: _formaciones(t),
        ", ".join,
    ),
    "r_capitan": _regla(
        "capitan",
        "©️ Capitán",
        "©️ ¿Por cuánto multiplica el capitán según su valor? Escríbelo así: "
        "<code>5M x3, 10M x2, resto x1,5</code> (menos de 5M, por 3...)",
        lambda t, c: a_capitan(t),
        _capitan,
    ),
    "r_proteccion": _regla(
        "proteccion_clausula_dias",
        "🛡️ Días de protección tras fichar",
        "🛡️ ¿Cuántos días está protegido de clausulazos un jugador recién fichado?",
        _entre(0, 60),
    ),
    "r_bloqueo": _regla(
        "clausulas_bloqueo_horas",
        "⛔ Horas sin clausulazos antes de la jornada",
        "⛔ ¿Cuántas horas antes del primer partido se prohíben los clausulazos? "
        "(<code>0</code> si no se prohíben)",
        _entre(0, 168),
    ),
    "r_recibidos": _regla(
        "clausulazos_recibidos_max_dia",
        "📥 Clausulazos recibidos al día",
        "📥 ¿Cuántos clausulazos puede recibir un manager al día como máximo?",
        _entre(0, 25),
    ),
    "r_hechos": _regla(
        "clausulazos_hechos_max_dia",
        "📤 Clausulazos hechos al día",
        "📤 ¿Cuántos clausulazos puede hacer un manager al día como máximo?",
        _entre(0, 25),
    ),
    "r_mercados": Escrito(
        ("horarios", "mercados"),
        "🕔 Horas del mercado",
        "🕔 ¿A qué horas se resuelve el mercado? Escríbelas así: "
        "<code>05:00, 17:00</code>",
        lambda t, c: sorted(set(a_horas(t))),
        ", ".join,
    ),
}
ESCRITOS |= REGLAS


def _formaciones(texto: str) -> list[str]:
    """Formaciones de 10 jugadores de campo, sin repetir."""
    lista = list(dict.fromkeys(a_formaciones(texto)))
    if any(sum(map(int, f.split("-"))) != 10 or f.count("-") != 2 for f in lista):
        raise ValueError("una formación no suma 10")
    return lista


# --- 🧪 Modelos: lo recalibrado desde el menú ---

# Sección → lo que se cambia al recalibrar. `calibrado_hasta` dice con qué datos.
MODELOS = {
    "tendencia_valor": ("franjas_valor", "pesos_1d", "pesos_7d", "calibrado_hasta"),
    "rivales": ("q_base", "calibrado_hasta"),
    "disponibilidad": ("correccion", "calibrado_hasta"),
    "puntos_esperados": ("previa_precio", "calibrado_hasta"),
}


def aplicar_modelos(cambios: dict[str, dict]) -> None:
    for seccion, valores in cambios.items():
        for clave in MODELOS[seccion]:
            if clave in valores:
                guardar((seccion, clave), valores[clave])


def modelos_cambiados() -> list[str]:
    datos = leer()
    return [s for s in MODELOS if valor(datos, (s, "calibrado_hasta")) is not None]


def deshacer_modelos() -> bool:
    """Vuelve a los parámetros de `config.yaml`; dice si había algo que quitar."""
    return any([quitar((s, c)) for s, claves in MODELOS.items() for c in claves])


def sin_modelos_viejos(config: dict, del_menu: dict) -> dict:
    """`del_menu` sin los modelos recalibrados desde el menú que ya son más viejos que
    los de la config: si no, al actualizar el bot con una calibración nueva seguiría
    mandando la vieja."""
    limpio = dict(del_menu)
    for seccion, claves in MODELOS.items():
        suya = str(valor(del_menu, (seccion, "calibrado_hasta")) or "")
        if suya and suya < str(valor(config, (seccion, "calibrado_hasta")) or ""):
            log.info("%s: la calibración del menú (%s) es más vieja", seccion, suya)
            limpio[seccion] = {
                k: v for k, v in del_menu[seccion].items() if k not in claves
            }
        elif suya:
            limpio[seccion] = {
                k: _con_ceros(valor(config, (seccion, k)), v) if k in claves else v
                for k, v in del_menu[seccion].items()
            }
    return limpio


def _con_ceros(de_serie: Any, suyo: Any) -> Any:
    """Los pesos `suyo` con un 0 en los que el modelo tiene desde después: se ajustaron
    sin ellos, y mezclarlos con el de serie descuadraría los dos."""
    if not isinstance(de_serie, dict) or not isinstance(suyo, dict):
        return suyo
    faltan = {
        k: 0.0
        for k, v in de_serie.items()
        if k not in suyo and isinstance(v, (int, float))
    }
    return faltan | {k: _con_ceros(de_serie.get(k), v) for k, v in suyo.items()}


def mostrar(config: dict, clave: str) -> str:
    """El valor de ahora de un ajuste escrito, en texto ("—" si no está)."""
    escrito = ESCRITOS[clave]
    actual = valor(config, escrito.claves)
    if actual is None and clave != "fin_ciclo":  # en fin_ciclo, None significa algo
        return "—"
    return escrito.mostrar(actual)


SILENCIOS = (("2h", "2 h"), ("8h", "8 h"), ("1d", "1 día"), ("3d", "3 días"))
