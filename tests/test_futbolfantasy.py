from collections import Counter
from pathlib import Path

import pytest
import requests

from core.models import EstadoExterno
from core.sources import futbolfantasy as ff
from core.sources.base import FuenteNoDisponible, crear_sesion

FIXTURES = Path(__file__).parent / "fixtures" / "futbolfantasy"
URL_PARTIDO = "https://www.futbolfantasy.com/partidos/22532-villarreal-espanyol"


def pagina(nombre: str) -> str:
    return (FIXTURES / nombre).read_text(encoding="utf-8")


def _por_id(estados: list[EstadoExterno]) -> dict[str, EstadoExterno]:
    return {e.id_externo: e for e in estados}


# --- Lesionados ---------------------------------------------------------------


def test_lesionados_koundé_disponible_con_probabilidad_y_vuelta():
    estados, _ = ff.parsear_lesionados(pagina("lesionados.html"))
    kounde = _por_id(estados)["jules-kounde"]
    assert kounde == EstadoExterno(
        fuente="futbolfantasy",
        id_externo="jules-kounde",
        nombre="Jules Koundé",
        equipo_externo="barcelona",
        estado="disponible",
        probabilidad=0.6,
        detalle="Esguince de tobillo",
        desde="Desde 17/10 (10 días)",
        vuelta="Baja hasta finales de octubre",
    )


def test_lesionados_distingue_los_tres_iconos_y_los_equipos():
    estados, _ = ff.parsear_lesionados(pagina("lesionados.html"))
    por_id = _por_id(estados)
    assert por_id["facundo-garces"].estado == "lesion"
    assert por_id["facundo-garces"].probabilidad == 0.0
    assert por_id["oihan-sancet"].estado == "duda"
    assert por_id["oihan-sancet"].probabilidad == 0.1
    assert Counter(e.equipo_externo for e in estados) == {
        "alaves": 2,
        "athletic": 4,
        "barcelona": 6,
    }
    assert {e.estado for e in estados} == {"lesion", "duda", "disponible"}


def test_lesionados_trae_los_partidos_de_la_jornada():
    _, partidos = ff.parsear_lesionados(pagina("lesionados.html"))
    assert len(partidos) == 10
    assert partidos[0] == URL_PARTIDO
    assert partidos[4].endswith("/22526-barcelona-alaves")
    assert ff.parsear_jornada(pagina("lesionados.html")) == 11


def test_lesionados_sin_jugadores_es_html_cambiado():
    with pytest.raises(FuenteNoDisponible, match="no hay ningún jugador"):
        ff.parsear_lesionados("<html><body>otra cosa</body></html>")
    seccion_rota = "<section class='mod lesionados'></section>"
    with pytest.raises(FuenteNoDisponible, match="HTML cambiado"):
        ff.parsear_lesionados(seccion_rota)
    with pytest.raises(FuenteNoDisponible):
        ff.parsear_lesionados("")


def test_lesionados_con_icono_desconocido_es_html_cambiado():
    html = pagina("lesionados.html").replace("duda_box_min.png", "otra_cosa.png")
    with pytest.raises(FuenteNoDisponible, match="HTML cambiado"):
        ff.parsear_lesionados(html)


def test_lesionados_sin_bloque_de_partidos_devuelve_lista_vacia():
    html = pagina("lesionados.html").replace("Posibles onces", "Otra cosa")
    estados, partidos = ff.parsear_lesionados(html)
    assert estados
    assert partidos == []


# --- Sancionados --------------------------------------------------------------


def test_sancionados_se_parsean_con_equipo_y_detalle():
    estados = ff.parsear_sancionados(pagina("sancionados.html"))
    assert [(e.id_externo, e.equipo_externo, e.estado) for e in estados] == [
        ("facundo-bernal", "betis", "sancion"),
        ("mario-martin", "getafe", "sancion"),
        ("johan-mojica", "getafe", "sancion"),
    ]
    assert estados[0].nombre == "Facundo Bernal"
    assert estados[0].detalle == "Sanción disciplinaria (3/4)"
    assert estados[0].probabilidad is None


