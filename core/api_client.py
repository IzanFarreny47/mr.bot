"""Cliente de solo lectura de Mister Fantasy (ver docs/endpoints.md).

Única pieza que habla con Mister. Traduce sus respuestas (JSON o HTML) a los
modelos de `core/models.py`. Nunca implementa endpoints de escritura.
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from core.models import (
    POSICIONES,
    Alineacion,
    EquipoLaLiga,
    EstadisticasJornada,
    EventoLiga,
    JugadorCatalogo,
    JugadorDetalle,
    JugadorPlantilla,
    Manager,
    OfertaMercado,
    OfertaRecibida,
    PartidoProximo,
    Plantilla,
    PuntosJornada,
    ResultadoJornada,
    Saldo,
    Traspaso,
)
from core.tiempo import MADRID

log = logging.getLogger(__name__)

BASE_URL = "https://mister.mundodeportivo.com"

# Cabeceras de un navegador normal, las mismas en cada ejecución.
CABECERAS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, text/html, */*; q=0.01",
    "Accept-Language": "es-ES,es;q=0.9",
    "X-Requested-With": "XMLHttpRequest",
}

RUTA_INICIO = "/feed"  # cualquier pantalla trae `_FG_cfg`
JUGADORES_POR_PAGINA = 50
TARJETAS_POR_PAGINA = 20
MAX_PAGINAS_CATALOGO = 40  # ~2.000 jugadores; más indica un bucle
MAX_PAGINAS_FEED = 25

MESES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dic": 12,
}  # fmt: skip


class MisterError(Exception):
    """Base de los errores del cliente."""


class TokenCaducado(MisterError):
    """La sesión de Mister no es válida: hay que renovar el refresh-token del .env."""


class ContratoRoto(MisterError):
    """La respuesta no tiene la forma esperada: Mister ha cambiado la API."""

    def __init__(self, endpoint: str, detalle: str) -> None:
        super().__init__(f"{endpoint}: {detalle}")
        self.endpoint = endpoint
        self.detalle = detalle


class MisterNoDisponible(MisterError):
    """Mister no responde tras los reintentos."""


class LimitePeticiones(MisterError):
    """Se ha llegado al tope de peticiones de esta ejecución."""


class MisterClient:
    def __init__(
        self,
        refresh_token: str,
        *,
        base_url: str = BASE_URL,
        pausa_min_s: float = 1.0,
        pausa_max_s: float = 3.0,
        max_peticiones: int = 100,
        timeout_s: float = 20.0,
        reintentos: int = 3,
        session: requests.Session | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._pausa = (pausa_min_s, pausa_max_s)
        self._max_peticiones = max_peticiones
        self._timeout = timeout_s
        self._reintentos = reintentos
        self._peticiones = 0
        self._cfg: dict[str, Any] | None = None

        self._session = session or requests.Session()
        self._session.headers.update(CABECERAS)
        self._session.headers["Referer"] = f"{self._base_url}/"
        self._session.headers["Origin"] = self._base_url
        dominio = urlsplit(self._base_url).hostname or ""
        # Con la cookie `refresh-token` Mister abre sesión y responde con
        # `PHPSESSID` y `token` (5 min) nuevos, que la Session reenvía sola.
        self._session.cookies.set("refresh-token", refresh_token, domain=dominio)

    # --- Sesión ---------------------------------------------------------------

    @property
    def peticiones(self) -> int:
        """Peticiones hechas en esta ejecución (reintentos incluidos)."""
        return self._peticiones

    @property
    def manager_id(self) -> int:
        """`id_uc` del usuario en la liga (sale de `_FG_cfg`)."""
        return int(self._sesion()["user"]["id_uc"])

    @property
    def liga_id(self) -> int:
        """`id_community` de la liga en que está la sesión (sale de `_FG_cfg`)."""
        liga = self._sesion()["user"].get("id_community")
        if not liga:
            raise ContratoRoto("_FG_cfg", "falta user.id_community")
        return int(liga)

    def _sesion(self) -> dict[str, Any]:
        """Descarga una pantalla la primera vez para sacar `X-Auth` y los IDs."""
        if self._cfg is None:
            html = self._request("GET", RUTA_INICIO).text
            cfg = _extraer_fg_cfg(html)
            usuario = cfg.get("user") if cfg else None
            if not isinstance(usuario, dict) or not usuario.get("id_uc"):
                raise TokenCaducado("Mister no ha devuelto una sesión iniciada")
            if not cfg.get("auth"):
                raise TokenCaducado("la página no trae el token X-Auth")
            self._session.headers["X-Auth"] = cfg["auth"]
            self._cfg = cfg
        return self._cfg

    # --- Peticiones -----------------------------------------------------------

    def _request(
        self,
        metodo: str,
        ruta: str,
        datos: dict[str, Any] | None = None,
        *,
        sin_datos: tuple[int, ...] = (),
    ) -> requests.Response | None:
        """Única salida a la red: pausa, tope, reintentos y errores.

        Los códigos de `sin_datos` son respuestas normales de "no hay nada que
        dar" (sin reintentos): devuelven None en vez de ContratoRoto.
        """
        fallo = ""
        for intento in range(self._reintentos + 1):
            if self._peticiones >= self._max_peticiones:
                raise LimitePeticiones(f"tope de {self._max_peticiones} peticiones")
            if self._peticiones and intento == 0:  # en reintentos ya espera abajo
                time.sleep(random.uniform(*self._pausa))
            self._peticiones += 1
            log.debug("%s %s", metodo, ruta)  # sin cabeceras: llevan la sesión
            try:
                r = self._session.request(
                    metodo,
                    self._base_url + ruta,
                    data=datos,
                    timeout=self._timeout,
                    allow_redirects=False,
                )
            except requests.RequestException as e:  # también una respuesta cortada
                fallo = type(e).__name__
            else:
                codigo = r.status_code
                if codigo in sin_datos:
                    return None
                if codigo in (401, 403):
                    raise TokenCaducado(f"{ruta}: HTTP {codigo}")
                if 300 <= codigo < 400:  # Mister manda al login
                    raise TokenCaducado(f"{ruta}: redirección (HTTP {codigo})")
                if codigo == 429 or codigo >= 500:
                    fallo = f"HTTP {codigo}"
                elif codigo >= 400:
                    raise ContratoRoto(ruta, f"HTTP {codigo}")
                else:
                    return r
            if intento < self._reintentos:
                espera = 2 ** (intento + 1)
                log.warning("%s %s: %s, reintento en %d s", metodo, ruta, fallo, espera)
                time.sleep(espera)
        raise MisterNoDisponible(f"{ruta}: {fallo} tras {self._reintentos} reintentos")

    def _pedir_json(
        self,
        ruta: str,
        datos: dict[str, Any] | None = None,
        *,
        admite_fin: bool = False,
        sin_datos: tuple[int, ...] = (),
    ) -> Any:
        self._sesion()
        r = self._request("POST", ruta, datos or {}, sin_datos=sin_datos)
        if r is None:
            return None
        try:
            cuerpo = r.json()
        except ValueError as e:
            raise ContratoRoto(ruta, "la respuesta no es JSON") from e
        if admite_fin and isinstance(cuerpo, dict) and cuerpo.get("status") == "end":
            return []  # el feed responde {"status": "end"} pasada la última página
        if not isinstance(cuerpo, dict) or cuerpo.get("status") != "ok":
            estado = cuerpo.get("status") if isinstance(cuerpo, dict) else None
            raise ContratoRoto(ruta, f"status={estado!r}")
        return cuerpo["data"]

    def _pedir_html(self, ruta: str) -> str:
        self._sesion()
        return self._request("POST", ruta).text

    # --- Métodos públicos -----------------------------------------------------

    def get_equipos(self) -> list[EquipoLaLiga]:
        """Equipos de LaLiga (de `_FG_cfg`, sin peticiones extra)."""
        return _con_contrato("equipos", _parsear_equipos, self._sesion()["teams"])

    def get_saldo(self) -> Saldo:
        return _con_contrato("saldo", _parsear_saldo, self._pedir_json("/ajax/balance"))

    def get_mercado(self) -> list[OfertaMercado]:
        return _con_contrato("mercado", _parsear_mercado, self._pedir_html("/market"))

    def get_ofertas_recibidas(self) -> list[OfertaRecibida]:
        datos = self._pedir_json("/ajax/sw/offers-received", {"post": ""})
        return _con_contrato("ofertas recibidas", _parsear_ofertas_recibidas, datos)

    def get_clasificacion(self) -> list[Manager]:
        html = self._pedir_html("/standings")
        return _con_contrato("clasificación", _parsear_clasificacion, html)

    def get_equipo_manager(self, manager_id: int) -> Plantilla:
        datos = self._pedir_json(
            "/ajax/sw/users", {"post": "users", "id": manager_id, "comments": 0}
        )
        return _con_contrato("perfil de manager", _parsear_plantilla, datos)

    def get_mi_equipo(self) -> Plantilla:
        plantilla = self.get_equipo_manager(self.manager_id)
        return Plantilla(
            manager_id=plantilla.manager_id,
            jugadores=plantilla.jugadores,
            valor_equipo=plantilla.valor_equipo,
            alineacion=plantilla.alineacion,
            saldo=self.get_saldo(),
        )

    def get_jugador(self, jugador_id: int) -> JugadorDetalle:
        datos = self._pedir_json(
            "/ajax/sw/players", {"post": "players", "id": jugador_id, "comments": 0}
        )
        return _con_contrato("ficha de jugador", _parsear_jugador, datos)

    def get_estadisticas_jornada(
        self, jugador_id: int, jornada_id: int
    ) -> EstadisticasJornada | None:
        """None si el jugador no jugó esa jornada (Mister responde HTTP 400) o si el
        partido se aplazó (`status: "postponed"`, con `points: "-"`)."""
        datos = self._pedir_json(
            "/ajax/player-gameweek",
            {"id_gameweek": jornada_id, "id_player": jugador_id},
            sin_datos=(400,),
        )
        if datos is None or (
            isinstance(datos, dict) and datos.get("status") == "postponed"
        ):
            return None
        return _con_contrato(
            "estadísticas de jornada", _parsear_estadisticas_jornada, datos
        )

    def get_todos_los_jugadores(self) -> list[JugadorCatalogo]:
        """Catálogo completo de LaLiga en Mister, paginando de 50 en 50."""
        jugadores: list[JugadorCatalogo] = []
        malos: list[tuple[Any, Exception]] = []
        for pagina in range(MAX_PAGINAS_CATALOGO):
            datos = self._pedir_json(
                "/ajax/sw/players", _filtros_listado(pagina * JUGADORES_POR_PAGINA)
            )
            # El final es una página vacía de verdad, no una cuyos jugadores se han
            # omitido todos (sin valor).
            # (Si la respuesta no trae "players", que lo diga el contrato.)
            if isinstance(datos, dict) and datos.get("players") == []:
                _comprobar_ilegibles(malos, len(jugadores))
                return jugadores
            nuevos = _con_contrato(
                "listado de jugadores", lambda d: _parsear_catalogo(d, malos), datos
            )
            jugadores.extend(nuevos)
        raise ContratoRoto(
            "listado de jugadores", f"más de {MAX_PAGINAS_CATALOGO} páginas"
        )

    def get_feed(self, desde: datetime | None = None) -> list[EventoLiga]:
        """Eventos de la liga.

        Pagina hasta llegar a `desde` y devuelve los eventos cuya fecha efectiva
        está en ella o después; sin `desde`, pagina todo el histórico hasta el
        final. Mister ordena el feed por `final_date` (>= `created`): una venta
        creada ayer aparece hoy al cerrarse el mercado.
        """
        eventos: list[EventoLiga] = []
        for pagina in range(MAX_PAGINAS_FEED):
            datos = self._pedir_json(
                "/ajax/feed",
                {
                    "offset": pagina * TARJETAS_POR_PAGINA,
                    "cardsPerPage": TARJETAS_POR_PAGINA,
                },
                admite_fin=True,
            )
            nuevos = _con_contrato("feed", _parsear_feed, datos)
            if not nuevos:
                return eventos
            eventos.extend(
                e for e in nuevos if desde is None or e.fecha_efectiva >= desde
            )
            finales = [e.fecha_final for e in nuevos if e.fecha_final]
            if desde is not None and finales and min(finales) < desde:
                return eventos
        return eventos


# --- Parsers (funciones puras, sin red) ---------------------------------------


_DATO_INESPERADO = (KeyError, TypeError, ValueError, AttributeError, IndexError)
_MAXIMO_ILEGIBLES = 0.03  # de las filas del listado de jugadores


def _con_contrato(endpoint: str, parser, datos):
    """Convierte cualquier sorpresa en la forma de los datos en ContratoRoto."""
    try:
        return parser(datos)
    except ContratoRoto:
        raise
    except _DATO_INESPERADO as e:
        raise ContratoRoto(endpoint, f"{type(e).__name__}: {e}") from e


def _extraer_fg_cfg(html: str) -> dict[str, Any] | None:
    inicio = re.search(r"var\s+_FG_cfg\s*=\s*", html)
    if inicio is None:
        return None
    try:
        cfg, _ = json.JSONDecoder().raw_decode(html, inicio.end())
    except ValueError:
        return None
    return cfg if isinstance(cfg, dict) else None


def _euros(valor: Any) -> int:
    """Dinero a euros enteros; Mister a veces da decimales (`floor`, `clause`)."""
    return round(float(valor))


def _media(valor: Any) -> float:
    """Media de puntos; Mister la manda vacía (null) a algunos jugadores al empezar
    la jornada."""
    return 0.0 if valor is None else float(valor)


def _euros_texto(texto: str) -> int:
    """'€ 8.760.000' → 8760000."""
    digitos = re.sub(r"\D", "", texto)
    if not digitos:
        raise ValueError(f"sin cifra en {texto!r}")
    return int(digitos)


def _posicion(codigo: Any) -> str:
    return POSICIONES[int(codigo)]


def _id_o_none(valor: Any) -> int | None:
    """Mister marca 'sin dueño' / 'Mister' con None o 0."""
    return int(valor) if valor else None


def _fecha_mister(texto: str) -> datetime:
    """'AAAA-MM-DD HH:MM:SS' (Mister las da en hora de Madrid) → UTC."""
    local = datetime.strptime(texto, "%Y-%m-%d %H:%M:%S").replace(tzinfo=MADRID)
    return local.astimezone(UTC)


def _fecha_es(texto: str) -> date:
    """'26 oct 2026' o '27 sept 2026' → date."""
    dia, mes, anio = texto.split()
    return date(int(anio), MESES[mes.rstrip(".").lower()], int(dia))


def _parsear_saldo(datos: dict) -> Saldo:
    return Saldo(
        actual=_euros(datos["current"]),
        futuro=_euros(datos["future"]),
        deuda_maxima=_euros(datos["maxDebt"]),
    )


def _parsear_mercado(html: str) -> list[OfertaMercado]:
    filas = BeautifulSoup(html, "html.parser").select("li[data-price]")
    if not filas:
        raise ContratoRoto("mercado", "no hay jugadores en la página")
    ofertas = []
    for li in filas:
        ofertas.append(
            OfertaMercado(
                jugador_id=int(li.select_one("[data-id_player]")["data-id_player"]),
                nombre=li.select_one(".info .name").get_text(strip=True),
                posicion=_posicion(li["data-position"]),
                precio_salida=int(li["data-price"]),
                valor=_euros_texto(li.select_one(".underName").get_text()),
                puntos=int(li.select_one(".icons .points").get_text(strip=True)),
                vendedor_id=_id_o_none(int(li["data-owner"])),
                fecha_cierre=datetime.fromtimestamp(int(li["data-ends"]), UTC),
            )
        )
    return ofertas


def _parsear_oferta_recibida(o: dict) -> OfertaRecibida:
    trueque = o["barter"] or ()
    if isinstance(trueque, dict):
        trueque = trueque.values()
    caduca = o["expiration_date"]
    return OfertaRecibida(
        oferta_id=int(o["id_bid"]),
        jugador_id=int(o["id"]),
        ofertante_id=int(o["id_uc"]),
        importe=_euros(o["bid"]),
        tipo=o["type"],
        dias_cesion=int(o["days"] or 0),
        # Ids sueltos o jugadores completos, según venga.
        trueque=tuple(int(j["id"] if isinstance(j, dict) else j) for j in trueque),
        estado=o["bid_status"],
        publica=int(o["public"]) == 1,
        caduca=_fecha_mister(caduca) if caduca else None,
    )


def _parsear_ofertas_recibidas(datos: dict) -> list[OfertaRecibida]:
    ofertas = []
    # Sin ninguna, `offers` no viene (o PHP la manda como [] en vez de {}). Que falte
    # solo vale si el contador dice 0: si no, la respuesta ha cambiado.
    if "offers" not in datos and datos["count"]["total"] != 0:
        raise KeyError("offers")
    for jugador in (datos.get("offers") or {}).values():
        # La lista trae todas las ofertas por ese jugador; si viniera vacía, vale
        # la principal, que lleva las mismas claves.
        for o in jugador.get("offers") or [jugador]:
            ofertas.append(_parsear_oferta_recibida(o))
    return ofertas


def _filas_clasificacion(panel) -> list[tuple[int, Any]]:
    filas = []
    for a in panel.select('a[href^="users/"]'):
        filas.append((int(a["href"].split("/")[1]), a))
    return filas


def _puntos_fila(a) -> int:
    # `.points` contiene también `.diff` ("574 Pts +88"): solo la primera cifra. Desde
    # 1.000 puntos lleva punto de miles ("1.002 Pts"): antes se leía 1.
    cifra = re.match(r"\s*(-?[\d.]+)", a.select_one(".points").get_text())[1]
    return int(cifra.replace(".", ""))


def _parsear_clasificacion(html: str) -> list[Manager]:
    soup = BeautifulSoup(html, "html.parser")
    total = soup.select_one(".panel-total")
    if total is None:
        raise ContratoRoto("clasificación", "falta el panel general")
    jornada = soup.select_one(".panel-gameweek")
    puntos_jornada = (
        {mid: _puntos_fila(a) for mid, a in _filas_clasificacion(jornada)}
        if jornada
        else {}
    )
    managers = []
    for manager_id, a in _filas_clasificacion(total):
        jugados = a.select_one(".played")  # "12 jugadores · € 132.955.000"
        # Sin `.played`: manager sin equipo (dejó la liga) que conserva sus puntos.
        num, valor = jugados.get_text().split("€") if jugados else ("0", "0")
        managers.append(
            Manager(
                manager_id=manager_id,
                nombre=a.select_one(".name").get_text(strip=True),
                posicion=int(a.select_one(".position").get_text(strip=True)),
                puntos=_puntos_fila(a),
                valor_equipo=_euros_texto(valor),
                num_jugadores=int(re.search(r"\d+", num)[0]),
                puntos_jornada=puntos_jornada.get(manager_id),
                activo=jugados is not None,
            )
        )
    if not managers:
        raise ContratoRoto("clasificación", "el panel general está vacío")
    return managers


def _parsear_jugador_plantilla(p: dict) -> JugadorPlantilla:
    # Mister deja a veces un campo vacío unas horas: con el valor de ayer basta.
    valor = p["prev_value"] if p["value"] is None else p["value"]
    anterior = valor if p["prev_value"] is None else p["prev_value"]
    return JugadorPlantilla(
        jugador_id=int(p["id"]),
        nombre=p["name"],
        posicion=_posicion(p["position"]),
        equipo_id=int(p["id_team"]),
        valor=_euros(valor),
        valor_anterior=_euros(anterior),
        puntos=int(p["points"] or 0),
        media=_media(p["avg"]),
        estado=p["status"],
        fecha_compra=_fecha_mister(p["created"]),
        clausula=_euros(p["clause"]["value"]),
        clausula_floor=_euros(p["floor"]),
        clausula_multiplicador=float(p["multiplier"]),
        escudo=bool(p["shield"]),
        origen=p["transfer_origin"],
        en_venta=p["id_market"] is not None,
        clausula_paso=int(p.get("default") or 0),
    )


def _parsear_alineacion(datos: dict) -> Alineacion | None:
    posiciones = datos["lineup"]["positions"]
    if not posiciones:  # PHP devuelve [] en vez de {} si no hay once
        return None
    titulares, capitan = [], None
    for huecos in posiciones.values():
        for jugador in huecos.values():
            if not jugador["id"]:  # hueco sin nadie alineado: {id: 0, position, slot}
                continue
            titulares.append(int(jugador["id"]))
            if jugador["captain"]:
                capitan = int(jugador["id"])
    jornada_id = int(datos["gw"])
    formacion = (
        (datos.get("userGameWeeks") or {}).get(str(jornada_id), {}).get("formation")
    )
    if formacion:
        formacion = formacion.removeprefix("1-")  # "1-4-4-2": el 1 es el portero
    return Alineacion(
        jornada_id=jornada_id,
        formacion=formacion,
        titulares=tuple(titulares),
        capitan_id=capitan,
    )


def _parsear_plantilla(datos: dict) -> Plantilla:
    return Plantilla(
        manager_id=int(datos["id"]),
        jugadores=tuple(_parsear_jugador_plantilla(p) for p in datos["team_now"]),
        valor_equipo=_euros(datos["value"]["value"]),
        alineacion=_parsear_alineacion(datos),
        saldo=None,
    )


def _parsear_equipos(datos: dict) -> list[EquipoLaLiga]:
    return [
        EquipoLaLiga(int(e["id"]), e["name"], bool(e["active"]))
        for e in datos.values()
        if int(e["id"]) != 0  # el 0 es "void"
    ]


def _parsear_proximo_partido(datos: dict, jugador_id: int) -> PartidoProximo | None:
    p = (datos.get("next_match") or {}).get(str(jugador_id))
    if not p:
        return None
    return PartidoProximo(
        jornada_id=int(p["id_gameweek"]),
        local_id=int(p["id_home"]),
        visitante_id=int(p["id_away"]),
        fecha=datetime.fromtimestamp(int(p["date"]["ts"]), UTC),
    )


def _parsear_jugador(datos: dict) -> JugadorDetalle:
    p = datos["player"]
    lesion = p["injury"].get("description") if isinstance(p["injury"], dict) else None
    return JugadorDetalle(
        jugador_id=int(p["id"]),
        nombre=p["name"],
        posicion=_posicion(p["position"]),
        equipo_id=int(p["team"]["id"]),
        valor=_euros(p["value"]),
        valor_anterior=_euros(p["previousValue"]),
        puntos=int(p["points"]),
        media=_media(p["avg"]),
        estado=p["status"],
        lesion=lesion,
        dueno_id=_id_o_none(p["owner"]["id"]),
        clausula=_euros(p["clause"]["value"]),
        historico_valor=tuple(
            (_fecha_es(v["date"]), _euros(v["value"]))
            for v in datos["values_chart"]["points"]
        ),
        puntos_jornadas=tuple(_parsear_puntos_jornada(j) for j in datos["points"]),
        proximo_partido=_parsear_proximo_partido(datos, int(p["id"])),
    )


def _parsear_puntos_jornada(j: dict) -> PuntosJornada:
    # Sin minutos: titular = jugó sin entrar desde el banquillo ("sub_in").
    puntos = j["points"]["points"]
    eventos = tuple(j["events"] or ())
    return PuntosJornada(
        jornada_id=int(j["id"]),
        numero=int(j["number"]),
        puntos=None if puntos is None else int(puntos),
        equipo_jugo=bool(j["teamPlayed"]),
        titular=puntos is not None and "sub_in" not in eventos,
        sustituido="sub_out" in eventos,
        eventos=eventos,
        rival_id=_id_o_none(j["rivalId"]),
        lesionado=bool(j["injury"]),
        inicio=_fecha_mister(j["startDate"]) if j.get("startDate") else None,
        fin=_fecha_mister(j["endDate"]) if j.get("endDate") else None,
    )


def _goles(valor) -> int | None:
    """Mister da "-" en vez de goles en partidos aplazados o suspendidos."""
    return int(valor) if str(valor).lstrip("-").isdigit() else None


def _parsear_estadisticas_jornada(datos: dict) -> EstadisticasJornada:
    # `stats` llega como texto JSON; vacío o nulo si no hay detalle.
    stats = json.loads(datos["stats"]) if datos["stats"] else {}
    if not isinstance(stats, dict):
        raise ValueError("`stats` no es un objeto")
    nota = stats.get("rating")
    if nota is None:
        nota = datos["mainProvider"]["rating"]
    local_id, visitante_id = int(datos["id_home"]), int(datos["id_away"])
    equipo_id = int(datos["match_team_id"])
    # En jornadas antiguas de jugadores que aún no estaban en Mister falta "value".
    puntos, valor = datos["points"], datos.get("value")
    return EstadisticasJornada(
        jugador_id=int(datos["id_player"]),
        jornada_id=int(datos["id_gameweek"]),
        partido_id=int(datos["id_match"]),
        equipo_id=equipo_id,
        rival_id=visitante_id if equipo_id == local_id else local_id,
        local=equipo_id == local_id,
        goles_favor=_goles(
            datos["goals_home" if equipo_id == local_id else "goals_away"]
        ),
        goles_contra=_goles(
            datos["goals_away" if equipo_id == local_id else "goals_home"]
        ),
        puntos=None if puntos is None else int(puntos),
        valor_inicio=None if valor is None else _euros(valor),
        minutos=int(stats.get("minutesPlayed") or 0),
        nota=None if nota is None else float(nota),
        estadisticas=stats,
    )


def _filtros_listado(offset: int) -> dict[str, Any]:
    filtros = (
        "position", "value_from", "clause_from", "team", "injured", "favs",
        "owner", "benched", "stealable",
    )  # fmt: skip
    # Sin `value_to` ni `clause_to`: a 0 significan "hasta 0 €" y no devuelven nada.
    cuerpo: dict[str, Any] = {f"filters[{f}]": 0 for f in filtros}
    cuerpo.update({"post": "players", "offset": offset, "order": 0, "name": ""})
    return cuerpo


def _parsear_jugador_catalogo(p: dict) -> JugadorCatalogo:
    dueno = _id_o_none(p["id_uc"])
    return JugadorCatalogo(
        jugador_id=int(p["id"]),
        nombre=p["name"],
        posicion=_posicion(p["position"]),
        equipo_id=int(p["id_team"]),
        valor=_euros(p["value"]),
        valor_anterior=_euros(p["prev_value"]) if p.get("prev_value") else None,
        puntos=int(p["points"]),
        media=_media(p["avg"]),
        estado=p["status"],
        dueno_id=dueno,
        # En el listado, `clause` de un libre es su valor, no una cláusula.
        clausula=_euros(p["clause"]) if dueno and p.get("clause") else None,
    )


def _parsear_catalogo(
    datos: dict, malos: list[tuple[Any, Exception]] | None = None
) -> list[JugadorCatalogo]:
    """Una página del listado. Un jugador ilegible se omite y se apunta en `malos`: pasó
    el 13-dic, uno sin valor tumbaba toda la recogida."""
    jugadores = []
    for p in datos["players"]:
        try:
            jugadores.append(_parsear_jugador_catalogo(p))
        except _DATO_INESPERADO as e:
            jid = p.get("id") if isinstance(p, dict) else p
            log.warning("Jugador %s ilegible en el listado, se omite: %r", jid, e)
            if malos is not None:
                malos.append((jid, e))
    return jugadores


def _comprobar_ilegibles(malos: list[tuple[Any, Exception]], buenos: int) -> None:
    """Si son muchos del listado entero (no de una página), ha cambiado la respuesta."""
    if len(malos) > max(1, _MAXIMO_ILEGIBLES * (buenos + len(malos))):
        e = malos[-1][1]
        raise ContratoRoto(
            "listado de jugadores",
            f"{len(malos)} jugadores ilegibles: {type(e).__name__}: {e}",
        ) from e


def _parsear_traspaso(t: dict) -> Traspaso:
    return Traspaso(
        jugador_id=int(t["id"]),
        nombre=t["name"],
        origen_id=_id_o_none(t["id_uc_from"]),
        destino_id=_id_o_none(t["id_uc_to"]),
        precio=_euros(t["price"]),
        tipo=t["type"],
        dias_cesion=int(t["days"] or 0),
    )


def _parsear_resultado(r: dict) -> ResultadoJornada:
    return ResultadoJornada(
        manager_id=int(r["idUc"]),
        posicion=int(r["rank"]),
        puntos=int(r["points"]),
        valor_equipo=_euros(r["teamValue"]),
        saldo_negativo=bool(r["negative"]),
        cobro=_euros(r["payment"]),
    )


def _parsear_feed(datos: list) -> list[EventoLiga]:
    eventos = []
    for tarjeta in datos:
        categoria = tarjeta["category"]
        final = tarjeta.get("final_date")
        contenido = tarjeta["data"]
        traspasos: tuple[Traspaso, ...] = ()
        resultados: tuple[ResultadoJornada, ...] = ()
        jornada_id = None
        if categoria == "transfer":
            traspasos = tuple(_parsear_traspaso(t) for t in contenido)
        elif categoria == "gameweek_end":
            jornada_id = int(contenido["id_gameweek"])
            posiciones = contenido["ranking"]["ranking"]["positions"]
            resultados = tuple(_parsear_resultado(r) for r in posiciones)
        elif categoria == "gameweek_end_pools":
            jornada_id = int(contenido["id_gameweek"])
        eventos.append(
            EventoLiga(
                evento_id=int(tarjeta["id"]),
                categoria=categoria,
                fecha=_fecha_mister(tarjeta["created"]),
                fecha_final=_fecha_mister(final) if final else None,
                jornada_id=jornada_id,
                traspasos=traspasos,
                resultados=resultados,
            )
        )
    return eventos
