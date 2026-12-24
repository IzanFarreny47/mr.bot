import copy
from datetime import UTC, date, datetime

import pytest
import requests

import core.api_client as api
from core.api_client import (
    ContratoRoto,
    LimitePeticiones,
    MisterClient,
    MisterNoDisponible,
    TokenCaducado,
    _con_contrato,
    _extraer_fg_cfg,
    _fecha_es,
    _fecha_mister,
    _parsear_catalogo,
    _parsear_clasificacion,
    _parsear_equipos,
    _parsear_estadisticas_jornada,
    _parsear_feed,
    _parsear_jugador,
    _parsear_mercado,
    _parsear_ofertas_recibidas,
    _parsear_plantilla,
    _parsear_saldo,
)
from core.models import (
    EquipoLaLiga,
    OfertaRecibida,
    PartidoProximo,
    PuntosJornada,
    Saldo,
)
from tests.util import datos, texto

BASE = "https://mister.mundodeportivo.com"
URL_INICIO = BASE + "/feed"
COOKIE = "cookie-falsa"


# --- Parsers ------------------------------------------------------------------


def test_saldo_se_parsea_con_sus_tres_cifras():
    saldo = _parsear_saldo(datos("saldo.json"))
    assert saldo == Saldo(actual=3000000, futuro=3000000, deuda_maxima=25000000)


def test_mercado_se_parsea_con_dos_ofertas():
    ofertas = _parsear_mercado(texto("mercado.html"))
    assert len(ofertas) == 2

    primera, segunda = ofertas
    assert primera.jugador_id == 67870
    assert primera.nombre == "A. Boayar"
    assert primera.posicion == "DEL"
    assert primera.precio_salida == 210000
    assert primera.valor == 210000
    assert primera.puntos == 0
    assert primera.vendedor_id is None
    assert primera.fecha_cierre == datetime(2026, 10, 27, 16, 0, tzinfo=UTC)

    assert segunda.jugador_id == 69889
    assert segunda.posicion == "DEF"
    assert segunda.precio_salida == 8783800
    assert segunda.valor == 8760000
    assert segunda.puntos == 46
    assert segunda.vendedor_id == 900007


def test_mercado_sin_ofertas_es_contrato_roto():
    with pytest.raises(ContratoRoto):
        _parsear_mercado("<html><body><ul></ul></body></html>")


def test_clasificacion_se_parsea_con_puntos_de_jornada():
    managers = _parsear_clasificacion(texto("clasificacion.html"))
    assert len(managers) == 3

    primero, segundo, sin_equipo = managers
    assert primero.manager_id == 900005
    assert primero.nombre == "Manager 5"
    assert primero.posicion == 1
    assert primero.puntos == 574  # sin el "+88" del .diff
    assert primero.valor_equipo == 132955000
    assert primero.num_jugadores == 12
    assert primero.puntos_jornada == 75

    assert primero.activo

    assert segundo.manager_id == 900008
    assert segundo.puntos_jornada is None

    # Fila sin `.played`: manager que dejó la liga y conserva sus puntos.
    assert sin_equipo.manager_id == 900009
    assert sin_equipo.puntos == 74
    assert not sin_equipo.activo
    assert (sin_equipo.num_jugadores, sin_equipo.valor_equipo) == (0, 0)


def test_clasificacion_sin_panel_general_es_contrato_roto():
    with pytest.raises(ContratoRoto):
        _parsear_clasificacion("<html><body></body></html>")


def test_plantilla_se_parsea_con_jugadores_y_alineacion():
    plantilla = _parsear_plantilla(datos("perfil_manager.json"))
    assert plantilla.manager_id == 900006
    assert plantilla.valor_equipo == 102094000
    assert plantilla.saldo is None
    assert len(plantilla.jugadores) == 2

    jugador = next(j for j in plantilla.jugadores if j.jugador_id == 28773)
    assert jugador.posicion == "DEF"
    assert jugador.clausula == 23829000
    assert jugador.clausula_floor == 7943000
    assert jugador.clausula_multiplicador == 3.0
    assert jugador.clausula_paso == 3
    assert jugador.origen == "clause"
    assert jugador.en_venta is False
    # "2026-09-07 00:26:17" es hora de Madrid (CEST, +2).
    assert jugador.fecha_compra == datetime(2026, 9, 6, 22, 26, 17, tzinfo=UTC)

    alineacion = plantilla.alineacion
    assert alineacion.jornada_id == 4050
    assert alineacion.formacion == "4-4-2"
    assert alineacion.titulares == (7893, 28773)
    assert alineacion.capitan_id is None