def _sancionado(foto: str, jugador: str | None) -> str:
    enlace = (
        f"<a class='jugador' href='https://www.futbolfantasy.com/jugadores/{jugador}'>"
        f"{jugador}</a>"
        if jugador
        else ""
    )
    return (
        "<div class='elemento sancionado'>"
        f"<div class='fotocontainer'><img data-src='{foto}'></div>{enlace}"
        "<span class='sancion'>Sanción disciplinaria (1/2)</span></div>"
    )


def _pagina_sancionados(*elementos: str) -> str:
    return (
        "<div class='lesionados_subwrapper'><section class='mod sancionados'>"
        "<a href='https://www.futbolfantasy.com/laliga/equipos/espanyol'>Espanyol</a>"
        f"{''.join(elementos)}</section></div>"
    )


def test_sancionados_se_salta_a_los_entrenadores():
    html = _pagina_sancionados(
        _sancionado("/uploads/images/entrenadores/ficha/113.png", None),
        _sancionado("/uploads/images/jugadores/ficha/1.png", "pere-milla"),
    )
    estados = ff.parsear_sancionados(html)
    assert [(e.id_externo, e.equipo_externo) for e in estados] == [
        ("pere-milla", "espanyol")
    ]


def test_sancionado_sin_enlace_que_no_es_entrenador_es_html_cambiado():
    html = _pagina_sancionados(
        _sancionado("/uploads/images/jugadores/ficha/1.png", None)
    )
    with pytest.raises(FuenteNoDisponible, match="HTML cambiado"):
        ff.parsear_sancionados(html)


def test_sancionados_vacio_es_legitimo_pero_sin_contenedor_es_error():
    assert ff.parsear_sancionados("<div class='lesionados_subwrapper'></div>") == []
    with pytest.raises(FuenteNoDisponible, match="falta el contenedor"):
        ff.parsear_sancionados("<html><body>otra web</body></html>")


# --- Partido ------------------------------------------------------------------


def test_partido_titulares_suplentes_y_equipos():
    jugadores = ff.parsear_partido(
        pagina("partido_villarreal_espanyol.html"), URL_PARTIDO
    )
    cuenta = Counter((j.equipo_externo, j.rol) for j in jugadores)
    assert cuenta[("villarreal", "titular")] == 11
    assert cuenta[("espanyol", "titular")] == 11
    assert cuenta[("villarreal", "suplente")] == 12
    assert cuenta[("espanyol", "suplente")] == 14
    assert {j.partido_externo for j in jugadores} == {"22532-villarreal-espanyol"}
    assert len({j.id_externo for j in jugadores}) == len(jugadores)


def test_partido_probabilidades_y_casos_especiales():
    jugadores = ff.parsear_partido(
        pagina("partido_villarreal_espanyol.html"), URL_PARTIDO
    )
    por_id = {j.id_externo: j for j in jugadores}
    gulacsi = por_id["peter-gulacsi"]
    assert (gulacsi.equipo_externo, gulacsi.rol, gulacsi.probabilidad) == (
        "villarreal",
        "titular",
        0.9,
    )
    # El enlace de la camiseta es "#": el jugador sale de los enlaces del hueco.
    assert por_id["tajon-buchanan"].probabilidad == 0.5
    assert por_id["tajon-buchanan"].rol == "titular"
    # Un candidato alternativo del mismo hueco es suplente en su sitio.
    assert por_id["gerard-moreno"].rol == "suplente"
    # Sin porcentaje en la página.
    assert por_id["quilindschy-hartman"].probabilidad is None
    assert por_id["quilindschy-hartman"].equipo_externo == "espanyol"
    assert por_id["javi-puado"].rol == "suplente"
    assert por_id["javi-puado"].equipo_externo == "espanyol"
    assert por_id["javi-puado"].probabilidad == 0.1


def test_partido_sin_alineaciones_o_sin_jugadores_es_error():
    with pytest.raises(FuenteNoDisponible, match="faltan las alineaciones"):
        ff.parsear_partido("<html></html>", URL_PARTIDO)
    vacio = pagina("partido_villarreal_espanyol.html").replace(
        "camiseta-wrapper", "otra-clase"
    )
    with pytest.raises(FuenteNoDisponible, match="no hay ningún jugador"):
        ff.parsear_partido(vacio, URL_PARTIDO)


