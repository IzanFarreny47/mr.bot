import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.tareas as tareas
from core.api_client import ContratoRoto, MisterNoDisponible, TokenCaducado
from core.candado import candado
from core.liga import LigaDistinta
from core.notifier import Aviso, ErrorTelegram, Notifier
from core.scheduler import Tarea
from core.tareas import (
    Entorno,
    Reintentar,
    ejecutar,
    espera_hasta_siguiente,
    hacer_pendientes,
    servicio,
)
from tests.builders import CONFIG_MODELOS as CONFIG

AHORA = datetime(2026, 10, 28, 13, tzinfo=UTC)  # 14:00 en Madrid
INFORME = Tarea(
    "informe:2026-10-28",
    "informe",
    datetime(2026, 10, 28, 7, tzinfo=UTC),
    datetime(2026, 10, 29, 7, tzinfo=UTC),
)


class NotifierFalso:
    def __init__(self):
        self.enviados: list[tuple[str, bool]] = []

    def enviar(self, texto, *, urgente=False):
        self.enviados.append((texto, urgente))
        return 1

    def avisar(self, bd, aviso):
        if aviso.firma is None or not Notifier.es_nuevo(bd, aviso):
            Notifier.anotar(self, bd, aviso)
            return False
        self.enviar(aviso.texto, urgente=aviso.urgente)
        Notifier.anotar(self, bd, aviso)
        return True

    es_nuevo = staticmethod(Notifier.es_nuevo)

    def anotar(self, bd, aviso):
        Notifier.anotar(self, bd, aviso)

    def _ahora(self):
        return AHORA


class Mundo:
    """Sustituye la recogida, el motor y el formato: las tareas se prueban solas."""

    def __init__(self, monkeypatch, bd, *, valores=500):
        self.valores = valores
        self.avisos: list[Aviso] = []
        self.once = SimpleNamespace(titulares=(1, 2, 3), capitan_id=2)
        self.recogidas: list[bool] = []  # ligero de cada recogida
        self.guardados = 0
        self.ilegibles = 0
        self.fallo: BaseException | None = None
        self.notifier = NotifierFalso()
        self.reloj = AHORA
        self.e = Entorno(
            CONFIG,
            bd,
            self.notifier,
            lambda: SimpleNamespace(peticiones=0),
            lambda: self.reloj,
        )
        monkeypatch.setattr(tareas, "recoger_valores", lambda *a, **k: self.valores)
        monkeypatch.setattr(tareas, "recoger", self._recoger)
        monkeypatch.setattr(tareas, "ejecutar_motor", self._motor)
        monkeypatch.setattr(
            tareas, "cargar_datos", lambda *a: SimpleNamespace(valores=[])
        )
        monkeypatch.setattr(tareas, "cargar_situacion", lambda *a: None)
        monkeypatch.setattr(tareas.mensajes, "avisos", lambda r: list(self.avisos))
        monkeypatch.setattr(
            tareas.mensajes,
            "informe",
            lambda r, c, titulo="⚽ MISTER", nuevo=None, **_: titulo,
        )
        monkeypatch.setattr(
            bd, "guardar_recomendaciones", lambda *a: setattr(self, "guardados", 1)
        )

    def _recoger(self, cliente, bd, config, *, ligero):
        if self.fallo is not None:
            raise self.fallo
        self.recogidas.append(ligero)
        return SimpleNamespace(completo=True, rivales_ilegibles=self.ilegibles)

    def _motor(self, *a):
        return SimpleNamespace(
            fecha_corte=self.reloj,
            once=self.once,
            recomendaciones=("algo",),
            inputs={},
        )

    def titulos(self):
        return [t for t, _ in self.notifier.enviados]


@pytest.fixture
def mundo(monkeypatch, bd):
    # El semanal del lunes anterior y la copia de hoy, ya hechos: los tests van de
    # las demás tareas.
    for clave, tipo, momento in (
        ("semanal:2026-10-26", "semanal", datetime(2026, 10, 26, 8, tzinfo=UTC)),
        ("copia:2026-10-28", "copia", datetime(2026, 10, 28, 2, tzinfo=UTC)),
    ):
        bd.marcar_tarea(clave, tipo, momento, momento, "hecha")
    return Mundo(monkeypatch, bd)