def test_plantilla_sin_once_tiene_alineacion_none():
    contenido = copy.deepcopy(datos("perfil_manager.json"))
    contenido["lineup"]["positions"] = []
    assert _parsear_plantilla(contenido).alineacion is None


def test_plantilla_detecta_al_capitan():
    contenido = copy.deepcopy(datos("perfil_manager.json"))
    contenido["lineup"]["positions"]["2"]["2"]["captain"] = 1
    assert _parsear_plantilla(contenido).alineacion.capitan_id == 28773


def test_plantilla_ignora_los_huecos_vacios_del_once():
    contenido = copy.deepcopy(datos("perfil_manager.json"))
    contenido["lineup"]["positions"]["2"]["4"] = {"id": 0, "position": 2, "slot": 4}
    assert _parsear_plantilla(contenido).alineacion.titulares == (7893, 28773)


def test_ficha_de_jugador_se_parsea():
    jugador = _parsear_jugador(datos("ficha_jugador.json"))
    assert jugador.jugador_id == 59415
    assert jugador.posicion == "MED"
    assert jugador.lesion == "Rotura fibrilar"
    assert jugador.dueno_id is None
    assert jugador.clausula == 21991500
    assert len(jugador.historico_valor) == 5
    assert jugador.historico_valor[0] == (date(2026, 10, 22), 15107000)
    # J9: entró desde el banquillo y marcó.
    assert jugador.puntos_jornadas[0] == PuntosJornada(
        4050, 9, 14, equipo_jugo=True, titular=False, eventos=("sub_in", "goal"),
        rival_id=4, inicio=datetime(2026, 10, 16, 19, 0, tzinfo=UTC),
        fin=datetime(2026, 10, 19, 19, 0, tzinfo=UTC),
    )  # fmt: skip
    # J10: su equipo jugó y él no (lesionado).
    j10 = jugador.puntos_jornadas[1]
    assert (j10.puntos, j10.jugo, j10.equipo_jugo, j10.lesionado) == (
        None, False, True, True,
    )  # fmt: skip
    # J11: aún no se ha jugado.
    assert not jugador.puntos_jornadas[2].equipo_jugo
    assert jugador.puntos_jornadas[2].inicio == datetime(
        2026, 10, 30, 20, 0, tzinfo=UTC
    )  # CET
    assert jugador.proximo_partido == PartidoProximo(
        4052, 3, 48, datetime.fromtimestamp(1793476800, UTC)
    )


def test_estadisticas_de_un_titular_se_parsean():
    est = _parsear_estadisticas_jornada(datos("jornada_titular.json"))
    assert (est.jugador_id, est.jornada_id, est.partido_id) == (58954, 4051, 38021)
    assert (est.equipo_id, est.rival_id, est.local) == (15, 3, False)
    assert (est.goles_favor, est.goles_contra) == (2, 1)
    assert (est.puntos, est.valor_inicio) == (16, 24657000)
    assert (est.minutos, est.nota) == (90, 8.2)
    assert est.estadisticas["goals"] == 2
    assert est.estadisticas["keyPass"] == 2
    assert est.estadisticas["expectedGoals"] == 1.5968


def test_estadisticas_de_un_suplente_se_parsean():
    est = _parsear_estadisticas_jornada(datos("jornada_suplente.json"))
    assert (est.jugador_id, est.equipo_id, est.rival_id) == (53098, 20, 19)
    assert est.minutos == 25
    assert est.puntos == 5


def test_estadisticas_de_un_equipo_local_miran_los_goles_al_reves():
    contenido = copy.deepcopy(datos("jornada_titular.json"))
    contenido["match_team_id"] = 3
    est = _parsear_estadisticas_jornada(contenido)
    assert (est.local, est.rival_id) == (True, 15)
    assert (est.goles_favor, est.goles_contra) == (1, 2)


@pytest.mark.parametrize("vacio", ["", None])
def test_estadisticas_sin_stats_quedan_vacias_y_la_nota_sale_del_proveedor(vacio):
    contenido = copy.deepcopy(datos("jornada_titular.json"))
    contenido["stats"] = vacio
    est = _parsear_estadisticas_jornada(contenido)
    assert est.estadisticas == {}
    assert (est.minutos, est.nota) == (0, 8.2)  # `mainProvider.rating`


def test_estadisticas_con_clave_obligatoria_ausente_es_contrato_roto():
    contenido = copy.deepcopy(datos("jornada_titular.json"))
    del contenido["id_match"]
    with pytest.raises(ContratoRoto):
        _con_contrato("x", _parsear_estadisticas_jornada, contenido)


def test_estadisticas_con_stats_ilegible_es_contrato_roto():
    contenido = copy.deepcopy(datos("jornada_titular.json"))
    contenido["stats"] = "{no es json"
    with pytest.raises(ContratoRoto):
        _con_contrato("x", _parsear_estadisticas_jornada, contenido)