def test_partido_con_url_rara_es_error():
    with pytest.raises(FuenteNoDisponible):
        ff.parsear_partido(pagina("partido_villarreal_espanyol.html"), "https://x.es/a")


def test_id_partido():
    assert ff.id_partido(URL_PARTIDO + "?x=1") == "22532-villarreal-espanyol"


# --- Red simulada -------------------------------------------------------------


class RespuestaFalsa:
    def __init__(self, texto: str = "", status_code: int = 200):
        self.text = texto
        self.status_code = status_code
        self.encoding = None


class SesionFalsa:
    def __init__(self, paginas: dict[str, str | int | Exception]):
        self.paginas = paginas
        self.pedidas: list[str] = []
        self.ultima: RespuestaFalsa | None = None

    def get(self, url, *, timeout, allow_redirects):
        self.pedidas.append(url)
        assert timeout == ff.TIMEOUT_S
        assert allow_redirects is True
        respuesta = self.paginas[url]
        if isinstance(respuesta, Exception):
            raise respuesta
        if isinstance(respuesta, int):
            return RespuestaFalsa(status_code=respuesta)
        self.ultima = RespuestaFalsa(respuesta)
        return self.ultima


@pytest.fixture
def esperas(monkeypatch):
    lista: list[float] = []
    monkeypatch.setattr(ff.time, "sleep", lista.append)
    return lista


def test_obtener_estados_hace_dos_peticiones_con_pausa(esperas):
    sesion = SesionFalsa(
        {
            ff.URL_LESIONADOS: pagina("lesionados.html"),
            ff.URL_SANCIONADOS: pagina("sancionados.html"),
        }
    )
    estados, partidos = ff.obtener_estados(sesion, 4)
    assert sesion.pedidas == [ff.URL_LESIONADOS, ff.URL_SANCIONADOS]
    assert esperas == [4]
    assert Counter(e.estado for e in estados)["sancion"] == 3
    assert len(estados) == 12 + 3
    assert len(partidos) == 10


@pytest.mark.parametrize(
    "fallo",
    [503, 404, requests.Timeout(), requests.ConnectionError()],
)
def test_obtener_estados_convierte_los_fallos_de_red(esperas, fallo):
    sesion = SesionFalsa({ff.URL_LESIONADOS: fallo})
    with pytest.raises(FuenteNoDisponible):
        ff.obtener_estados(sesion, 1)


def test_obtener_estados_con_html_vacio_es_error(esperas):
    sesion = SesionFalsa({ff.URL_LESIONADOS: "<html></html>"})
    with pytest.raises(FuenteNoDisponible):
        ff.obtener_estados(sesion, 1)


def test_obtener_alineaciones_salta_un_partido_roto_y_sigue(esperas):
    otro = "https://www.futbolfantasy.com/partidos/22528-levante-atletico"
    sesion = SesionFalsa(
        {URL_PARTIDO: pagina("partido_villarreal_espanyol.html"), otro: 500}
    )
    jugadores = ff.obtener_alineaciones(sesion, [otro, URL_PARTIDO], 4)
    assert sesion.pedidas == [otro, URL_PARTIDO]
    assert len(jugadores) == 48
    assert esperas == [4, 4]


def test_obtener_alineaciones_si_fallan_todos_es_error(esperas):
    sesion = SesionFalsa({URL_PARTIDO: 500})
    with pytest.raises(FuenteNoDisponible):
        ff.obtener_alineaciones(sesion, [URL_PARTIDO], 4)


def test_obtener_alineaciones_sin_partidos_devuelve_vacio(esperas):
    assert ff.obtener_alineaciones(SesionFalsa({}), [], 4) == []


def test_descarga_fuerza_utf8_aunque_la_cabecera_no_lo_diga(esperas):
    sesion = SesionFalsa({ff.URL_LESIONADOS: "<html></html>"})
    ff._descargar(sesion, ff.URL_LESIONADOS)
    assert sesion.ultima.encoding == "utf-8"


def test_crear_sesion_identifica_el_proyecto():
    sesion = crear_sesion("mister-bot/0.1 (prueba)")
    assert sesion.headers["User-Agent"] == "mister-bot/0.1 (prueba)"