def test_el_informe_espera_a_que_mister_actualice_los_valores(mundo):
    mundo.valores = 0
    mundo.reloj = INFORME.momento + timedelta(minutes=10)
    with pytest.raises(Reintentar) as r:
        ejecutar(INFORME, mundo.e)
    assert r.value.en == timedelta(minutes=30)
    assert mundo.recogidas == [] and mundo.titulos() == []
    # Pasados los reintentos (4 × 30 min desde las 08:00), se manda igual.
    mundo.reloj = INFORME.momento + timedelta(hours=2, minutes=1)
    assert ejecutar(INFORME, mundo.e) == "enviado"
    assert mundo.recogidas == [False]  # recogida completa
    assert mundo.titulos() == ["⚽ MISTER"]


def test_el_informe_con_valores_nuevos_se_manda_y_guarda(mundo):
    assert ejecutar(INFORME, mundo.e) == "enviado"
    assert mundo.titulos() == ["⚽ MISTER"]
    assert mundo.guardados == 1


def vigilar() -> Tarea:
    return Tarea("vigilar:x", "vigilar", AHORA, AHORA + timedelta(hours=4))


def test_vigilar_sin_nada_urgente_nuevo_no_manda_ni_guarda(mundo):
    mundo.avisos = [Aviso("bajas"), Aviso("clausulazos", firma=[5], urgente=False)]
    assert ejecutar(vigilar(), mundo.e) == "sin_novedad"
    assert mundo.recogidas == [True]  # ligera
    assert mundo.titulos() == [] and mundo.guardados == 0
    # Lo no urgente no se ha anotado: el informe lo contará.
    assert mundo.e.bd.firma_aviso("clausulazos") is None


def test_vigilar_avisa_una_vez_de_lo_urgente_nuevo(mundo):
    mundo.avisos = [Aviso("bajas", firma=[[7, "lesionado"]])]
    assert ejecutar(vigilar(), mundo.e) == "enviado"
    assert mundo.notifier.enviados == [("🔔 AVISO", True)]
    assert mundo.guardados == 1
    assert ejecutar(vigilar(), mundo.e) == "sin_novedad"  # ya avisado


def pre(tipo: str) -> Tarea:
    return Tarea(f"{tipo}:4052", tipo, AHORA, AHORA + timedelta(hours=3), 4052)


def test_el_repaso_antes_del_partido_solo_si_algo_cambia(mundo):
    assert ejecutar(pre("prejornada"), mundo.e) == "enviado"
    assert mundo.titulos() == ["⏱️ PREJORNADA"]
    assert ejecutar(pre("prejornada_cambios"), mundo.e) == "sin_cambios"
    assert len(mundo.titulos()) == 1
    mundo.once = SimpleNamespace(titulares=(1, 2, 4), capitan_id=2)  # cae un titular
    assert ejecutar(pre("prejornada_cambios"), mundo.e) == "enviado"
    assert mundo.notifier.enviados[-1] == ("🔄 CAMBIOS ANTES DE LA JORNADA", True)


def test_sin_prejornada_el_repaso_se_manda(mundo):
    assert ejecutar(pre("prejornada_cambios"), mundo.e) == "enviado"


def test_sin_red_o_con_mister_caido_se_reintenta(mundo):
    mundo.fallo = MisterNoDisponible("mercado", "HTTP 503")
    with pytest.raises(Reintentar) as r:
        ejecutar(vigilar(), mundo.e)
    assert r.value.en == timedelta(minutes=15)
    assert mundo.titulos() == []  # no se avisa de un corte pasajero


def test_con_el_token_caducado_se_avisa_una_vez_y_se_reintenta(mundo):
    mundo.fallo = TokenCaducado("token", "401")
    for _ in range(2):
        with pytest.raises(Reintentar):
            ejecutar(vigilar(), mundo.e)
    (aviso,) = mundo.titulos()
    assert "caducado" in aviso


def test_si_mister_responde_algo_inesperado_se_avisa_y_se_reintenta_despacio(mundo):
    mundo.fallo = ContratoRoto("listado de jugadores", "TypeError: avg")
    for _ in range(2):
        with pytest.raises(Reintentar) as r:
            ejecutar(vigilar(), mundo.e)
        assert r.value.en == timedelta(minutes=60)
    (aviso,) = mundo.titulos()  # una vez, no en cada reintento
    assert "listado de jugadores" in aviso


