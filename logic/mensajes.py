"""Plantillas de los mensajes de Telegram (HTML de Telegram: solo <b>, <i>, <code>...).
El informe es un solo mensaje que empieza por lo que hay que hacer hoy, en orden, con
el porqué en una línea, y cifras cortas (1,37M). Cada etiqueta se abre y se cierra en
la misma línea, para que el troceado por líneas no las rompa."""

from __future__ import annotations

import re
from html import escape

from core.notifier import Aviso
from core.tiempo import MADRID
from logic.formato import coma, corto, mult, pct
from logic.recommender import ResultadoMotor
from logic.tipos import Recomendacion

_BAJAS = {"lesion": "lesionado", "sancion": "sancionado"}
_DIAS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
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


def _porque(texto: str) -> str:
    return f"    <i>{e(acortar(texto))}</i>"


def _motivo(r: Recomendacion) -> str | None:
    return r.factores[0].descripcion if r.factores else None


# --- Informe diario ---------------------------------------------------------------


def informe(resultado: ResultadoMotor, config: dict) -> str:
    """📊 El informe del día (HU-01, HU-04): qué hacer hoy, el once y los avisos."""
    ahora = resultado.fecha_corte.astimezone(MADRID)
    cabecera = f"📊 <b>Mister · {_DIAS[ahora.weekday()]} {ahora:%d/%m}</b>"
    jornada = resultado.inputs.get("jornada")
    if jornada is not None:
        cabecera += f" · jornada {jornada}"
    lineas = [cabecera]
    if resultado.precio is None:  # el motor no ha podido recomendar: solo el motivo
        return "\n".join(lineas + [f"• {e(a)}" for a in resultado.alertas])
    lineas += _saldo(resultado)
    lineas += ["", "✅ <b>Qué hacer hoy</b>"]
    acciones = _acciones(resultado, config["notificaciones"]["max_pujas"])
    for i, (accion, motivo) in enumerate(acciones, start=1):
        lineas.append(f"{i}. {accion}")
        if motivo:
            lineas.append(_porque(motivo))
    if not acciones:
        lineas.append("Nada: hoy no hace falta tocar nada")
    lineas += _once(resultado)
    lineas += _avisos_informe(resultado)
    return "\n".join(lineas)


def _saldo(resultado: ResultadoMotor) -> list[str]:
    saldo = resultado.inputs.get("saldo")
    if saldo is None:
        return []
    actual = saldo["saldo_futuro"]
    if actual is None:
        actual = saldo["saldo"]
    if actual is None:
        return []
    return [
        f"💶 Saldo {corto(actual)} → {corto(saldo['saldo_proyectado'])} "
        "al empezar la jornada si haces todo"
    ]