def test_ficha_sin_proximo_partido_lo_deja_en_none():
    for vacio in ({}, [], None):
        datos_ficha = copy.deepcopy(datos("ficha_jugador.json"))
        datos_ficha["next_match"] = vacio
        assert _parsear_jugador(datos_ficha).proximo_partido is None
    sin_clave = copy.deepcopy(datos("ficha_jugador.json"))
    del sin_clave["next_match"]
    assert _parsear_jugador(sin_clave).proximo_partido is None


def test_equipos_ignoran_el_id_cero():
    equipos = _parsear_equipos(
        {
            "0": {"id": 0, "name": "void", "active": False},
            "3": {"id": 3, "name": "Barcelona", "active": True},
            "99": {"id": 99, "name": "Descendido", "active": False},
        }
    )
    assert equipos == [
        EquipoLaLiga(3, "Barcelona", True),
        EquipoLaLiga(99, "Descendido", False),
    ]


def _ficha_propia() -> dict:
    return {
        "player": copy.deepcopy(datos("info_jugador_propio.json")),
        "values_chart": {"points": []},
        "points": [],
    }


def test_ficha_propia_sin_lesion_con_dueno_y_floor_decimal():
    datos = _ficha_propia()
    assert datos["player"]["injury"] == []
    jugador = _parsear_jugador(datos)
    assert jugador.lesion is None
    assert jugador.dueno_id == 900001
    assert jugador.clausula == 1000000
    assert jugador.historico_valor == ()


def test_euros_redondea_los_decimales_de_mister():
    assert api._euros(666666.6666666666) == 666667


def test_catalogo_libres_no_tienen_dueno_ni_clausula():
    jugadores = _parsear_catalogo(datos("lista_jugadores.json"))
    assert len(jugadores) == 3
    assert all(j.clausula is None and j.dueno_id is None for j in jugadores)
    assert jugadores[0].posicion == "DEF"
    assert jugadores[0].valor == 11994000


def test_catalogo_con_media_vacia_la_toma_como_cero():
    # Visto el 2026-10-30 al empezar la jornada: `avg: null` en algún jugador.
    contenido = copy.deepcopy(datos("lista_jugadores.json"))
    contenido["players"][0]["avg"] = None
    assert _parsear_catalogo(contenido)[0].media == 0.0


def test_catalogo_con_dueno_trae_clausula_redondeada():
    contenido = copy.deepcopy(datos("lista_jugadores.json"))
    contenido["players"][0]["id_uc"] = 900001
    contenido["players"][0]["clause"] = 15814885.5
    jugador = _parsear_catalogo(contenido)[0]
    assert jugador.dueno_id == 900001
    assert jugador.clausula == 15814886


def test_feed_se_parsea_con_traspasos_y_jornadas():
    eventos = _parsear_feed(datos("feed_pagina.json"))
    assert len(eventos) == 3

    traspaso = eventos[0]
    assert traspaso.categoria == "transfer"
    assert traspaso.fecha == datetime(2026, 10, 21, 15, 24, 57, tzinfo=UTC)
    assert len(traspaso.traspasos) == 1
    t = traspaso.traspasos[0]
    assert t.jugador_id == 609
    assert t.origen_id == 900008
    assert t.destino_id == 900001
    assert t.precio == 10543257
    assert t.tipo == "normal"
    assert t.dias_cesion == 0

    pools = eventos[1]
    assert pools.categoria == "gameweek_end_pools"
    assert pools.jornada_id == 4050
    assert pools.traspasos == ()

    fin = eventos[2]
    assert fin.categoria == "gameweek_end"
    assert fin.jornada_id == 4050
    assert len(fin.resultados) == 2
    r = fin.resultados[0]
    assert r.manager_id == 900006
    assert r.posicion == 1
    assert r.puntos == 66
    assert r.cobro == 6700000
    assert r.saldo_negativo is False


def test_traspaso_desde_mister_tiene_origen_none():
    contenido = copy.deepcopy(datos("feed_pagina.json"))
    contenido[0]["data"][0]["id_uc_from"] = 0
    assert _parsear_feed(contenido)[0].traspasos[0].origen_id is None


def test_fecha_es_acepta_meses_abreviados_y_sept():
    assert _fecha_es("26 oct 2026") == date(2026, 10, 26)
    assert _fecha_es("27 sept 2026") == date(2026, 9, 27)


def test_fecha_es_con_mes_desconocido_lanza_keyerror():
    with pytest.raises(KeyError):
        _fecha_es("1 xyz 2026")