def test_el_repaso_espera_a_que_la_prejornada_este_hecha(mundo, monkeypatch):
    monkeypatch.setattr(
        tareas.scheduler,
        "pendientes",
        lambda ahora, jornadas, hechas, config: [
            t
            for t in (pre("prejornada"), pre("prejornada_cambios"))
            if t.clave not in hechas
        ],
    )
    mundo.fallo = MisterNoDisponible("feed", "ConnectionError")
    hechas = hacer_pendientes(mundo.e)
    assert [(t.tipo, e) for t, e in hechas] == [("prejornada", "reintentar")]
    # Vuelve la red: primero la prejornada y el repaso ya no repite lo mismo.
    mundo.fallo = None
    hechas = hacer_pendientes(mundo.e)
    assert [(t.tipo, e) for t, e in hechas] == [
        ("prejornada", "enviado"),
        ("prejornada_cambios", "cubierta"),
    ]
    assert mundo.titulos() == ["⏱️ PREJORNADA"]


def test_pendientes_hace_marca_y_no_repite(mundo):
    hechas = hacer_pendientes(mundo.e)
    # A las 14:00 tocan el informe (08:00) y la vigilancia de las 13:00, que el
    # informe recién mandado ya cubre.
    assert [(t.tipo, estado) for t, estado in hechas] == [
        ("informe", "enviado"),
        ("vigilar", "cubierta"),
    ]
    assert mundo.titulos() == ["⚽ MISTER"]
    assert hacer_pendientes(mundo.e) == []


def test_lo_que_hay_que_reintentar_no_se_marca_y_espera_su_hora(mundo):
    mundo.valores = 0
    mundo.reloj = INFORME.momento + timedelta(minutes=10)
    no_antes: dict = {}
    hechas = hacer_pendientes(mundo.e, no_antes)
    assert ("informe", "reintentar") in [(t.tipo, e) for t, e in hechas]
    assert no_antes["informe:2026-10-28"] == mundo.reloj + timedelta(minutes=30)
    # Antes de su hora no se vuelve a intentar.
    assert [t.tipo for t, _ in hacer_pendientes(mundo.e, no_antes)] == []
    mundo.reloj += timedelta(minutes=31)
    mundo.valores = 500
    hechas = hacer_pendientes(mundo.e, no_antes)
    assert [(t.tipo, e) for t, e in hechas] == [("informe", "enviado")]


def test_un_fallo_del_bot_se_avisa_y_se_da_por_hecha(mundo):
    mundo.fallo = KeyError("value")
    hechas = hacer_pendientes(mundo.e)
    assert {e for _, e in hechas} == {"error"}
    assert any("Error del bot" in t for t in mundo.titulos())
    assert hacer_pendientes(mundo.e) == []


def test_el_candado_no_deja_entrar_a_dos(tmp_path):
    ruta = tmp_path / "tareas.lock"
    with candado(ruta) as primero:
        assert primero
        with candado(ruta) as segundo:
            assert not segundo
    with candado(ruta) as despues:
        assert despues


def test_un_candado_abandonado_no_estorba(tmp_path):
    """El archivo que deja un proceso muerto no bloquea: manda el sistema."""
    ruta = tmp_path / "tareas.lock"
    ruta.write_text("99999", encoding="utf-8")
    with candado(ruta) as mio:
        assert mio
    with candado(ruta) as otra_vez:
        assert otra_vez


def test_si_el_proceso_muere_el_sistema_suelta_el_candado(tmp_path):
    ruta = tmp_path / "tareas.lock"
    codigo = (
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "from core.candado import candado\n"
        "with candado(Path(sys.argv[1])) as mio:\n"
        "    print(mio, flush=True)\n"
        "    time.sleep(30)\n"
    )
    proceso = subprocess.Popen(
        [sys.executable, "-c", codigo, str(ruta)],
        stdout=subprocess.PIPE,
        text=True,
        cwd=Path(__file__).parents[1],
    )
    try:
        assert proceso.stdout.readline().strip() == "True"
        with candado(ruta) as mio:
            assert not mio
    finally:
        proceso.kill()
        proceso.wait()
        proceso.stdout.close()
    with candado(ruta) as mio:
        assert mio


