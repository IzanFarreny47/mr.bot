"""Plantillas de los mensajes de Telegram (HTML de Telegram: <b>, <i>, <code> y
<blockquote expandable>, que se muestra cerrado y se abre al tocarlo).

El informe es un solo mensaje: título, saldo, una sección por tipo de acción
(━━ 🚨 URGENTE ━━, 🛒 FICHAJES...) con una línea por acción y la cifra delante, el
capitán, y plegados el once completo, el porqué y los avisos. Cifras cortas (1,37M) y
nombres por el apellido. Cada etiqueta se cierra en la línea en que se abre, salvo los
plegables, que `trocear` nunca parte."""

from __future__ import annotations

import re
from datetime import datetime
from html import escape
from typing import Any

from core.notifier import Aviso
from core.tiempo import MADRID
from logic.evaluacion import NOMBRES
from logic.formato import coma, corto, mult, pct
from logic.recommender import ResultadoMotor
from logic.tipos import Recomendacion

_BAJAS = {"lesion": "lesionado", "sancion": "sancionado"}
_DIAS = ("LUN", "MAR", "MIÉ", "JUE", "VIE", "SÁB", "DOM")
_LINEAS_CAMPO = ("POR", "DEF", "MED", "DEL")
_EUROS = re.compile(r"-?\d{1,3}(?:\.\d{3})+ €")


def e(texto: object) -> str:
    """Escapa un texto para el HTML de Telegram (nombres con & o <)."""
    return escape(str(texto), quote=False)


def acortar(texto: str) -> str:
    """Los importes de un texto del motor ("1.370.000 €"), en corto ("1,37M")."""
    return _EUROS.sub(lambda m: corto(int(m.group()[:-2].replace(".", ""))), texto)


def _de_tipo(resultado: ResultadoMotor, *tipos: str) -> list[Recomendacion]:
    return [r for r in resultado.recomendaciones if r.tipo in tipos]


def _motivo(r: Recomendacion) -> str | None:
    return r.factores[0].descripcion if r.factores else None


def _nombre(nombre: str) -> str:
    """El apellido (la última palabra), para que cada acción quepa en una línea."""
    partes = nombre.split()
    return e(partes[-1] if partes else nombre)


# --- Informe diario ---------------------------------------------------------------


def informe(resultado: ResultadoMotor, config: dict, titulo: str = "⚽ MISTER") -> str:
    """⚽ El informe del día (HU-01, HU-04) en un solo mensaje. Los de las tareas
    programadas (Fase 6) cambian el `titulo`: 🔔 AVISO, ⏱️ PREJORNADA..."""
    ahora = resultado.fecha_corte.astimezone(MADRID)
    emoji, _, nombre = titulo.partition(" ")
    cabecera = f"{emoji} <b>{nombre} · {_DIAS[ahora.weekday()]} {ahora:%d/%m}"
    jornada = resultado.inputs.get("jornada")
    if jornada is not None:
        cabecera += f" · JORNADA {jornada}"
    lineas = [cabecera + "</b>"]
    if resultado.precio is None:  # el motor no ha podido recomendar: solo el motivo
        return "\n".join(lineas + [f"• {e(a)}" for a in resultado.alertas])
    lineas += _saldo(resultado)
    porques: list[str] = []
    secciones = [
        ("🚨", "URGENTE", _urgente(resultado, config, porques)),
        ("🛒", "FICHAJES", _fichajes(resultado, config, porques)),
        ("💰", "CLAUSULAZOS", _clausulazos(resultado, porques)),
        ("🏷️", "VENTAS", _ventas(resultado, porques)),
    ]
    con_filas = [(emoji, titulo, filas) for emoji, titulo, filas in secciones if filas]
    for emoji, titulo, filas in con_filas:
        lineas += ["", _titulo(emoji, titulo), *filas]
    if not con_filas:
        lineas += ["", "✅ Hoy no hace falta tocar nada"]
    lineas += _once(resultado)
    plegables = []
    if resultado.once is not None:
        plegables.append(_plegable("🧩 Once completo", _once_completo(resultado)))
    if porques:
        plegables.append(_plegable("🔎 Por qué", porques))
    avisos_informe = _avisos_informe(resultado)
    if avisos_informe:
        titulo = f"⚠️ Avisos ({len(avisos_informe)})"
        plegables.append(_plegable(titulo, avisos_informe))
    if plegables:
        lineas += ["", *plegables]
    return "\n".join(lineas)