def test_fecha_mister_pasa_de_madrid_a_utc():
    assert _fecha_mister("2026-01-15 10:00:00") == datetime(
        2026, 1, 15, 9, 0, tzinfo=UTC
    )


def test_extraer_fg_cfg_lee_el_json_de_la_pagina():
    cfg = _extraer_fg_cfg(texto("fg_cfg.html"))
    assert cfg["user"]["id_uc"] == 900001


def test_extraer_fg_cfg_sin_configuracion_devuelve_none():
    assert _extraer_fg_cfg("<html><body>login</body></html>") is None


# --- Contrato -----------------------------------------------------------------


def test_perfil_con_clave_obligatoria_ausente_es_contrato_roto():
    contenido = copy.deepcopy(datos("perfil_manager.json"))
    del contenido["team_now"][0]["floor"]
    with pytest.raises(ContratoRoto) as e:
        _con_contrato("x", _parsear_plantilla, contenido)
    assert e.value.endpoint == "x"


def test_ficha_con_clave_obligatoria_ausente_es_contrato_roto():
    contenido = copy.deepcopy(datos("ficha_jugador.json"))
    del contenido["player"]["value"]
    with pytest.raises(ContratoRoto) as e:
        _con_contrato("x", _parsear_jugador, contenido)
    assert e.value.endpoint == "x"


def test_con_contrato_deja_pasar_los_datos_correctos():
    assert _con_contrato("x", _parsear_saldo, datos("saldo.json")).actual == 3000000


# --- Red simulada ---------------------------------------------------------------


class RespuestaFalsa:
    def __init__(self, status_code=200, texto="", cuerpo=None, json_valido=True):
        self.status_code = status_code
        self.text = texto
        self._cuerpo = cuerpo
        self._json_valido = json_valido

    def json(self):
        if not self._json_valido:
            raise ValueError("no es JSON")
        return self._cuerpo


def _ok(data) -> RespuestaFalsa:
    return RespuestaFalsa(cuerpo={"status": "ok", "data": data})


def _pagina_inicio() -> RespuestaFalsa:
    return RespuestaFalsa(texto=texto("fg_cfg.html"))


class Red:
    """Sustituye a la red: guarda las llamadas y las esperas."""

    def __init__(self):
        self.llamadas = []
        self.esperas = []
        self.manejador = None

    def cliente(self, monkeypatch, manejador, **kwargs):
        self.manejador = manejador
        opciones = {"pausa_min_s": 1, "pausa_max_s": 3, "max_peticiones": 50}
        opciones.update(kwargs)
        cliente = MisterClient(COOKIE, **opciones)
        monkeypatch.setattr(cliente._session, "request", self._request)
        return cliente

    def _request(self, metodo, url, data=None, **kwargs):
        self.llamadas.append((metodo, url, data))
        return self.manejador(metodo, url, data)


@pytest.fixture
def red(monkeypatch):
    r = Red()
    monkeypatch.setattr(api.time, "sleep", r.esperas.append)
    monkeypatch.setattr(api.random, "uniform", lambda a, b: 2.0)
    original = r.cliente
    r.cliente = lambda manejador, **kw: original(monkeypatch, manejador, **kw)
    return r


def _servidor(rutas: dict):
    """Manejador: la página de inicio y, por ruta, la respuesta de cada POST."""

    def manejador(metodo, url, datos):
        if metodo == "GET" and url == URL_INICIO:
            return _pagina_inicio()
        respuesta = rutas[url.removeprefix(BASE)]
        return respuesta(datos) if callable(respuesta) else respuesta

    return manejador


def test_sesion_toma_x_auth_y_manager_de_la_pagina_inicial(red):
    cliente = red.cliente(_servidor({}))
    assert cliente.manager_id == 900001
    assert cliente.liga_id == 800001
    assert cliente._session.headers["X-Auth"] == "0" * 32
    assert red.llamadas[0][:2] == ("GET", URL_INICIO)


def test_get_equipos_sale_de_la_configuracion_sin_peticiones_extra(red):
    cliente = red.cliente(_servidor({}))
    cliente.manager_id  # noqa: B018 - abre la sesión (1 petición)
    cliente._cfg["teams"] = {"3": {"id": 3, "name": "Barcelona", "active": True}}
    assert cliente.get_equipos() == [EquipoLaLiga(3, "Barcelona", True)]
    assert len(red.llamadas) == 1


def test_get_saldo_hace_dos_peticiones_y_una_pausa(red):
    cliente = red.cliente(_servidor({"/ajax/balance": _ok(datos("saldo.json"))}))
    saldo = cliente.get_saldo()

    assert saldo == Saldo(3000000, 3000000, 25000000)
    assert [(m, u.removeprefix(BASE)) for m, u, _ in red.llamadas] == [
        ("GET", "/feed"),
        ("POST", "/ajax/balance"),
    ]
    assert red.esperas == [2.0]