def test_la_espera_va_hasta_la_siguiente_tarea_con_tope():
    # 08:30 de Madrid: la siguiente es vigilar a las 13:00, pero el tope es 15 min.
    ahora = datetime(2026, 10, 28, 7, 30, tzinfo=UTC)
    assert espera_hasta_siguiente(ahora, [], {}, CONFIG) == 15 * 60
    # Un reintento antes del tope manda.
    no_antes = {"informe:x": ahora + timedelta(minutes=5)}
    assert espera_hasta_siguiente(ahora, [], no_antes, CONFIG) == 5 * 60
    # Nunca menos de un segundo.
    no_antes = {"informe:x": ahora + timedelta(milliseconds=10)}
    assert espera_hasta_siguiente(ahora, [], no_antes, CONFIG) == 1.0


def test_el_servicio_hace_lo_pendiente_y_duerme(mundo, tmp_path):
    from contextlib import nullcontext

    vueltas = iter([True, True, False])
    esperas: list[float] = []
    servicio(
        lambda: nullcontext(mundo.e),
        tmp_path / "tareas.lock",
        dormir=esperas.append,
        seguir=lambda: next(vueltas),
    )
    assert mundo.titulos() == ["⚽ MISTER"]  # la segunda vuelta no repite
    assert len(esperas) == 2 and all(0 < s <= 15 * 60 for s in esperas)


# --- Lo que encontró la revisión de la fase -----------------------------------------


def test_sin_prejornada_en_el_calendario_el_repaso_se_hace(mundo, monkeypatch):
    # El primer partido 10 min después del mercado: no hay prejornada, solo repaso.
    monkeypatch.setattr(
        tareas.scheduler,
        "pendientes",
        lambda ahora, jornadas, hechas, config: [
            t for t in (pre("prejornada_cambios"),) if t.clave not in hechas
        ],
    )
    hechas = hacer_pendientes(mundo.e)
    assert [(t.tipo, e) for t, e in hechas] == [("prejornada_cambios", "enviado")]


def test_el_error_de_mister_se_avisa_una_vez_para_todas_las_tareas(mundo):
    mundo.fallo = TokenCaducado("token", "401")
    for tarea in (vigilar(), pre("prejornada"), INFORME):
        with pytest.raises(Reintentar):
            ejecutar(tarea, mundo.e)
    assert len(mundo.titulos()) == 1


def test_el_contrato_roto_no_se_repite_aunque_cambie_el_detalle(mundo):
    for detalle in ("TypeError: avg", "KeyError: value"):
        mundo.fallo = ContratoRoto("listado de jugadores", detalle)
        with pytest.raises(Reintentar):
            ejecutar(vigilar(), mundo.e)
    assert len(mundo.titulos()) == 1
    # Vuelve a ir bien: se olvida, y si vuelve a fallar se avisa otra vez.
    mundo.fallo = None
    mundo.avisos = []
    ejecutar(vigilar(), mundo.e)
    mundo.reloj += timedelta(hours=2)
    mundo.fallo = ContratoRoto("listado de jugadores", "TypeError: avg")
    with pytest.raises(Reintentar):
        ejecutar(vigilar(), mundo.e)
    assert len(mundo.titulos()) == 2


def test_telegram_a_medias_no_repite_el_mensaje(mundo, monkeypatch):
    def corta(*a, **k):
        error = ErrorTelegram("HTTP 500")
        error.enviados = 1
        raise error

    monkeypatch.setattr(tareas, "enviar_telegram", corta)
    assert ejecutar(INFORME, mundo.e) == "parcial"


def test_el_servicio_sigue_si_una_vuelta_falla(tmp_path):
    vueltas = iter([True, True, False])
    esperas: list[float] = []

    def roto():
        raise OSError("config.yaml ilegible")

    servicio(
        roto,
        tmp_path / "tareas.lock",
        dormir=esperas.append,
        seguir=lambda: next(vueltas),
    )
    assert esperas == [15 * 60, 15 * 60]


def test_los_reintentos_se_guardan_entre_vueltas(tmp_path):
    ruta = tmp_path / "reintentos.json"
    assert tareas.cargar_reintentos(ruta) == {}
    no_antes = {"vigilar:x": AHORA + timedelta(minutes=60)}
    tareas.guardar_reintentos(ruta, no_antes)
    assert tareas.cargar_reintentos(ruta) == no_antes
    ruta.write_text("no es json", encoding="utf-8")
    assert tareas.cargar_reintentos(ruta) == {}
    ruta.write_text('{"vigilar:x": null}', encoding="utf-8")
    assert tareas.cargar_reintentos(ruta) == {}