def _titulo(emoji: str, texto: str) -> str:
    return f"━━━━━━ {emoji} <b>{texto}</b> ━━━━━━"


def _plegable(titulo: str, filas: list[str]) -> str:
    cuerpo = "\n".join([f"<b>{titulo}</b>", *filas])
    return f"<blockquote expandable>{cuerpo}</blockquote>"


def _porque(porques: list[str], nombre: str, texto: str | None) -> None:
    if texto:
        porques.append(f"<b>{_nombre(nombre)}</b>: {e(acortar(texto))}")


def _saldo(resultado: ResultadoMotor) -> list[str]:
    saldo = resultado.inputs.get("saldo")
    if saldo is None:
        return []
    actual = saldo["saldo_futuro"]
    if actual is None:
        actual = saldo["saldo"]
    if actual is None:
        return []
    return [f"💶 {corto(actual)} ➜ {corto(saldo['saldo_proyectado'])}"]


def _urgente(resultado: ResultadoMotor, config: dict, porques: list[str]) -> list[str]:
    """Saldo negativo al empezar la jornada y cláusulas en riesgo."""
    filas = []
    nombres = resultado.inputs.get("jugadores", {})
    for r in _de_tipo(resultado, "saldo"):
        if r.detalle.get("urgente"):
            quienes = [nombres[j]["nombre"] for j in r.detalle["plan"]["jugadores"]]
            if quienes:
                vende = ", ".join(f"<b>{_nombre(n)}</b>" for n in quienes)
                filas.append(f"Vende {vende} ➜ no empieces en negativo")
            else:
                filas.append("Saldo negativo ➜ <b>no hay ventas que lo cubran</b>")
            porques.append(
                f"<b>Saldo</b>: empezarías con {corto(r.detalle['saldo_proyectado'])} "
                "y con saldo negativo no puntúas"
            )
    dias = config["clausulas"]["dias_horizonte"]
    for r in _de_tipo(resultado, "clausula"):
        if r.accion == "blindar":
            d = r.detalle
            filas.append(
                f"Blinda a <b>{_nombre(d['nombre'])}</b> ➜ "
                f"{corto(d['clausula_despues'])} <i>({corto(r.importe)})</i>"
            )
            _porque(
                porques,
                d["nombre"],
                f"{pct(d['riesgo'])} de que te lo roben en {dias} días; "
                f"subiéndola, {pct(d['riesgo_despues'])}",
            )
    return filas


def _fichajes(resultado: ResultadoMotor, config: dict, porques: list[str]) -> list[str]:
    maximo = config["notificaciones"]["max_pujas"]
    pujas = _de_tipo(resultado, "puja")
    filas = []
    umbral = config["mercado"]["umbral_revalorizacion"]
    for r in pujas[:maximo]:
        d = r.detalle
        opcional = " · opcional" if d["clasificacion"] != "clara" else ""
        # Comprar a uno que va a la baja puede tener sentido (puntos, quitárselo a
        # un rival), pero tiene que verse.
        baja = d.get("cambio_7d", 0.0) <= -umbral
        filas.append(
            f"<b>{corto(r.importe, exacto=True)}</b> ➜ {_nombre(d['nombre'])} "
            f"<i>{d['posicion']}</i>{opcional}{' 🔻' if baja else ''}"
        )
        motivo = _motivo(r)
        aviso = f". Ojo: se espera que baje un {pct(-d['cambio_7d'])}" if baja else ""
        _porque(
            porques,
            d["nombre"],
            f"sale por {corto(d['precio_salida'])}, la ganas al {pct(d['p_ganar'])}"
            + (f". {motivo}" if motivo else "")
            + aviso,
        )
    if len(pujas) > maximo:
        filas.append(f"<i>… y {len(pujas) - maximo} más, menos claras</i>")
    for r in _de_tipo(resultado, "oferta_rival"):
        d = r.detalle
        filas.append(
            f"<b>{corto(r.importe, exacto=True)}</b> ➜ ofrece por "
            f"{_nombre(d['nombre'])} <i>{d['posicion']}</i>"
        )
        _porque(porques, d["nombre"], _motivo(r))
    for r in _de_tipo(resultado, "mercado"):
        filas.append(f"Hoy no pujes: <i>{e(acortar(r.detalle['motivo']))}</i>")
    return filas


