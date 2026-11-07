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
from core.tiempo import MADRID
from logic.formato import corto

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
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(
        "# Lo cambiado desde el menú de Telegram (⚙️ Ajustes). Va encima de "
        "config.yaml.\n" + yaml.safe_dump(datos, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    temporal.replace(ruta)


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
MAX_PUJAS = (3, 5, 8, 10, 15)


def mostrar(config: dict, clave: str) -> str:
    """El valor de ahora de un ajuste escrito, en texto ("—" si no está)."""
    escrito = ESCRITOS[clave]
    actual = valor(config, escrito.claves)
    if actual is None and clave != "fin_ciclo":  # en fin_ciclo, None significa algo
        return "—"
    return escrito.mostrar(actual)


SILENCIOS = (("2h", "2 h"), ("8h", "8 h"), ("1d", "1 día"), ("3d", "3 días"))