def test_el_informe_evalua_y_un_fallo_al_evaluar_no_lo_para(mundo, monkeypatch):
    evaluadas = []
    monkeypatch.setattr(
        tareas, "evaluar_recomendaciones", lambda bd, ahora: evaluadas.append(ahora)
    )
    assert ejecutar(INFORME, mundo.e) == "enviado"
    assert evaluadas == [AHORA]

    def rota(bd, ahora):
        raise ValueError("dato raro")

    monkeypatch.setattr(tareas, "evaluar_recomendaciones", rota)
    assert ejecutar(INFORME, mundo.e) == "enviado"


def test_el_semanal_manda_el_resumen_sin_sonido(mundo, monkeypatch):
    monkeypatch.setattr(tareas, "evaluar_recomendaciones", lambda bd, ahora: None)
    semanal = Tarea("semanal:x", "semanal", AHORA, AHORA + timedelta(days=7))
    assert ejecutar(semanal, mundo.e) == "enviado"
    ((texto, urgente),) = mundo.notifier.enviados
    assert texto.startswith("📈 <b>SEMANA") and urgente is False
    assert mundo.recogidas == []  # no pide nada a Mister


def test_la_copia_diaria_deja_la_bd_en_la_carpeta_de_copias(mundo, tmp_path):
    copia = Tarea("copia:x", "copia", AHORA, AHORA + timedelta(days=1))
    assert ejecutar(copia, mundo.e) == "hecha"
    assert (tmp_path / "datos" / "copias" / "mister-2026-10-28.db.gz").is_file()


def test_en_otra_liga_se_avisa_una_vez_y_se_reintenta(mundo):
    mundo.fallo = LigaDistinta(800002)
    for _ in range(2):
        with pytest.raises(Reintentar) as r:
            ejecutar(vigilar(), mundo.e)
        assert r.value.en == timedelta(minutes=15)
    (aviso,) = mundo.titulos()
    assert "otra liga" in aviso
    # La copia no habla con Mister: no da el aviso por resuelto (no se repetiría).
    ejecutar(Tarea("copia:x", "copia", AHORA, AHORA), mundo.e)
    with pytest.raises(Reintentar):
        ejecutar(vigilar(), mundo.e)
    assert len(mundo.titulos()) == 1
    # Vuelve a su liga: se olvida, y si vuelve a pasar se avisa otra vez.
    mundo.fallo = None
    ejecutar(vigilar(), mundo.e)
    mundo.reloj += timedelta(hours=2)
    mundo.fallo = LigaDistinta(800002)
    with pytest.raises(Reintentar):
        ejecutar(vigilar(), mundo.e)
    assert len([t for t in mundo.titulos() if "otra liga" in t]) == 2


def test_tras_un_reinicio_el_semanal_no_compara_con_la_semana_anterior(
    mundo, monkeypatch
):
    monkeypatch.setattr(tareas, "evaluar_recomendaciones", lambda bd, ahora: None)
    pedidas = []
    monkeypatch.setattr(
        mundo.e.bd, "foto_liga", lambda momento: pedidas.append(momento)
    )
    semanal = Tarea("semanal:x", "semanal", AHORA, AHORA + timedelta(days=7))
    ejecutar(semanal, mundo.e)
    assert len(pedidas) == 2
    mundo.e.bd.anotar_epoca(AHORA - timedelta(days=2), "detectada", AHORA)
    pedidas.clear()
    ejecutar(semanal, mundo.e)
    assert pedidas == [AHORA]  # solo la de hoy


def test_el_reinicio_se_avisa_una_vez_tras_recoger(mundo):
    mundo.e.bd.anotar_epoca(AHORA - timedelta(hours=1), "detectada", AHORA)
    for _ in range(2):
        ejecutar(vigilar(), mundo.e)
    assert sum("Reinicio" in t for t in mundo.titulos()) == 1


# --- Mister caído, orden de las tareas y avisos (2026-12-24) -------------------------


def caido(mundo, *horas):
    for h in horas:
        mundo.reloj = AHORA + timedelta(hours=h)
        with pytest.raises(Reintentar):
            ejecutar(vigilar(), mundo.e)


def cada_media_hora(desde, hasta):
    return [desde + i / 2 for i in range(int(2 * (hasta - desde)) + 1)]