def _clausulazos(resultado: ResultadoMotor, porques: list[str]) -> list[str]:
    filas = []
    for r in _de_tipo(resultado, "clausula"):
        if r.accion == "clausular":
            d = r.detalle
            filas.append(
                f"<b>{corto(r.importe)}</b> ➜ {_nombre(d['nombre'])} "
                f"<i>(de {e(d['rival'])})</i>"
            )
            _porque(porques, d["nombre"], _motivo(r))
    return filas


def _ventas(resultado: ResultadoMotor, porques: list[str]) -> list[str]:
    """Ventas y ofertas recibidas (lo que sale de mi plantilla) y el aviso de quedarse
    por debajo de la reserva."""
    filas = []
    nombres = resultado.inputs.get("jugadores", {})
    for r in _de_tipo(resultado, "saldo"):
        if r.accion == "vender_para_pujar":
            plan = r.detalle["plan"]
            quienes = [nombres[j]["nombre"] for j in plan["jugadores"]]
            if quienes:
                vende = ", ".join(f"<b>{_nombre(n)}</b>" for n in quienes)
                filas.append(
                    f"{vende} ➜ a la venta para pagar las pujas "
                    f"<i>(~{corto(plan['ingreso'])})</i>"
                )
            porques.append(f"<b>Pujas</b>: {e(acortar(_motivo(r) or ''))}")
        if r.accion == "reponer_reserva":
            filas.append(
                f"Reserva ➜ quedarías en {corto(r.detalle['saldo_proyectado'])}"
            )
            porques.append(f"<b>Reserva</b>: {e(acortar(_motivo(r) or ''))}")
    for r in _de_tipo(resultado, "venta"):
        d = r.detalle
        if d["ya_en_mercado"]:
            continue  # ya está hecho
        que = "véndelo ya" if r.accion == "vender" else "a la venta"
        filas.append(f"{_nombre(d['nombre'])} ➜ {que} <i>(~{corto(r.importe)})</i>")
        _porque(porques, d["nombre"], _motivo(r))
    for r in _de_tipo(resultado, "oferta_recibida"):
        verbo = "acepta" if r.accion == "aceptar" else "rechaza"
        nombre = r.detalle["nombre"]
        filas.append(f"{_nombre(nombre)} ➜ {verbo} {corto(r.importe)}")
        _porque(porques, nombre, _motivo(r))
    return filas


def _once(resultado: ResultadoMotor) -> list[str]:
    once = resultado.once
    if once is None:
        return []
    capitan = resultado.inputs["jugadores"][once.capitan_id]["nombre"]
    return [
        "",
        _titulo("🧩", f"ONCE {once.formacion}"),
        f"Capitán <b>{_nombre(capitan)}</b> ({mult(once.multiplicador)}) · "
        f"{coma(once.ep_total)} pts esperados",
    ]


def _once_completo(resultado: ResultadoMotor) -> list[str]:
    """Una línea por línea del campo, de la portería a la delantera."""
    once = resultado.once
    jugadores = resultado.inputs["jugadores"]
    por_linea: dict[str, list[str]] = {p: [] for p in _LINEAS_CAMPO}
    for jid, posicion in zip(once.titulares, once.posiciones, strict=True):
        nombre = _nombre(jugadores[jid]["nombre"])
        if jid == once.capitan_id:
            nombre += " (C)"
        por_linea.setdefault(posicion, []).append(nombre)
    return [
        f"<code>{p}</code> {' · '.join(nombres)}"
        for p, nombres in por_linea.items()
        if nombres
    ]