def _acciones(
    resultado: ResultadoMotor, max_pujas: int
) -> list[tuple[str, str | None]]:
    """(acción, porqué) en orden de prioridad: lo urgente, fichajes, ventas, ofertas."""
    acciones: list[tuple[str, str | None]] = []
    for r in _de_tipo(resultado, "saldo"):
        if r.detalle.get("urgente"):
            plan = r.detalle["plan"]
            nombres = resultado.inputs.get("jugadores", {})
            quienes = ", ".join(e(nombres[j]["nombre"]) for j in plan["jugadores"])
            acciones.append(
                (
                    f"🚨 Vende {quienes} para no empezar la jornada en negativo",
                    f"Empezarías con {corto(r.detalle['saldo_proyectado'])}: "
                    "con saldo negativo no puntúas",
                )
            )
    clausulas = _de_tipo(resultado, "clausula")
    for r in clausulas:
        if r.accion == "blindar":
            d = r.detalle
            acciones.append(
                (
                    f"🚨 Sube la cláusula de <b>{e(d['nombre'])}</b> a "
                    f"{corto(d['clausula_despues'])} (cuesta {corto(r.importe)})",
                    f"{pct(d['riesgo'])} de que te lo roben esta semana",
                )
            )
    pujas = _de_tipo(resultado, "puja")
    for r in pujas[:max_pujas]:
        d = r.detalle
        opcional = " · <i>opcional</i>" if d["clasificacion"] != "clara" else ""
        acciones.append(
            (
                f"🛒 Puja <b>{corto(r.importe, exacto=True)}</b> por "
                f"<b>{e(d['nombre'])}</b> ({d['posicion']}){opcional}",
                f"Sale por {corto(d['precio_salida'])} · la ganas al "
                f"{pct(d['p_ganar'])}" + (f" · {_motivo(r)}" if r.factores else ""),
            )
        )
    if len(pujas) > max_pujas:
        acciones.append((f"… y {len(pujas) - max_pujas} pujas más, menos claras", None))
    for r in _de_tipo(resultado, "mercado"):
        acciones.append(("🛒 Hoy no pujes", r.detalle["motivo"]))
    for r in clausulas:
        if r.accion == "clausular":
            d = r.detalle
            acciones.append(
                (
                    f"💰 Clausula a <b>{e(d['nombre'])}</b> ({e(d['rival'])}) por "
                    f"{corto(r.importe)}",
                    _motivo(r),
                )
            )
    for r in _de_tipo(resultado, "venta"):
        d = r.detalle
        if d["ya_en_mercado"]:
            continue  # ya está hecho
        verbo = "Vende a" if r.accion == "vender" else "Pon en venta a"
        acciones.append(
            (
                f"🏷️ {verbo} <b>{e(d['nombre'])}</b> (~{corto(r.importe)})",
                _motivo(r),
            )
        )
    for r in _de_tipo(resultado, "oferta_recibida"):
        verbo = "Acepta" if r.accion == "aceptar" else "Rechaza"
        acciones.append(
            (
                f"📩 {verbo} la oferta de {corto(r.importe)} por "
                f"<b>{e(r.detalle['nombre'])}</b>",
                _motivo(r),
            )
        )
    return acciones


def _once(resultado: ResultadoMotor) -> list[str]:
    """🧩 El once recomendado, una línea por línea del campo."""
    once = resultado.once
    if once is None:
        return []
    jugadores = resultado.inputs["jugadores"]
    por_linea: dict[str, list[str]] = {p: [] for p in _LINEAS_CAMPO}
    for jid, posicion in zip(once.titulares, once.posiciones, strict=True):
        nombre = e(jugadores[jid]["nombre"])
        if jid == once.capitan_id:
            nombre = f"<b>{nombre} (C {mult(once.multiplicador)})</b>"
        por_linea.setdefault(posicion, []).append(nombre)
    lineas = [
        "",
        f"🧩 <b>Once {once.formacion}</b> · {coma(once.ep_total)} pts esperados",
    ]
    lineas += [
        f"<code>{p}</code> {' · '.join(nombres)}"
        for p, nombres in por_linea.items()
        if nombres
    ]
    return lineas


def _avisos_informe(resultado: ResultadoMotor) -> list[str]:
    """⚠️ Bajas de mi plantilla y avisos del motor que no son ya una acción."""
    lineas = [_linea_baja(j) for _, j in sorted(_bajas(resultado).items())]
    lineas += [
        f"• {e(acortar(a))}"
        for a in resultado.alertas
        if not a.startswith("URGENTE")  # el saldo negativo ya es la acción 1
    ]
    return ["", "⚠️ <b>Avisos</b>", *lineas] if lineas else []


def _bajas(resultado: ResultadoMotor) -> dict[int, dict]:
    jugadores = resultado.inputs.get("jugadores", {})
    return {jid: j for jid, j in jugadores.items() if j.get("estado") in _BAJAS}


def _linea_baja(j: dict) -> str:
    vuelta = f" · {e(j['vuelta'])}" if j.get("vuelta") else ""
    return f"• {e(j['nombre'])} {_BAJAS[j['estado']]}{vuelta}"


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