def test_401_es_token_caducado(red):
    cliente = red.cliente(lambda *a: RespuestaFalsa(401))
    with pytest.raises(TokenCaducado):
        cliente.get_saldo()


def test_redireccion_es_token_caducado(red):
    cliente = red.cliente(lambda *a: RespuestaFalsa(302))
    with pytest.raises(TokenCaducado):
        cliente.get_saldo()


def test_pagina_inicial_sin_sesion_es_token_caducado(red):
    cliente = red.cliente(lambda *a: RespuestaFalsa(texto="<html>login</html>"))
    with pytest.raises(TokenCaducado):
        cliente.get_saldo()


def test_500_siempre_agota_los_reintentos_con_espera_exponencial(red):
    cliente = red.cliente(lambda *a: RespuestaFalsa(500))
    with pytest.raises(MisterNoDisponible):
        cliente.get_saldo()

    assert len(red.llamadas) == 4
    # Tras cada fallo, espera exponencial (2, 4, 8); antes de cada reintento, la
    # pausa aleatoria (2.0 simulada).
    assert red.esperas == [2, 4, 8]


def test_503_seguido_de_200_tiene_exito(red):
    respuestas = iter([RespuestaFalsa(503), _pagina_inicio(), _ok(datos("saldo.json"))])
    cliente = red.cliente(lambda *a: next(respuestas))
    assert cliente.get_saldo().actual == 3000000
    assert len(red.llamadas) == 3


def test_timeout_cuenta_como_fallo_reintentable(red):
    pendientes = [requests.Timeout("lento")]

    def manejador(metodo, url, datos):
        if pendientes:
            raise pendientes.pop()
        return _pagina_inicio()

    cliente = red.cliente(manejador)
    assert cliente.manager_id == 900001
    assert len(red.llamadas) == 2


def test_una_respuesta_cortada_a_medias_tambien_se_reintenta(red):
    pendientes = [requests.exceptions.ChunkedEncodingError("cortada")]

    def manejador(metodo, url, datos):
        if pendientes:
            raise pendientes.pop()
        return _pagina_inicio()

    assert red.cliente(manejador).manager_id == 900001


def test_timeout_permanente_es_mister_no_disponible(red):
    def manejador(metodo, url, datos):
        raise requests.Timeout("lento")

    cliente = red.cliente(manejador)
    with pytest.raises(MisterNoDisponible):
        cliente.get_saldo()
    assert len(red.llamadas) == 4


def test_404_es_contrato_roto(red):
    cliente = red.cliente(_servidor({"/ajax/balance": RespuestaFalsa(404)}))
    with pytest.raises(ContratoRoto):
        cliente.get_saldo()


def test_status_error_es_contrato_roto(red):
    error = RespuestaFalsa(cuerpo={"status": "error"})
    cliente = red.cliente(_servidor({"/ajax/balance": error}))
    with pytest.raises(ContratoRoto):
        cliente.get_saldo()


def test_respuesta_no_json_es_contrato_roto(red):
    rota = RespuestaFalsa(json_valido=False)
    cliente = red.cliente(_servidor({"/ajax/balance": rota}))
    with pytest.raises(ContratoRoto):
        cliente.get_saldo()


def test_el_tope_de_peticiones_se_respeta(red):
    cliente = red.cliente(
        _servidor({"/ajax/balance": _ok(datos("saldo.json"))}), max_peticiones=2
    )
    cliente.get_saldo()
    with pytest.raises(LimitePeticiones):
        cliente.get_saldo()
    assert len(red.llamadas) == 2


def test_get_estadisticas_jornada_pide_jugador_y_jornada(red):
    cliente = red.cliente(
        _servidor({"/ajax/player-gameweek": _ok(datos("jornada_titular.json"))})
    )
    est = cliente.get_estadisticas_jornada(58954, 4051)

    assert est.minutos == 90
    assert red.llamadas[-1][2] == {"id_gameweek": 4051, "id_player": 58954}


def test_estadisticas_con_400_es_none_y_no_se_reintenta(red):
    cliente = red.cliente(_servidor({"/ajax/player-gameweek": RespuestaFalsa(400)}))
    assert cliente.get_estadisticas_jornada(1, 4051) is None
    assert len(red.llamadas) == 2  # la página de inicio y una sola petición
    assert red.esperas == [2.0]  # solo la pausa entre peticiones, sin reintento


def test_estadisticas_con_404_es_contrato_roto(red):
    cliente = red.cliente(_servidor({"/ajax/player-gameweek": RespuestaFalsa(404)}))
    with pytest.raises(ContratoRoto):
        cliente.get_estadisticas_jornada(1, 4051)