def _avisos_informe(resultado: ResultadoMotor) -> list[str]:
    """Bajas de mi plantilla y avisos del motor que no son ya una acción."""
    lineas = [_linea_baja(j) for _, j in sorted(_bajas(resultado).items())]
    lineas += [
        e(acortar(a))
        for a in resultado.alertas
        if not a.startswith("URGENTE")  # el saldo negativo ya está en URGENTE
    ]
    return lineas


def _bajas(resultado: ResultadoMotor) -> dict[int, dict]:
    jugadores = resultado.inputs.get("jugadores", {})
    return {jid: j for jid, j in jugadores.items() if j.get("estado") in _BAJAS}


def _linea_baja(j: dict) -> str:
    vuelta = f" · {e(j['vuelta'])}" if j.get("vuelta") else ""
    return f"<b>{_nombre(j['nombre'])}</b> {_BAJAS[j['estado']]}{vuelta}"


# --- Avisos sin repetir -----------------------------------------------------------


def avisos(resultado: ResultadoMotor) -> list[Aviso]:
    """Lo que hace sonar el informe si es nuevo (🚨 saldo negativo, cláusulas en riesgo,
    bajas en mi plantilla; 💰 clausulazos, sin sonido): solo su firma, el texto ya va
    en el informe. Sin la situación, sin firma (se olvida). Con el motor sin datos no
    se da ninguno por resuelto: no se devuelve nada."""
    if resultado.precio is None:
        return []
    saldo = [r for r in _de_tipo(resultado, "saldo") if r.detalle.get("urgente")]
    clausulas = _de_tipo(resultado, "clausula")
    blindar = sorted(r.jugador_id for r in clausulas if r.accion == "blindar")
    clausular = sorted(r.jugador_id for r in clausulas if r.accion == "clausular")
    bajas = sorted([jid, j["estado"]] for jid, j in _bajas(resultado).items())
    return [
        # El de saldo vuelve a sonar en cada mercado que quede antes de la jornada.
        Aviso(
            "saldo",
            firma=[
                resultado.inputs.get("jornada"),
                saldo[0].detalle["mercados_antes_de_jornada"],
            ]
            if saldo
            else None,
        ),
        Aviso("blindar", firma=blindar or None),
        Aviso("bajas", firma=bajas or None),
        Aviso("clausulazos", firma=clausular or None, urgente=False),
    ]


def error_bot(orden: str, texto: str, firma: Any = None) -> Aviso:
    """⚠️ La orden ha fallado (token caducado, endpoint roto...). Se repite solo si
    cambia la `firma` (por defecto, el texto del error); al volver a ir bien se
    olvida."""
    return Aviso(
        f"error:{orden}",
        f"⚠️ <b>Error del bot</b> en <code>{e(orden)}</code>\n{e(texto)}",
        texto if firma is None else firma,
    )


def reinicio() -> str:
    """🔄 La liga se ha reiniciado: empieza una época nueva (`core/epocas.py`)."""
    return (
        "🔄 <b>Reinicio de la liga</b>\n"
        "Empieza una época nueva. No se borra nada: los valores y puntos de los "
        "jugadores y cómo puja cada rival siguen valiendo; el cambio de puntos y de "
        "patrimonio del informe semanal cuenta desde ahora.\n"
        "Si no ha sido un reinicio: <code>python main.py reinicio --deshacer</code>"
    )


