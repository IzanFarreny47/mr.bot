"""Las tareas programadas (Fase 6) y quien las lanza: `python main.py pendientes` (lo
que toque ahora, para el planificador del sistema) y `python main.py servicio` (se
queda corriendo). Qué toca y cuándo lo decide `core.scheduler`; aquí se recoge, se
analiza y se avisa por Telegram.

- `informe`: comprueba con una sola petición si Mister ya ha actualizado los valores
  de hoy; si no, lo reintenta cada `horarios.informe_reintento_min` minutos hasta
  `horarios.informe_reintentos` veces y después lo manda igual. Recogida completa e
  informe del día.
- `vigilar`: recogida ligera; manda el informe (🔔 AVISO) solo si hay un aviso urgente
  nuevo.
- `prejornada`: recogida ligera e informe ⏱️ PREJORNADA (siempre); guarda su firma
  (once, capitán y avisos urgentes).
- `semanal`: 📈 cómo voy en la liga y cómo les ha ido a las recomendaciones de las
  últimas semanas (sin pedir nada a Mister: los datos son los del informe diario).
- `copia`: copia de seguridad de la BD (`core/copias.py`); si sale defectuosa es un
  error del bot y se avisa.
- `prejornada_cambios`: lo mismo, pero solo se manda (🔄 CAMBIOS, con sonido) si la
  firma ha cambiado desde la prejornada. Espera a que la prejornada esté hecha: sin
  ella no hay con qué comparar y se mandaría dos veces lo mismo.

Un fallo de red o de Telegram se reintenta (`horarios.reintento_error_min`) mientras
la tarea no caduque. Si Mister responde algo inesperado (`ContratoRoto`), se avisa una
vez y se reintenta más despacio (`horarios.reintento_contrato_min`): puede ser algo
pasajero, pero no hay que pedirle a Mister lo mismo cada pocos minutos. Un error del
bot se avisa y la tarea se da por hecha.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core import copias, epocas, scheduler
from core.api_client import ContratoRoto, MisterError, TokenCaducado
from core.candado import candado
from core.database import BaseDatos
from core.evaluacion import evaluar_onces, evaluar_recomendaciones
from core.latido import latir
from core.liga import LigaDistinta
from core.notifier import Aviso, ErrorTelegram, Notifier, anterior, elementos_nuevos
from core.recogida import ResumenRecogida, recoger, recoger_valores
from core.scheduler import Tarea
from core.tiempo import dia_madrid
from logic import mensajes
from logic.evaluacion import resumen as resumen_evaluacion
from logic.evaluacion_once import resumen_onces
from logic.features import cargar_datos, cargar_situacion, fechas_efectivas
from logic.recommender import ResultadoMotor, ejecutar_motor
from logic.simulacion import ResumenSimulacion, resumir

log = logging.getLogger(__name__)

MENSAJE_TOKEN_CADUCADO = (
    "La sesión de Mister ha caducado: copia otra vez la cookie refresh-token "
    "en MISTER_REFRESH_TOKEN (.env)"
)
# Clave de los avisos de error de Mister (token caducado, API cambiada): uno para
# todas las tareas, no uno por tipo.
ORDEN_MISTER = "mister"
ORDEN_CAIDO = "mister sin contestar"  # horas sin poder leer nada
_FALLO_DESDE = "fallo:mister"  # desde cuándo falla (en `avisos_enviados`)
_FALLOS_SEGUIDOS = timedelta(hours=1)  # más separados, no es la misma caída
ORDEN_LIGA = "liga"  # la sesión está en otra liga (`core.liga`)
ORDEN_SUBIDA = "copia fuera del equipo"
ORDEN_RIVALES = "plantillas de rivales"
SIN_MISTER = {"semanal", "copia", "recordatorio"}  # tareas que no piden nada a Mister
_CON_INFORME = {"informe", "prejornada", "prejornada_cambios"}  # mandan el informe
_CUBRE_UN_INFORME = {"vigilar", "prejornada", "prejornada_cambios"}
# El planificador del sistema pasa cada 15 min, unos segundos antes o después: sin
# margen, un reintento a los 15 se hacía a los 30.
_MARGEN_REINTENTO = timedelta(minutes=2)
_MARGEN_PARTIDO = timedelta(minutes=30)
# Si una vuelta del servicio falla fuera de las tareas (config, BD), se espera esto.
_ESPERA_TRAS_FALLO_S = 15 * 60


def _ahora() -> datetime:
    return datetime.now(UTC)


# --- Piezas compartidas con `main.py` -----------------------------------------------


def recomendar(
    config: dict,
    bd: BaseDatos,
    ahora: datetime,
    objetivo_venta: int | None = None,
    guardar: bool = True,
) -> ResultadoMotor:
    """Calcula las recomendaciones con lo que hay en la BD y las guarda. Con
    `objetivo_venta` calcula también el plan de venta para llegar a ese saldo."""
    datos = cargar_datos(bd, ahora)
    # Los valores de hoy sirven para ayer (leerlos es lo más caro). Sin ellos, M1 no
    # corregiría la titularidad de ayer y M3 vería un cambio que no hay.
    datos_ayer = cargar_datos(bd, ahora - timedelta(days=1), datos.valores)
    situacion = cargar_situacion(bd, ahora)
    resultado = ejecutar_motor(
        datos, datos_ayer, situacion, config, ahora, objetivo_venta
    )
    if guardar:
        guardar_recomendaciones(bd, resultado)
    return resultado


def guardar_recomendaciones(bd: BaseDatos, resultado: ResultadoMotor) -> None:
    if resultado.recomendaciones:
        bd.guardar_recomendaciones(
            resultado.recomendaciones, resultado.fecha_corte, resultado.inputs
        )


def ventas_dichas(
    bd: BaseDatos, resultado: ResultadoMotor, config: dict
) -> dict[str, set[tuple[int, str]]]:
    """Las ventas que el informe no repite: las ya dichas varios días y las calladas."""
    dias = config["notificaciones"]["repetida_tras_dias"]
    return {
        "repetidas": bd.ventas_repetidas(resultado.fecha_corte, dias),
        "calladas": bd.ventas_calladas(resultado.fecha_corte),
    }


def enviar_telegram(
    resultado: ResultadoMotor,
    config: dict,
    bd: BaseDatos,
    notifier: Notifier,
    *,
    titulo: str = "⚽ MISTER",
    urgente: bool = False,
    nuevo: list[str] | None = None,
) -> None:
    """El informe en un solo mensaje, que ya incluye los avisos: suena (aunque sea de
    noche) si trae alguno urgente nuevo (o si `urgente`), y los deja anotados para no
    repetirlos. `nuevo`: lo que ha cambiado, en la primera línea."""
    avisos = mensajes.avisos(resultado)
    urgente = urgente or any(a.urgente and notifier.es_nuevo(bd, a) for a in avisos)
    try:
        texto = mensajes.informe(
            resultado,
            config,
            titulo,
            nuevo,
            **ventas_dichas(bd, resultado, config),
        )
        notifier.enviar(texto, urgente=urgente)
    except ErrorTelegram as e:
        if not e.enviados:
            raise
        # El principio del informe (lo urgente va arriba) ya ha llegado.
        anotar(notifier, bd, avisos)
        raise
    anotar(notifier, bd, avisos)


def anotar(notifier: Notifier, bd: BaseDatos, avisos: list[Aviso]) -> None:
    for aviso in avisos:
        notifier.anotar(bd, aviso)


def avisar_error(
    notifier: Notifier | None,
    bd: BaseDatos,
    orden: str,
    error: str | None,
    firma: Any = None,
) -> None:
    """Avisa por Telegram si la orden ha fallado y olvida el aviso si ha ido bien.
    Un fallo al avisar (Telegram, la BD) no tapa el de la orden: solo se anota.
    `firma`: lo que hace que el aviso se repita (por defecto, el texto del error)."""
    if notifier is None:
        return
    aviso = (
        mensajes.error_bot(orden, error, firma) if error else Aviso(f"error:{orden}")
    )
    try:
        notifier.avisar(bd, aviso)
    except Exception as e:
        log.warning("No se pudo avisar del error: %s", e)


# --- Las tareas ---------------------------------------------------------------------


class Caducada(Exception):
    """La recogida ha acabado cuando la tarea ya no sirve (la jornada ha empezado)."""


class Reintentar(Exception):
    """La tarea no se ha podido hacer ahora: se intenta otra vez dentro de `en`."""

    def __init__(self, motivo: str, en: timedelta) -> None:
        super().__init__(motivo)
        self.en = en


@dataclass
class Entorno:
    config: dict
    bd: BaseDatos
    notifier: Notifier
    crear_cliente: Callable[[], Any]  # el de Mister, solo si una tarea lo necesita
    ahora: Callable[[], datetime] = _ahora
    _cliente: Any = field(default=None, init=False, repr=False)

    def cliente(self) -> Any:
        if self._cliente is None:
            self._cliente = self.crear_cliente()
        return self._cliente


def estado_recogida(resumen: ResumenRecogida, tardo: timedelta) -> str:
    """El de su fila en `ejecuciones`. Una cortada no vale como buena: mezcla datos de
    dos ratos."""
    if tardo > _RECOGIDA_CORTADA:
        return "cortada"
    return "ok" if resumen.completo else "incompleta"


def recoger_registrado(e: Entorno, tipo: str, *, ligero: bool) -> ResumenRecogida:
    """`recoger` con su fila en `ejecuciones` (ok, incompleta, cortada o error)."""
    cliente = e.cliente()
    empezo = e.ahora()
    inicio = e.bd.iniciar_ejecucion(tipo, empezo)
    estado, error = "error", None
    try:
        resumen = recoger(cliente, e.bd, e.config, ligero=ligero)
        estado = estado_recogida(resumen, e.ahora() - empezo)
        ilegibles = resumen.rivales_ilegibles
        texto = (
            f"No se puede leer la plantilla de {ilegibles} rivales: se usa la última "
            "que se leyó, así que sus cláusulas pueden no ser las de hoy"
        )
        # Un aviso mientras dure, aunque cambie cuántos son.
        avisar_error(
            e.notifier, e.bd, ORDEN_RIVALES, texto if ilegibles else None, "ilegibles"
        )
        return resumen
    except BaseException as ex:
        error = f"{type(ex).__name__}: {ex}"
        raise
    finally:
        e.bd.terminar_ejecucion(inicio, e.ahora(), estado, cliente.peticiones, error)
        # Aunque la recogida falle después de verlo: el reinicio ya está anotado.
        epocas.avisar_epoca(e.notifier, e.bd, e.ahora(), e.config)


# Si ya hay una recogida buena de después de la hora de la tarea y de hace menos de
# esto, no se repite: era para otra o lo que falló fue lo de después (Telegram).
_RECOGIDA_VALE = timedelta(hours=1)
# Una recogida son unos 5 minutos: si tarda esto, el equipo se ha dormido a medias (pasó
# el 28-nov, dos días) y mezcla datos de antes y de después.
_RECOGIDA_CORTADA = timedelta(minutes=30)


_COMPLETAS = ("informe", "manual", "recoger")
_LIGERAS = ("vigilar", "prejornada", "prejornada_cambios")


def _ya_recogido(tarea: Tarea, e: Entorno) -> bool:
    if tarea.clave.startswith("manual:"):
        return False  # quien la pide quiere los datos de ahora
    # Una ligera leería lo mismo que otra, y menos que una completa.
    sirven = _COMPLETAS + (_LIGERAS if tarea.tipo in _LIGERAS else ())
    fin = e.bd.ultima_recogida_buena(sirven)
    return fin is not None and fin >= max(tarea.momento, e.ahora() - _RECOGIDA_VALE)


def _cortada(e: Entorno) -> bool:
    ultima = e.bd.ultima_ejecucion()
    return ultima is not None and ultima["estado"] == "cortada"


def _recoger_para(tarea: Tarea, e: Entorno, *, ligero: bool) -> None:
    if _ya_recogido(tarea, e):
        log.info("%s: ya recogido hace un rato", tarea.clave)
        return
    recoger_registrado(e, tarea.tipo, ligero=ligero)
    if _cortada(e):
        log.warning("%s: la recogida se cortó a medias, se repite", tarea.clave)
        if e.ahora() < tarea.caduca:
            recoger_registrado(e, tarea.tipo, ligero=ligero)
    if e.ahora() >= tarea.caduca:
        raise Caducada


ENTRE_RECOGIDAS_A_MANO = timedelta(minutes=15)
# Tras una que ha fallado se puede repetir antes: suele pedirse justo después de
# arreglarlo (la cookie, volver a la liga).
TRAS_RECOGIDA_FALLIDA = timedelta(minutes=2)


def recoger_a_mano(e: Entorno, ruta_candado: Path) -> str:
    """🔄 Recoger ahora (el menú): una recogida completa, como la del informe. Como
    mucho una cada 15 minutos, contando las programadas: Mister, a ritmo bajo. Devuelve
    lo que hay que contestar."""
    ultima = e.bd.ultima_ejecucion()
    if ultima is not None and ultima["fin"] is not None:
        fallida = ultima["estado"] == "error"
        espera = TRAS_RECOGIDA_FALLIDA if fallida else ENTRE_RECOGIDAS_A_MANO
        falta = espera - (e.ahora() - ultima["fin"])
        if falta > timedelta():
            minutos = -(-falta.total_seconds() // 60)
            que = "La última recogida ha fallado" if fallida else "Acabo de recoger"
            return f"⏳ {que}: vuelve a pedirlo en {minutos:.0f} min"
    with candado(ruta_candado) as mio:
        if not mio:
            return "⏳ El bot está haciendo sus tareas: prueba en unos minutos"
        try:
            resumen = recoger_registrado(e, "manual", ligero=False)
        except TokenCaducado:
            return f"🚨 {MENSAJE_TOKEN_CADUCADO}"
        except LigaDistinta as ex:
            return f"🚨 {mensajes.e(str(ex))}"
        except MisterError as ex:
            log.warning("Recogida a mano: %s: %s", type(ex).__name__, ex)
            return f"⚠️ Mister no ha contestado bien ({type(ex).__name__}): prueba luego"
    if _cortada(e):
        return "⚠️ La recogida se ha cortado a medias: vuelve a pedirla en un rato"
    # Sin las estadísticas por partido: son opcionales (`backfill.estadisticas`).
    pendientes = resumen.fichas_pendientes
    texto = (
        f"✅ Datos al día: {resumen.mercado} ofertas en el mercado, "
        f"{resumen.plantillas} plantillas y {resumen.fichas} fichas"
    )
    if pendientes:
        texto += f"\n<i>Quedan {pendientes} fichas para las siguientes recogidas</i>"
    return texto


def firma_prejornada(resultado: ResultadoMotor) -> dict:
    """Lo que, si cambia antes del partido, merece otro mensaje: el once, el capitán
    y los avisos urgentes (saldo negativo, bajas, cláusulas en riesgo)."""
    once = resultado.once
    return {
        "once": sorted(once.titulares) if once else None,
        "capitan": once.capitan_id if once else None,
        "avisos": {
            a.clave: a.firma
            for a in mensajes.avisos(resultado)
            if a.urgente and a.firma is not None
        },
    }


def _aviso_prejornada(jornada_id: int, resultado: ResultadoMotor) -> Aviso:
    return Aviso(f"prejornada:{jornada_id}", firma=firma_prejornada(resultado))


def _informe(tarea: Tarea, e: Entorno) -> str:
    horarios = e.config["horarios"]
    espera = timedelta(minutes=horarios["informe_reintento_min"])
    if not _ya_recogido(tarea, e) and not recoger_valores(
        e.cliente(), e.bd, ahora=e.ahora
    ):
        if e.ahora() < tarea.momento + espera * horarios["informe_reintentos"]:
            raise Reintentar("Mister aún no ha actualizado los valores de hoy", espera)
        log.warning("Mister no ha actualizado los valores: informe con los de ayer")
    _recoger_para(tarea, e, ligero=False)
    _evaluar(e)
    resultado = recomendar(e.config, e.bd, e.ahora())
    titulo = "⚽ MISTER"
    # Entre la prejornada y el primer partido, el repaso compara con este informe, que
    # es lo último que se ha dicho.
    jornada = scheduler.en_prejornada(e.ahora(), jornadas_conocidas(e.bd), e.config)
    if jornada is not None:
        aviso = _aviso_prejornada(jornada, resultado)
        if aviso.clave not in e.bd.tareas_hechas(
            e.ahora() - scheduler.VENTANA_PENDIENTES
        ):
            titulo = "⏱️ PREJORNADA"
        e.notifier.anotar(e.bd, aviso)
    enviar_telegram(resultado, e.config, e.bd, e.notifier, titulo=titulo)
    return "enviado"


def _evaluar(e: Entorno) -> None:
    """El resultado de las recomendaciones de los últimos días, con los datos que
    acaba de traer el informe. Un fallo aquí no puede dejar sin informe."""
    try:
        evaluar_recomendaciones(e.bd, e.ahora())
    except Exception:
        log.exception("No se han podido evaluar las recomendaciones")


def _vigilar(tarea: Tarea, e: Entorno) -> str:
    _recoger_para(tarea, e, ligero=True)
    resultado = recomendar(e.config, e.bd, e.ahora(), guardar=False)
    avisos = mensajes.avisos(resultado)
    nuevos = {
        a.clave: elementos_nuevos(e.bd, a) if a.por_elementos else a.firma
        for a in avisos
        if a.urgente and e.notifier.es_nuevo(e.bd, a)
    }
    if not nuevos:
        # Lo resuelto se olvida (si vuelve, es nuevo); lo nuevo no urgente, al informe.
        # De una lista que solo ha menguado se guarda la de ahora, sin decir nada.
        anotar(
            e.notifier,
            e.bd,
            [
                a
                for a in avisos
                if a.firma is None
                or (a.por_elementos and not e.notifier.es_nuevo(e.bd, a))
            ],
        )
        return "sin_novedad"
    guardar_recomendaciones(e.bd, resultado)
    enviar_telegram(
        resultado,
        e.config,
        e.bd,
        e.notifier,
        titulo="🔔 AVISO",
        nuevo=mensajes.novedades(resultado, nuevos),
    )
    return "enviado"


def _prejornada(tarea: Tarea, e: Entorno) -> str:
    _recoger_para(tarea, e, ligero=True)
    resultado = recomendar(e.config, e.bd, e.ahora())
    # La firma antes de mandar: si Telegram la corta a medias, el repaso ya compara
    # con esta (si falla entera, la prejornada se reintenta y la vuelve a anotar).
    aviso = _aviso_prejornada(tarea.jornada_id, resultado)
    e.notifier.anotar(e.bd, aviso)
    enviar_telegram(resultado, e.config, e.bd, e.notifier, titulo="⏱️ PREJORNADA")
    return "enviado"


def _prejornada_cambios(tarea: Tarea, e: Entorno) -> str:
    _recoger_para(tarea, e, ligero=True)
    resultado = recomendar(e.config, e.bd, e.ahora(), guardar=False)
    aviso = _aviso_prejornada(tarea.jornada_id, resultado)
    if not e.notifier.es_nuevo(e.bd, aviso):
        return "sin_cambios"
    antes = anterior(e.bd, aviso.clave)
    nuevo = None
    if antes is not None:
        nuevo = mensajes.cambios_prejornada(resultado, antes, aviso.firma)
        if not nuevo:  # solo se ha resuelto algo: no merece otro mensaje
            return "sin_cambios"
    guardar_recomendaciones(e.bd, resultado)
    enviar_telegram(
        resultado,
        e.config,
        e.bd,
        e.notifier,
        titulo="🔄 CAMBIOS ANTES DE LA JORNADA",
        urgente=True,
        nuevo=nuevo,
    )
    e.notifier.anotar(e.bd, aviso)
    return "enviado"


def _semanal(tarea: Tarea, e: Entorno) -> str:
    # Aquí y no arriba: traen pandas y numpy (50 MB y un segundo), y las demás tareas y
    # el menú no los usan. En una Raspberry Pi o un móvil se nota.
    from core import recalibracion
    from core.simulacion import simular

    _evaluar(e)
    try:
        revisiones = recalibracion.revisar(e.bd, e.config, e.ahora())
    except Exception:
        log.exception("No se ha podido revisar la calibración de los modelos")
        revisiones = None
    try:
        dias = e.config["recalibracion"]["dias_simulacion"]
        simulacion = resumir(simular(e.bd, e.config, e.ahora(), dias))
        if revisiones is not None:
            revisiones.append(recalibracion.revisar_compras(simulacion))
    except Exception:
        log.exception("No se han podido simular las compras")
        simulacion = None
    texto = texto_semanal(e.bd, e.config, e.ahora(), revisiones, simulacion)
    e.notifier.enviar(texto, urgente=False)
    return "enviado"


def _recordatorio(tarea: Tarea, e: Entorno) -> str:
    """Las pujas que cierran en el próximo mercado, sin sonido. Con los datos que haya:
    no pide nada a Mister."""
    resultado = recomendar(e.config, e.bd, e.ahora(), guardar=False)
    texto = mensajes.recordatorio(resultado, tarea.caduca, e.config)
    if texto is None:
        return "sin_novedad"
    e.notifier.enviar(texto, sin_sonido=True)
    return "enviado"


def texto_semanal(
    bd: BaseDatos,
    config: dict,
    ahora: datetime,
    revisiones: list | None = None,
    simulacion: ResumenSimulacion | None = None,
) -> str:
    """📈 Cómo voy: lo usan el informe semanal y el botón del menú (sin la simulación,
    que tarda)."""
    dias = config["horarios"]["informe_semanal_dias_evaluacion"]
    evaluacion = resumen_evaluacion(
        bd.resultados_desde(dia_madrid(ahora) - timedelta(days=dias))
    )
    hace_una_semana = ahora - timedelta(days=7)
    inicio = bd.inicio_epoca(ahora)
    # Con un reinicio en medio, comparar con la semana pasada no tiene sentido.
    reiniciada = inicio is not None and inicio > hace_una_semana
    try:
        onces = resumen_onces(evaluar_onces(bd, config, ahora))
    except Exception:
        log.exception("No se ha podido evaluar la alineación")
        onces = None
    return mensajes.semanal(
        bd.foto_liga(ahora),
        None if reiniciada else bd.foto_liga(hace_una_semana),
        evaluacion,
        ahora,
        dias,
        revisiones,
        onces,
        simulacion,
    )


def _copia(tarea: Tarea, e: Entorno) -> str:
    ruta = copias.copia_ahora(e.bd, e.config, e.ahora())
    log.info("Copia de seguridad: %s", ruta.name)
    try:
        subida = copias.subir(ruta, e.config)
    except copias.SubidaFallida as ex:
        # La de aquí está bien: se avisa (una vez) y mañana se vuelve a intentar.
        log.warning("Copia fuera del equipo: %s", ex)
        avisar_error(e.notifier, e.bd, ORDEN_SUBIDA, str(ex), firma=ex.clase)
        return "hecha_sin_subir"
    avisar_error(e.notifier, e.bd, ORDEN_SUBIDA, None)
    if subida:
        log.info("Copia subida: %s", subida)
    return "hecha"


_TAREAS: dict[str, Callable[[Tarea, Entorno], str]] = {
    "informe": _informe,
    "vigilar": _vigilar,
    "prejornada": _prejornada,
    "prejornada_cambios": _prejornada_cambios,
    "semanal": _semanal,
    "recordatorio": _recordatorio,
    "copia": _copia,
}


def ejecutar(tarea: Tarea, e: Entorno) -> str:
    """Hace la tarea y devuelve su estado; `Reintentar` si hay que volver a probar."""
    horarios = e.config["horarios"]
    reintento = timedelta(minutes=horarios["reintento_error_min"])
    try:
        estado = _TAREAS[tarea.tipo](tarea, e)
    except Caducada:
        estado = "caducada"
    except TokenCaducado:
        # Hasta que el usuario copie otro token no hay nada que hacer: se avisa una
        # vez al día y se sigue intentando por si ya lo ha cambiado.
        # Un solo aviso para todas las tareas: es Mister, no la tarea.
        firma = [MENSAJE_TOKEN_CADUCADO, _dia_de_aviso(e.ahora())]
        avisar_error(e.notifier, e.bd, ORDEN_MISTER, MENSAJE_TOKEN_CADUCADO, firma)
        raise Reintentar(MENSAJE_TOKEN_CADUCADO, reintento) from None
    except LigaDistinta as ex:
        # Hasta que el usuario vuelva a su liga en la web: un aviso (no se repite
        # mientras siga en la misma liga equivocada) y se mira cada hora.
        avisar_error(e.notifier, e.bd, ORDEN_LIGA, str(ex), firma=ex.sesion)
        raise Reintentar(
            str(ex), timedelta(minutes=horarios["reintento_liga_min"])
        ) from None
    except ContratoRoto as ex:
        texto = f"{type(ex).__name__}: {ex}"
        # La firma es el endpoint: el detalle puede cambiar entre reintentos.
        avisar_error(e.notifier, e.bd, ORDEN_MISTER, texto, firma=ex.endpoint)
        raise Reintentar(
            texto, timedelta(minutes=horarios["reintento_contrato_min"])
        ) from None
    except ErrorTelegram as ex:
        if ex.enviados:
            # El principio ya ha llegado: repetirlo entero sería mandarlo dos veces.
            log.warning("%s: Telegram cortó el mensaje a medias (%s)", tarea.clave, ex)
            return "parcial"
        raise Reintentar(f"{type(ex).__name__}: {ex}", reintento) from None
    except MisterError as ex:
        _avisar_si_sigue_caido(e, type(ex).__name__)
        raise Reintentar(f"{type(ex).__name__}: {ex}", reintento) from None
    avisar_error(e.notifier, e.bd, tarea.tipo, None)
    if tarea.tipo not in SIN_MISTER:
        # Solo una tarea que ha hablado con Mister sabe que ya va bien: si no, el
        # aviso se olvidaría y se mandaría otra vez en el siguiente intento.
        avisar_error(e.notifier, e.bd, ORDEN_MISTER, None)
        avisar_error(e.notifier, e.bd, ORDEN_LIGA, None)
        avisar_error(e.notifier, e.bd, ORDEN_CAIDO, None)
        e.bd.borrar_aviso(_FALLO_DESDE)
    return estado


def _dia_de_aviso(ahora: datetime) -> str:
    """El día con el que se repite un aviso diario: cambia a las 8:00, no a las 0:00."""
    return dia_madrid(ahora - timedelta(hours=8)).isoformat()


def _avisar_si_sigue_caido(e: Entorno, error: str) -> None:
    """Un fallo suelto de Mister se reintenta sin decir nada, pero horas seguidas dejan
    al usuario decidiendo con datos viejos sin saberlo: se avisa pasadas
    `horarios.aviso_sin_datos_h` (o `_cerca_h`, con la jornada a menos de un día) y una
    vez al día mientras siga."""
    ahora, horarios = e.ahora(), e.config["horarios"]
    # Se guarda el primer fallo (en la firma) y el último: con el equipo apagado un rato
    # o una recogida buena entre medias (también a mano), se empieza a contar otra vez.
    primero, ultimo = e.bd.firma_aviso(_FALLO_DESDE), e.bd.aviso_desde(_FALLO_DESDE)
    buena = e.bd.ultima_recogida_buena()
    seguido = ultimo is not None and ahora - ultimo <= _FALLOS_SEGUIDOS
    if not seguido or (buena is not None and buena > ultimo):
        primero = ahora.isoformat()
    e.bd.guardar_aviso(_FALLO_DESDE, primero, ahora)
    desde = datetime.fromisoformat(primero)
    un_dia = timedelta(days=1)
    cerca = any(ahora <= i <= ahora + un_dia for _, i in jornadas_conocidas(e.bd))
    horas = horarios["aviso_sin_datos_cerca_h" if cerca else "aviso_sin_datos_h"]
    if ahora - desde < timedelta(hours=horas):
        return
    texto = mensajes.sin_datos(desde, e.bd.ultima_recogida_buena(), error)
    avisar_error(e.notifier, e.bd, ORDEN_CAIDO, texto, firma=_dia_de_aviso(ahora))


# --- Quién las lanza ----------------------------------------------------------------


def jornadas_conocidas(bd: BaseDatos) -> list[tuple[int, datetime]]:
    """(id, inicio) con el inicio en que se juega la mayoría de los partidos: con el de
    Mister, la 23 (cuatro equipos la jugaron en diciembre) tenía la prejornada el 2 de
    diciembre y ninguna en febrero."""
    efectivas = fechas_efectivas(bd.jornadas_todas())
    return [
        (jornada_id, inicio)
        for jornada_id, (inicio, _) in efectivas.items()
        if inicio is not None
    ]


def hacer_pendientes(
    e: Entorno, no_antes: dict[str, datetime] | None = None
) -> list[tuple[Tarea, str]]:
    """Hace lo que toca ahora y lo marca hecho. `no_antes`: claves que no se
    reintentan hasta esa hora (las rellena con las que hay que reintentar)."""
    no_antes = {} if no_antes is None else no_antes
    ahora = e.ahora()
    hechas = e.bd.tareas_hechas(ahora - scheduler.VENTANA_PENDIENTES)
    tareas = scheduler.pendientes(ahora, jornadas_conocidas(e.bd), hechas, e.config)
    claves = {t.clave for t in tareas}
    resultado: list[tuple[Tarea, str]] = []
    informe_hecho = False
    # El informe, el primero y vigilar, la última: si en esta vuelta sale un informe, ya
    # lo dice todo (al encender por la mañana salían dos mensajes seguidos).
    # Con el partido encima no hay tiempo para la recogida larga del informe: antes, lo
    # que tiene que llegar antes de que empiece.
    for tarea in sorted(
        tareas,
        key=lambda t: (
            not (t.jornada_id and t.caduca - ahora < _MARGEN_PARTIDO),
            t.tipo != "informe",
            t.tipo == "vigilar",
        ),
    ):
        cubierta = tarea.tipo in _CUBRE_UN_INFORME and informe_hecho
        if (
            not cubierta
            and no_antes.get(tarea.clave, ahora) > ahora + _MARGEN_REINTENTO
        ):
            continue
        if tarea.caduca <= e.ahora():
            continue  # las anteriores han tardado y ya no sirve
        previa = f"prejornada:{tarea.jornada_id}"
        if (
            tarea.tipo == "prejornada_cambios"
            and previa in claves
            and previa not in hechas
        ):
            continue  # la prejornada aún no ha salido: el repaso, a la próxima vuelta
        if cubierta:
            estado = "cubierta"  # el informe recién mandado ya lo dice todo
        else:
            try:
                estado = ejecutar(tarea, e)
            except Reintentar as r:
                log.info("%s: se reintentará (%s)", tarea.clave, r)
                no_antes[tarea.clave] = e.ahora() + r.en
                resultado.append((tarea, "reintentar"))
                continue
            except Exception as ex:
                # Un fallo del bot no se arregla reintentando: se avisa y se da por
                # hecha para no repetir el aviso cada pocos minutos.
                log.exception("%s ha fallado", tarea.clave)
                avisar_error(e.notifier, e.bd, tarea.tipo, f"{type(ex).__name__}: {ex}")
                estado = "error"
        informe_hecho = informe_hecho or (
            tarea.tipo in _CON_INFORME and estado == "enviado"
        )
        no_antes.pop(tarea.clave, None)
        e.bd.marcar_tarea(tarea.clave, tarea.tipo, tarea.momento, e.ahora(), estado)
        hechas.add(tarea.clave)
        log.info("%s: %s", tarea.clave, estado)
        resultado.append((tarea, estado))
    return resultado


def espera_hasta_siguiente(
    ahora: datetime,
    jornadas: list[tuple[int, datetime]],
    no_antes: dict[str, datetime],
    config: dict,
) -> float:
    """Segundos hasta la siguiente tarea o reintento, como mucho
    `horarios.despertar_max_min`: así el servicio nota un cambio de hora del sistema,
    una suspensión o una jornada nueva en la BD."""
    tope = ahora + timedelta(minutes=config["horarios"]["despertar_max_min"])
    momentos = [m for m in no_antes.values() if m > ahora]
    proxima = scheduler.siguiente(ahora, jornadas, config)
    if proxima is not None:
        momentos.append(proxima)
    cuando = min([tope, *momentos])
    return max(1.0, (cuando - ahora).total_seconds())


def servicio(
    crear_entorno: Callable[[], Any],
    ruta_candado: Path,
    *,
    dormir: Callable[[float], None] = time.sleep,
    seguir: Callable[[], bool] = lambda: True,
) -> None:
    """Se queda corriendo: hace lo pendiente (también lo que se perdió con el equipo
    apagado) y duerme hasta la siguiente tarea. `crear_entorno` es un gestor de
    contexto que da un `Entorno` nuevo en cada vuelta (config y BD frescas)."""
    no_antes: dict[str, datetime] = {}
    while seguir():
        try:
            with crear_entorno() as e:
                with candado(ruta_candado) as mio:
                    if mio:
                        hacer_pendientes(e, no_antes)
                        latir(e.notifier)
                    else:
                        log.info("Otro proceso está haciendo las tareas; se espera")
                ahora = e.ahora()
                espera = espera_hasta_siguiente(
                    ahora, jornadas_conocidas(e.bd), no_antes, e.config
                )
        except Exception:
            # Un config.yaml mal escrito o la BD ocupada no pueden parar el servicio:
            # en Termux nadie lo volvería a arrancar.
            log.exception("La vuelta del servicio ha fallado; se reintentará")
            espera = _ESPERA_TRAS_FALLO_S
        log.info("Próxima comprobación en %.0f min", espera / 60)
        dormir(espera)


def cargar_reintentos(ruta: Path) -> dict[str, datetime]:
    """Los reintentos pendientes de `pendientes` (cada vuelta es un proceso nuevo):
    sin guardarlos, el planificador del sistema reintentaría cada 15 minutos aunque
    la tarea pida esperar más. Un archivo ilegible es como no tener ninguno."""
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        return {clave: datetime.fromisoformat(m) for clave, m in datos.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def guardar_reintentos(ruta: Path, no_antes: dict[str, datetime]) -> None:
    datos = {clave: m.isoformat() for clave, m in no_antes.items()}
    ruta.write_text(json.dumps(datos), encoding="utf-8")