def test_si_mister_sigue_sin_contestar_se_avisa_una_vez_al_dia(mundo):
    mundo.fallo = MisterNoDisponible("sin red")
    caido(mundo, *cada_media_hora(0, 5.5))
    assert mundo.titulos() == []  # un corte suelto no molesta
    caido(mundo, *cada_media_hora(6, 17.5))
    (aviso,) = mundo.titulos()
    assert "no contesta desde el mié 28/10 a las 14:00" in aviso
    caido(mundo, 18)  # las 08:00 del día siguiente
    assert len(mundo.titulos()) == 2
    # Vuelve: se olvida, y el siguiente corte empieza a contar de cero.
    mundo.fallo = None
    ejecutar(vigilar(), mundo.e)
    mundo.fallo = MisterNoDisponible("sin red")
    caido(mundo, *cada_media_hora(20, 25))
    assert len(mundo.titulos()) == 2


def test_dos_cortes_sueltos_con_el_equipo_apagado_en_medio_no_son_una_caida(mundo):
    mundo.fallo = MisterNoDisponible("sin red")
    caido(mundo, 0, 11)
    assert mundo.titulos() == []


def test_una_recogida_buena_entre_medias_empieza_la_cuenta(mundo, monkeypatch):
    mundo.fallo = MisterNoDisponible("sin red")
    caido(mundo, *cada_media_hora(0, 5.5))
    buena = AHORA + timedelta(hours=5.75)
    monkeypatch.setattr(
        mundo.e.bd, "ultima_recogida_buena", lambda tipo=None: None if tipo else buena
    )
    caido(mundo, 6, 6.5)
    assert mundo.titulos() == []


def test_con_la_jornada_cerca_se_avisa_antes(mundo, monkeypatch):
    monkeypatch.setattr(
        tareas, "jornadas_conocidas", lambda bd: [(1, AHORA + timedelta(hours=8))]
    )
    mundo.fallo = MisterNoDisponible("sin red")
    for horas in (0, 1, 2):
        caido(mundo, horas)
    assert len(mundo.titulos()) == 1


def test_el_token_caducado_se_recuerda_cada_dia(mundo):
    mundo.fallo = TokenCaducado("401")
    for horas in (0, 1, 12, 18, 19):
        caido(mundo, horas)
    assert len(mundo.titulos()) == 2


def test_el_informe_va_antes_que_vigilar_y_lo_cubre(mundo):
    # Equipo encendido a las 14:00: estaban pendientes el informe y la vigilancia.
    hechas = {t.tipo: estado for t, estado in hacer_pendientes(mundo.e)}
    assert hechas == {"informe": "enviado", "vigilar": "cubierta"}
    assert mundo.titulos() == ["⚽ MISTER"]


def test_si_el_informe_espera_se_vigila_igual(mundo):
    mundo.valores = 0
    mundo.reloj = datetime(2026, 10, 28, 7, 10, tzinfo=UTC)
    hechas = [(t.tipo, estado) for t, estado in hacer_pendientes(mundo.e)]
    assert hechas == [("informe", "reintentar"), ("vigilar", "sin_novedad")]


def test_no_se_hace_lo_que_caduca_mientras_se_hacen_las_anteriores(mundo, monkeypatch):
    def lenta(tarea, e):
        mundo.reloj = AHORA + timedelta(hours=4)  # pasada la siguiente vigilancia
        return "error"

    monkeypatch.setitem(tareas._TAREAS, "informe", lenta)
    assert [t.tipo for t, _ in hacer_pendientes(mundo.e)] == ["informe"]


def blindar(*ids):
    return [Aviso("blindar", firma=list(ids) or None, por_elementos=True)]


def test_que_alguien_salga_de_la_lista_no_suena(mundo):
    mundo.avisos = blindar(1, 2)
    assert ejecutar(vigilar(), mundo.e) == "enviado"
    mundo.avisos = blindar(2)
    assert ejecutar(vigilar(), mundo.e) == "sin_novedad"
    mundo.avisos = blindar(1, 2)  # el 1 vuelve a estar en riesgo: es nuevo
    assert ejecutar(vigilar(), mundo.e) == "enviado"
    assert len(mundo.titulos()) == 2