def test_un_400_en_otro_endpoint_sigue_siendo_contrato_roto(red):
    cliente = red.cliente(_servidor({"/ajax/balance": RespuestaFalsa(400)}))
    with pytest.raises(ContratoRoto):
        cliente.get_saldo()


# --- Ofertas recibidas ------------------------------------------------------------


def _ofertas_con(**cambios) -> dict:
    """El fixture de ofertas con `cambios` en la oferta principal y en su lista."""
    d = copy.deepcopy(datos("ofertas_recibidas.json"))
    entrada = d["offers"]["48657"]
    entrada.update(cambios)
    entrada["offers"][0].update(cambios)
    return d


def test_ofertas_recibidas_se_parsean():
    (oferta,) = _parsear_ofertas_recibidas(datos("ofertas_recibidas.json"))
    assert oferta == OfertaRecibida(
        oferta_id=700021,
        jugador_id=48657,
        ofertante_id=900006,
        importe=21318000,
        tipo="normal",
        dias_cesion=0,
        trueque=(),
        estado="pending",
        publica=False,
        caduca=None,
    )


def test_ofertas_recibidas_sin_ninguna_es_una_lista_vacia():
    # PHP devuelve [] en vez de {} cuando no hay ofertas.
    assert _parsear_ofertas_recibidas({"count": {}, "offers": []}) == []
    assert _parsear_ofertas_recibidas({"count": {}, "offers": {}}) == []
    # Así responde Mister de verdad cuando no hay ninguna: sin `offers`.
    assert _parsear_ofertas_recibidas({"count": {"total": 0, "pending": 0}}) == []


def test_ofertas_recibidas_aplana_todas_las_ofertas_de_un_jugador():
    d = copy.deepcopy(datos("ofertas_recibidas.json"))
    segunda = copy.deepcopy(d["offers"]["48657"]["offers"][0])
    segunda.update(id_bid=700022, bid=22000000, id_uc=900007)
    d["offers"]["48657"]["offers"].append(segunda)
    ofertas = _parsear_ofertas_recibidas(d)
    assert [(o.oferta_id, o.importe, o.ofertante_id) for o in ofertas] == [
        (700021, 21318000, 900006),
        (700022, 22000000, 900007),
    ]


def test_ofertas_recibidas_con_lista_vacia_usan_la_oferta_principal():
    d = datos("ofertas_recibidas.json")
    d["offers"]["48657"]["offers"] = []
    (oferta,) = _parsear_ofertas_recibidas(d)
    assert (oferta.oferta_id, oferta.importe) == (700021, 21318000)


def test_ofertas_recibidas_aceptan_el_trueque_con_ids_o_con_jugadores():
    con_ids = _parsear_ofertas_recibidas(_ofertas_con(barter=[101, "102"]))
    assert con_ids[0].trueque == (101, 102)
    con_objetos = _parsear_ofertas_recibidas(
        _ofertas_con(barter=[{"id": 101, "name": "A"}, {"id": 102, "name": "B"}])
    )
    assert con_objetos[0].trueque == (101, 102)


def test_ofertas_recibidas_cesion_publica_y_caducidad():
    d = _ofertas_con(
        type="loan", days=3, public=1, expiration_date="2026-10-28 05:00:00"
    )
    (oferta,) = _parsear_ofertas_recibidas(d)
    assert (oferta.tipo, oferta.dias_cesion, oferta.publica) == ("loan", 3, True)
    assert oferta.caduca == datetime(2026, 10, 28, 4, 0, tzinfo=UTC)


def test_ofertas_recibidas_con_clave_obligatoria_ausente_es_contrato_roto():
    d = datos("ofertas_recibidas.json")
    del d["offers"]["48657"]["offers"][0]["bid"]
    with pytest.raises(ContratoRoto):
        _con_contrato("ofertas recibidas", _parsear_ofertas_recibidas, d)
    with pytest.raises(ContratoRoto):
        _con_contrato("ofertas recibidas", _parsear_ofertas_recibidas, {})
    # Sin `offers` pero con el contador diciendo que hay alguna.
    with pytest.raises(ContratoRoto):
        _con_contrato(
            "ofertas recibidas",
            _parsear_ofertas_recibidas,
            {"count": {"total": 1, "pending": 1}},
        )


def test_get_ofertas_recibidas_pide_el_endpoint_con_cuerpo_vacio(red):
    ruta = "/ajax/sw/offers-received"
    cliente = red.cliente(_servidor({ruta: _ok(datos("ofertas_recibidas.json"))}))
    (oferta,) = cliente.get_ofertas_recibidas()

    assert oferta.importe == 21318000
    assert [(m, u.removeprefix(BASE), d) for m, u, d in red.llamadas][1:] == [
        ("POST", ruta, {"post": ""})
    ]


