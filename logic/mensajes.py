"""Plantillas de los mensajes de Telegram (HTML de Telegram: <b>, <i>, <code> y
<blockquote expandable>, que se muestra cerrado y se abre al tocarlo).

El informe es un solo mensaje: título, saldo, una sección por tipo de acción
(━━ 🚨 URGENTE ━━, 🛒 FICHAJES...) con una línea por acción y la cifra delante, el
capitán, y plegados el once completo, el porqué y los avisos. Cifras cortas (1,37M) y
nombres por el apellido. Cada etiqueta se cierra en la línea en que se abre, salvo los
plegables, que `trocear` nunca parte."""

from __future__ import annotations

import re
from html import escape

from core.notifier import Aviso
from core.tiempo import MADRID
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


def informe(resultado: ResultadoMotor, config: dict) -> str:
    """⚽ El informe del día (HU-01, HU-04) en un solo mensaje."""
    ahora = resultado.fecha_corte.astimezone(MADRID)
    cabecera = f"⚽ <b>MISTER · {_DIAS[ahora.weekday()]} {ahora:%d/%m}"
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
            filas.append(
                "Vende "
                + ", ".join(f"<b>{_nombre(n)}</b>" for n in quienes)
                + " ➜ no empieces en negativo"
            )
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
    for r in pujas[:maximo]:
        d = r.detalle
        opcional = " · opcional" if d["clasificacion"] != "clara" else ""
        filas.append(
            f"<b>{corto(r.importe, exacto=True)}</b> ➜ {_nombre(d['nombre'])} "
            f"<i>{d['posicion']}</i>{opcional}"
        )
        motivo = _motivo(r)
        _porque(
            porques,
            d["nombre"],
            f"sale por {corto(d['precio_salida'])}, la ganas al {pct(d['p_ganar'])}"
            + (f". {motivo}" if motivo else ""),
        )
    if len(pujas) > maximo:
        filas.append(f"<i>… y {len(pujas) - maximo} más, menos claras</i>")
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
    """Ventas y ofertas recibidas: lo que sale de mi plantilla."""
    filas = []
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


# --- Avisos sueltos (sin repetir) ------------------------------------------------


def avisos(resultado: ResultadoMotor) -> list[Aviso]:
    """Los avisos que no se repiten mientras no cambien: 🚨 urgentes (saldo negativo,
    cláusulas en riesgo, bajas en mi plantilla) y 💰 clausulazos. El informe ya los
    incluye; sueltos sirven para vigilar entre informes. Con el motor sin datos no se
    da ninguno por resuelto: no se devuelve nada."""
    if resultado.precio is None:
        return []
    return [
        _aviso_saldo(resultado),
        _aviso_blindar(resultado),
        _aviso_bajas(resultado),
        _aviso_clausulazos(resultado),
    ]


def _aviso(titulo: str, lineas: list[str]) -> str:
    return "\n".join([titulo, *lineas])


def _aviso_saldo(resultado: ResultadoMotor) -> Aviso:
    recs = [r for r in _de_tipo(resultado, "saldo") if r.detalle.get("urgente")]
    if not recs:
        return Aviso("saldo")
    r = recs[0]
    lineas = [e(acortar(f.descripcion)) for f in r.factores[:1]]
    nombres = resultado.inputs.get("jugadores", {})
    plan = r.detalle["plan"]
    if plan["jugadores"]:
        quienes = ", ".join(e(nombres[j]["nombre"]) for j in plan["jugadores"])
        lineas.append(f"Vende {quienes} (+{corto(plan['ingreso'])})")
    # Se repite en cada mercado que quede antes de la jornada, hasta que se corrija.
    firma = [resultado.inputs.get("jornada"), r.detalle["mercados_antes_de_jornada"]]
    return Aviso("saldo", _aviso("🚨 <b>Saldo negativo</b>", lineas), firma)


def _aviso_blindar(resultado: ResultadoMotor) -> Aviso:
    recs = [r for r in _de_tipo(resultado, "clausula") if r.accion == "blindar"]
    if not recs:
        return Aviso("blindar")
    lineas = [
        f"Sube la cláusula de <b>{e(r.detalle['nombre'])}</b> a "
        f"{corto(r.detalle['clausula_despues'])} (cuesta {corto(r.importe)}): "
        f"{pct(r.detalle['riesgo'])} de que te lo roben"
        for r in recs
    ]
    firma = sorted(r.jugador_id for r in recs)
    return Aviso("blindar", _aviso("🚨 <b>Cláusulas en riesgo</b>", lineas), firma)


def _aviso_bajas(resultado: ResultadoMotor) -> Aviso:
    bajas = _bajas(resultado)
    if not bajas:
        return Aviso("bajas")
    lineas = [_linea_baja(j) for _, j in sorted(bajas.items())]
    firma = sorted([jid, j["estado"]] for jid, j in bajas.items())
    return Aviso("bajas", _aviso("🚨 <b>Bajas en tu plantilla</b>", lineas), firma)


def _aviso_clausulazos(resultado: ResultadoMotor) -> Aviso:
    recs = [r for r in _de_tipo(resultado, "clausula") if r.accion == "clausular"]
    if not recs:
        return Aviso("clausulazos")
    lineas = [
        f"Clausula a <b>{e(r.detalle['nombre'])}</b> ({e(r.detalle['rival'])}) "
        f"por {corto(r.importe)}"
        for r in recs
    ]
    firma = sorted(r.jugador_id for r in recs)
    texto = _aviso("💰 <b>Oportunidad de clausulazo</b>", lineas)
    return Aviso("clausulazos", texto, firma, urgente=False)


def error_bot(orden: str, texto: str) -> Aviso:
    """⚠️ La orden ha fallado (token caducado, endpoint roto...). Se repite solo si
    cambia el error; al volver a ir bien se olvida."""
    return Aviso(
        f"error:{orden}",
        f"⚠️ <b>Error del bot</b> en <code>{e(orden)}</code>\n{e(texto)}",
        texto,
    )


def prueba() -> str:
    return (
        "🚨 <b>Alerta de prueba</b>\n"
        "Si te llega con sonido, las alertas urgentes funcionan."
    )