def test_una_firma_de_antes_de_la_actualizacion_no_se_repite(mundo):
    """Las guardadas como hash no se pueden leer, pero la misma no vuelve a sonar."""
    import hashlib

    mundo.e.bd.guardar_aviso("blindar", hashlib.sha256(b"[1, 2]").hexdigest(), AHORA)
    mundo.avisos = blindar(1, 2)
    assert ejecutar(vigilar(), mundo.e) == "sin_novedad"


def test_el_repaso_dice_que_ha_cambiado_y_calla_si_solo_se_resuelve(mundo, monkeypatch):
    nuevos = []
    monkeypatch.setattr(
        tareas.mensajes,
        "informe",
        lambda r, c, titulo="⚽ MISTER", nuevo=None, **_: (
            nuevos.append(nuevo) or titulo
        ),
    )
    previa = Tarea("prejornada:7", "prejornada", AHORA, AHORA + timedelta(hours=9), 7)
    repaso = Tarea(
        "prejornada_cambios:7",
        "prejornada_cambios",
        AHORA,
        AHORA + timedelta(hours=9),
        7,
    )
    mundo.avisos = blindar(1)
    assert ejecutar(previa, mundo.e) == "enviado"
    mundo.avisos = []
    assert ejecutar(repaso, mundo.e) == "sin_cambios"
    mundo.once = SimpleNamespace(titulares=(1, 2, 4), capitan_id=4)
    assert ejecutar(repaso, mundo.e) == "enviado"
    (cambios,) = [n for n in nuevos if n]
    assert [c.split()[0] for c in cambios] == ["entra", "sale", "capitán"]


def test_la_prejornada_de_una_jornada_con_un_partido_adelantado(bd):
    """La 23 de Mister empieza el 2 de diciembre (cuatro equipos la adelantaron), pero
    su prejornada toca en febrero."""
    from tests.test_adelantados import FEBRERO, HOY, _guardar

    _guardar(bd, 1, 1, 2, 8)
    inicios = dict(tareas.jornadas_conocidas(bd))
    assert inicios[4023] == FEBRERO - timedelta(days=3)
    assert inicios[4023] > HOY


def con_jornada(monkeypatch, inicio):
    monkeypatch.setattr(tareas, "jornadas_conocidas", lambda bd: [(4059, inicio)])


def test_informe_y_prejornada_a_la_vez_son_un_solo_mensaje(mundo, monkeypatch):
    """Equipo encendido a las 14:00 con partido a las 16:30: salían dos iguales."""
    con_jornada(monkeypatch, AHORA + timedelta(hours=2.5))
    hechas = {t.tipo: estado for t, estado in hacer_pendientes(mundo.e)}
    assert hechas == {
        "informe": "enviado",
        "prejornada": "cubierta",
        "vigilar": "cubierta",
    }
    assert mundo.titulos() == ["⏱️ PREJORNADA"]
    assert mundo.recogidas == [False]
    mundo.reloj = AHORA + timedelta(hours=1)
    assert ("prejornada_cambios", "sin_cambios") in [
        (t.tipo, estado) for t, estado in hacer_pendientes(mundo.e)
    ]


def test_el_repaso_compara_con_el_informe_de_despues_de_la_prejornada(
    mundo, monkeypatch
):
    """Partido el sábado a las 14:00: prejornada 05:15, informe 08:00, repaso 12:00."""
    con_jornada(monkeypatch, AHORA + timedelta(hours=3))
    assert ejecutar(pre("prejornada"), mundo.e) == "enviado"
    mundo.e.bd.marcar_tarea("prejornada:4059", "prejornada", AHORA, AHORA, "enviado")
    mundo.once = SimpleNamespace(titulares=(1, 2, 4), capitan_id=2)
    assert ejecutar(INFORME, mundo.e) == "enviado"  # ya dice el cambio
    repaso = Tarea(
        "prejornada_cambios:4059", "prejornada_cambios",
        AHORA, AHORA + timedelta(hours=3), 4059,
    )  # fmt: skip
    assert ejecutar(repaso, mundo.e) == "sin_cambios"
    assert mundo.titulos() == ["⏱️ PREJORNADA", "⚽ MISTER"]


def test_un_reintento_no_espera_otra_vuelta_por_unos_segundos(mundo):
    clave = INFORME.clave
    no_antes = {clave: AHORA + timedelta(seconds=40)}
    assert INFORME.tipo in [t.tipo for t, _ in hacer_pendientes(mundo.e, no_antes)]