def test_get_ofertas_recibidas_con_respuesta_rota_es_contrato_roto(red):
    ruta = "/ajax/sw/offers-received"
    cliente = red.cliente(_servidor({ruta: _ok({"count": {}})}))
    with pytest.raises(ContratoRoto):
        cliente.get_ofertas_recibidas()


def test_catalogo_pagina_hasta_recibir_una_pagina_vacia(red):
    def listado(peticion):
        if peticion["offset"] == 0:
            return _ok(datos("lista_jugadores.json"))
        return _ok({"players": []})

    cliente = red.cliente(_servidor({"/ajax/sw/players": listado}))
    jugadores = cliente.get_todos_los_jugadores()

    assert len(jugadores) == 3
    offsets = [d["offset"] for m, u, d in red.llamadas if m == "POST"]
    assert offsets == [0, 50]
    # A 0, estos filtros significan "hasta 0 €" y Mister no devuelve nada.
    cuerpo = red.llamadas[1][2]
    assert "filters[value_to]" not in cuerpo
    assert "filters[clause_to]" not in cuerpo


def test_feed_con_desde_devuelve_solo_lo_posterior_y_una_pagina(red):
    cliente = red.cliente(_servidor({"/ajax/feed": _ok(datos("feed_pagina.json"))}))
    eventos = cliente.get_feed(desde=datetime(2026, 10, 20, 12, 0, tzinfo=UTC))

    assert [e.categoria for e in eventos] == ["transfer"]
    peticiones_feed = [u for m, u, d in red.llamadas if u.endswith("/ajax/feed")]
    assert len(peticiones_feed) == 1


def test_feed_pagina_segun_final_date_y_no_created(red):
    # Mister ordena por `final_date`: un evento creado antes de `desde` pero que
    # se resuelve después no indica que se haya llegado al final.
    pagina = copy.deepcopy(datos("feed_pagina.json"))
    fija = copy.deepcopy(pagina[0])
    fija.update(sticky=1, final_date=None, created="2026-10-27 11:06:51")
    fija["category"] = "market_unified"
    for tarjeta in pagina[1:]:  # creadas antes de `desde`, resueltas después
        tarjeta["final_date"] = "2026-10-22 18:00:00"
    pagina.insert(0, fija)

    def feed(peticion):
        return _ok(pagina if peticion["offset"] == 0 else [])

    cliente = red.cliente(_servidor({"/ajax/feed": feed}))
    eventos = cliente.get_feed(desde=datetime(2026, 10, 20, 12, 0, tzinfo=UTC))

    offsets = [d["offset"] for m, u, d in red.llamadas if u.endswith("/ajax/feed")]
    assert offsets == [0, 20]
    # Se incluyen por `final_date`, aunque `created` sea anterior a `desde`.
    assert [e.categoria for e in eventos] == [
        "market_unified", "transfer", "gameweek_end_pools", "gameweek_end",
    ]  # fmt: skip
    assert eventos[0].fecha_final is None


def test_feed_sigue_paginando_si_una_pagina_no_trae_final_date(red):
    pagina = copy.deepcopy(datos("feed_pagina.json"))
    for tarjeta in pagina:
        tarjeta["final_date"] = None

    def feed(peticion):
        return _ok(pagina if peticion["offset"] == 0 else [])

    cliente = red.cliente(_servidor({"/ajax/feed": feed}))
    cliente.get_feed(desde=datetime(2026, 10, 20, 12, 0, tzinfo=UTC))

    offsets = [d["offset"] for m, u, d in red.llamadas if u.endswith("/ajax/feed")]
    assert offsets == [0, 20]


def test_el_final_del_feed_no_es_contrato_roto(red):
    def feed(peticion):
        if peticion["offset"] == 0:
            return _ok(datos("feed_pagina.json"))
        return RespuestaFalsa(cuerpo={"status": "end"})

    cliente = red.cliente(_servidor({"/ajax/feed": feed}))
    eventos = cliente.get_feed(desde=datetime(2020, 1, 1, tzinfo=UTC))
    assert len(eventos) == 3


def test_la_sesion_va_en_la_cookie_refresh_token():
    cliente = api.MisterClient("secreto")
    cookies = {c.name: c.value for c in cliente._session.cookies}
    assert cookies == {"refresh-token": "secreto"}


def test_feed_sin_desde_pagina_todo_hasta_una_pagina_vacia(red):
    def feed(peticion):
        return _ok(datos_feed if peticion["offset"] == 0 else [])

    datos_feed = datos("feed_pagina.json")
    cliente = red.cliente(_servidor({"/ajax/feed": feed}))
    assert len(cliente.get_feed()) == 3
    offsets = [d["offset"] for m, u, d in red.llamadas if u.endswith("/ajax/feed")]
    assert offsets == [0, 20]