def semanal(
    hoy: dict | None,
    hace_una_semana: dict | None,
    evaluacion: dict[str, dict],
    ahora: datetime,
    dias_evaluacion: int,
    revisiones: list | None = None,
    onces: dict | None = None,
) -> str:
    """📈 El resumen de la semana (Fase 7): cómo voy en la liga y cómo les ha ido a
    las recomendaciones, se siguieran o no. `hoy` y `hace_una_semana` como los da
    `BaseDatos.foto_liga`; `evaluacion`, `logic.evaluacion.resumen`; `revisiones`,
    las de `core.recalibracion` (None si no se han podido hacer); `onces`, el de
    `logic.evaluacion_once.resumen_onces`."""
    momento = ahora.astimezone(MADRID)
    lineas = [f"📈 <b>SEMANA · {_DIAS[momento.weekday()]} {momento:%d/%m}</b>"]
    if hoy is not None:
        liga = f"🏆 {hoy['posicion']}.º · {hoy['puntos']} pts"
        if hace_una_semana is not None:
            liga += f" ({hoy['puntos'] - hace_una_semana['puntos']:+d} esta semana)"
        distancia = hoy["lider"] - hoy["puntos"]
        liga += " · eres líder" if distancia <= 0 else f" · líder a {distancia}"
        lineas.append(liga)
        patrimonio = _patrimonio(hoy)
        if patrimonio is not None:
            fila = f"💼 Patrimonio {corto(patrimonio)}"
            antes = _patrimonio(hace_una_semana) if hace_una_semana else None
            if antes is not None:
                cambio = patrimonio - antes
                fila += f" ({'+' if cambio >= 0 else '-'}{corto(abs(cambio))})"
            lineas.append(fila)
    lineas += ["", _titulo("🎯", "RECOMENDACIONES")]
    lineas.append(
        f"<i>Las de los últimos {dias_evaluacion} días, las siguieras o no</i>"
    )
    if not evaluacion:
        lineas.append("Aún no hay recomendaciones con resultado")
    for tipo, r in evaluacion.items():
        partes = [f"<b>{NOMBRES.get(tipo, e(tipo))}</b> {r['total']}"]
        if r["sabidas_si_seguidas"]:
            partes.append(f"seguiste {r['seguidas']}/{r['sabidas_si_seguidas']}")
        if r["pujas_resueltas"]:
            partes.append(f"ganabas {r['ganarian']}/{r['pujas_resueltas']}")
        if r["delta_7d_medio"] is not None:
            cambio = r["delta_7d_medio"]
            partes.append(
                f"valor a 7 días {'+' if cambio >= 0 else '-'}{corto(abs(cambio))}"
            )
        lineas.append(" · ".join(partes))
    lineas += _onces(onces)
    lineas += _modelos(revisiones)
    return "\n".join(lineas)


def _onces(r: dict | None) -> list[str]:
    """🧩 El once del bot frente al mejor posible a toro pasado y al tuyo."""
    if not r or not r["jornadas"]:
        return []
    n = r["jornadas"]
    lineas = [
        "",
        _titulo("🧩", "ONCE"),
        f"<i>Media de {n} jornada{'s' if n != 1 else ''}, con los puntos reales</i>",
    ]
    partes = []
    if r["bot_medio"] is not None:
        partes.append(f"bot {coma(r['bot_medio'])}")
    if r["real_medio"] is not None:
        partes.append(f"tú {coma(r['real_medio'])}")
    partes.append(f"mejor posible {coma(r['mejor_medio'])}")
    lineas.append(" · ".join(partes) + " pts")
    if r["perdidos_bot"] is not None:
        lineas.append(f"El bot deja {coma(r['perdidos_bot'])} pts por jornada")
    if r["capitanes"]:
        lineas.append(
            f"Capitán del bot: el mejor {r['capitan_acertado']}/{r['capitanes']}"
        )
    return lineas


_ESTADOS_REVISION = {"propuesta": "🔧", "revisar": "⚠️"}


def _modelos(revisiones: list | None) -> list[str]:
    """🔧 Si toca recalibrar algún modelo (nunca se cambia solo)."""
    if revisiones is None:
        return []
    filas = [
        f"{_ESTADOS_REVISION[r.estado]} <b>{e(r.modelo)}</b>: {e(r.texto)}"
        for r in revisiones
        if r.estado in _ESTADOS_REVISION
    ]
    if not filas:
        return ["", "✅ Modelos al día: nada que recalibrar"]
    return [
        "",
        _titulo("🔧", "MODELOS"),
        *filas,
        "<i>Propuesta: no se cambia nada sin que lo revises</i>",
    ]


def _patrimonio(foto: dict) -> int | None:
    if foto.get("valor_equipo") is None or foto.get("saldo") is None:
        return None
    return foto["valor_equipo"] + foto["saldo"]


def prueba() -> str:
    return (
        "🚨 <b>Alerta de prueba</b>\n"
        "Si te llega con sonido, las alertas urgentes funcionan."
    )