def test_si_falla_telegram_no_se_recoge_otra_vez(mundo, monkeypatch):
    def sin_red(*_, **__):
        raise ErrorTelegram("Sin conexión con Telegram")

    with monkeypatch.context() as m:
        m.setattr(mundo.notifier, "enviar", sin_red)
        with pytest.raises(Reintentar):
            ejecutar(INFORME, mundo.e)
    mundo.reloj += timedelta(minutes=15)
    assert ejecutar(INFORME, mundo.e) == "enviado"
    assert mundo.recogidas == [False]
    mundo.reloj += timedelta(hours=2)  # la de otro rato ya no vale
    ejecutar(INFORME, mundo.e)
    assert len(mundo.recogidas) == 2


@pytest.mark.parametrize(
    ("horas", "estado", "veces"), [(2, "enviado", 2), (5, "caducada", 1)]
)
def test_una_recogida_cortada_por_una_suspension(
    mundo, monkeypatch, horas, estado, veces
):
    recogidas = []

    def recoger(*_, ligero):
        if not recogidas:
            mundo.reloj += timedelta(hours=horas)
        recogidas.append(ligero)
        return SimpleNamespace(completo=True, rivales_ilegibles=0)

    monkeypatch.setattr(tareas, "recoger", recoger)
    assert ejecutar(pre("prejornada"), mundo.e) == estado
    assert len(recogidas) == veces
    assert len(mundo.titulos()) == (estado == "enviado")


def test_una_recogida_cortada_no_vale_para_el_reintento(mundo, monkeypatch):
    veces = []

    def recoger(*_, ligero):
        veces.append(ligero)
        if len(veces) == 1:
            mundo.reloj += timedelta(hours=1)
        if len(veces) == 2:
            raise MisterNoDisponible("aún sin wifi")
        return SimpleNamespace(completo=True, rivales_ilegibles=0)

    monkeypatch.setattr(tareas, "recoger", recoger)
    with pytest.raises(Reintentar):
        ejecutar(INFORME, mundo.e)
    mundo.reloj += timedelta(minutes=15)
    assert ejecutar(INFORME, mundo.e) == "enviado"
    assert len(veces) == 3


def test_a_mano_siempre_se_lee_mister(mundo):
    ejecutar(INFORME, mundo.e)
    ayer = AHORA - timedelta(days=1)
    manual = Tarea("manual:informe", "informe", ayer, AHORA + timedelta(days=1))
    ejecutar(manual, mundo.e)
    assert len(mundo.recogidas) == 2


def test_con_el_partido_encima_la_prejornada_va_antes_que_el_informe(
    mundo, monkeypatch
):
    con_jornada(monkeypatch, AHORA + timedelta(minutes=5))
    hechas = [t.tipo for t, _ in hacer_pendientes(mundo.e)]
    assert hechas[0].startswith("prejornada")
    assert mundo.recogidas[0] is True  # la recogida corta


def test_el_informe_cubre_una_prejornada_que_esperaba_su_reintento(mundo, monkeypatch):
    con_jornada(monkeypatch, AHORA + timedelta(hours=1.9))
    no_antes = {"prejornada:4059": AHORA + timedelta(minutes=10)}
    hechas = {t.tipo: estado for t, estado in hacer_pendientes(mundo.e, no_antes)}
    assert hechas["prejornada"] == "cubierta" and no_antes == {}
    mundo.reloj += timedelta(minutes=15)
    assert hacer_pendientes(mundo.e, no_antes) == []
    assert mundo.titulos() == ["⏱️ PREJORNADA"]


def test_las_plantillas_de_rivales_ilegibles_se_avisan_una_vez(mundo):
    mundo.ilegibles = 6
    ejecutar(vigilar(), mundo.e)
    mundo.reloj += timedelta(hours=5)
    mundo.ilegibles = 5
    ejecutar(vigilar(), mundo.e)
    (aviso,) = mundo.titulos()
    assert "plantilla de 6 rivales" in aviso


def test_dos_tareas_ligeras_seguidas_comparten_recogida(mundo):
    ejecutar(pre("prejornada"), mundo.e)
    ejecutar(vigilar(), mundo.e)
    assert mundo.recogidas == [True]
    ejecutar(INFORME, mundo.e)  # esta lee más: necesita la suya
    assert mundo.recogidas == [True, False]