def test_feed_sin_desde_termina_con_status_end(red):
    def feed(peticion):
        if peticion["offset"] == 0:
            return _ok(datos_feed)
        return RespuestaFalsa(cuerpo={"status": "end"})

    datos_feed = datos("feed_pagina.json")
    cliente = red.cliente(_servidor({"/ajax/feed": feed}))
    assert len(cliente.get_feed(None)) == 3


@pytest.mark.parametrize(
    "respuesta",
    [
        RespuestaFalsa(500),
        RespuestaFalsa(404),
        RespuestaFalsa(401),
        RespuestaFalsa(cuerpo={"status": "error"}),
        RespuestaFalsa(json_valido=False),
    ],
)
def test_los_errores_no_filtran_la_cookie_ni_x_auth(red, respuesta):
    secreto_auth = "0" * 32  # el X-Auth de fg_cfg.html
    cliente = red.cliente(_servidor({"/ajax/balance": respuesta}))
    with pytest.raises(api.MisterError) as e:
        cliente.get_saldo()
    assert COOKIE not in str(e.value)
    assert secreto_auth not in str(e.value)


def test_estadisticas_sin_valor_de_inicio_no_son_contrato_roto():
    # Jornadas antiguas de fichajes recientes: Mister no da "value".
    contenido = copy.deepcopy(datos("jornada_titular.json"))
    del contenido["value"]
    est = _parsear_estadisticas_jornada(contenido)
    assert est.valor_inicio is None
    assert est.minutos == 90


def test_estadisticas_con_goles_sin_numero_no_son_contrato_roto():
    # Partido aplazado o suspendido: Mister da "-" en los goles.
    contenido = copy.deepcopy(datos("jornada_titular.json"))
    contenido["goals_home"] = contenido["goals_away"] = "-"
    est = _parsear_estadisticas_jornada(contenido)
    assert (est.goles_favor, est.goles_contra) == (None, None)


def test_get_estadisticas_jornada_de_partido_aplazado_es_none(red):
    aplazado = copy.deepcopy(datos("jornada_titular.json"))
    aplazado.update(status="postponed", points="-")
    cliente = red.cliente(_servidor({"/ajax/player-gameweek": _ok(aplazado)}))
    assert cliente.get_estadisticas_jornada(58954, 4049) is None


def test_clasificacion_con_mil_puntos_o_mas():
    html = texto("clasificacion.html").replace(
        '<div class="points"> 574 <span>', '<div class="points"> 1.002 <span>', 1
    )
    puntos = sorted(m.puntos for m in _parsear_clasificacion(html))
    assert 1002 in puntos and 1 not in puntos


def test_catalogo_con_un_jugador_sin_valor_no_falla():
    contenido = copy.deepcopy(datos("lista_jugadores.json"))
    contenido["players"][0]["value"] = None
    contenido["players"][1]["prev_value"] = None
    jugadores = _parsear_catalogo(contenido)
    assert len(jugadores) == len(contenido["players"]) - 1
    assert jugadores[0].valor_anterior is None  # no se inventa


@pytest.mark.parametrize(("rotos", "falla"), [(2, False), (6, True)])
def test_los_ilegibles_se_cuentan_en_todo_el_listado(monkeypatch, rotos, falla):
    """Dos en una página de 50 no son un cambio de la respuesta; muchos, sí."""
    base = datos("lista_jugadores.json")["players"][0]
    filas = [{**base, "id": n} for n in range(150)]
    for fila in filas[:rotos]:
        fila["value"] = None
    paginas = iter([filas[:50], filas[50:100], filas[100:], []])
    cliente = object.__new__(MisterClient)
    monkeypatch.setattr(
        cliente, "_pedir_json", lambda *a, **k: {"players": next(paginas)}
    )
    if falla:
        with pytest.raises(ContratoRoto, match="6 jugadores ilegibles"):
            cliente.get_todos_los_jugadores()
    else:
        assert len(cliente.get_todos_los_jugadores()) == 148


def test_en_una_plantilla_un_valor_vacio_es_el_de_ayer():
    perfil = copy.deepcopy(datos("perfil_manager.json"))
    uno, otro = perfil["team_now"][:2]
    uno["value"], otro["prev_value"], otro["points"] = None, None, None
    a, b = _parsear_plantilla(perfil).jugadores[:2]
    assert a.valor == a.valor_anterior == round(float(uno["prev_value"]))
    assert b.valor_anterior == b.valor and b.puntos == 0
