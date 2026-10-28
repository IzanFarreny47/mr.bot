"""Plantillas de los mensajes de Telegram (HTML de Telegram: solo <b>, <i>, <code>...).
Cortas y accionables: la cifra, qué hacer y el porqué. Cada etiqueta se abre y se
cierra en la misma línea, para que el troceado por líneas no las rompa."""

from __future__ import annotations

from html import escape

from core.notifier import Aviso
from core.tiempo import MADRID
from logic.formato import coma, euros, mult, pct
from logic.recommender import ResultadoMotor
from logic.tipos import Recomendacion

_MARCAS_PUJA = {"clara": "🟢", "interesante": "🟡"}
_ACCIONES_VENTA = {"vender": "Vender", "poner_en_mercado": "Poner en el mercado"}
_MARCAS_OFERTA = {"aceptar": "✅ Aceptar", "rechazar": "❌ Rechazar"}
_BAJAS = {"lesion": "lesionado", "sancion": "sancionado"}


def e(texto: object) -> str:
    """Escapa un texto para el HTML de Telegram (nombres con & o <)."""
    return escape(str(texto), quote=False)


def _de_tipo(resultado: ResultadoMotor, *tipos: str) -> list[Recomendacion]:
    return [r for r in resultado.recomendaciones if r.tipo in tipos]


def _porque(r: Recomendacion, n: int = 2) -> list[str]:
    return [f"   <i>{e(f.descripcion)}</i>" for f in r.factores[:n]]


def _dia(resultado: ResultadoMotor) -> str:
    return resultado.fecha_corte.astimezone(MADRID).strftime("%d/%m")


def informe_mercado(resultado: ResultadoMotor, config: dict) -> str:
    """📊 Informe diario (HU-01): pujas, ventas, ofertas, saldo y avisos."""
    lineas = [f"📊 <b>Informe de mercado</b> · {_dia(resultado)}"]
    if resultado.precio is None:  # el motor no ha podido recomendar: solo el motivo
        return "\n".join(lineas + [f"• {e(a)}" for a in resultado.alertas])
    saldo = resultado.inputs.get("saldo")
    if saldo is not None:
        actual = (
            saldo["saldo_futuro"]
            if saldo["saldo_futuro"] is not None
            else (saldo["saldo"])
        )
        if actual is not None:
            lineas.append(
                f"Saldo {euros(actual)} · al empezar la jornada "
                f"{euros(saldo['saldo_proyectado'])}"
            )
    lineas.append(f"Cada punto vale {euros(resultado.precio.euros_por_punto)}")
    lineas += _pujas(resultado, config["notificaciones"]["max_pujas"])
    lineas += _ventas(resultado)
    lineas += _ofertas(resultado)
    if resultado.alertas:
        lineas += ["", "<b>Avisos</b>"] + [f"• {e(a)}" for a in resultado.alertas]
    return "\n".join(lineas)


def _pujas(resultado: ResultadoMotor, maximo: int) -> list[str]:
    recs = _de_tipo(resultado, "puja", "mercado")
    if not recs:
        return []
    lineas = ["", "<b>Pujas</b>"]
    pujas = [r for r in recs if r.tipo == "puja"]
    for r in recs:
        if r.tipo == "mercado":
            lineas.append(f"Hoy no pujes: {e(r.detalle['motivo'])}")
    for r in pujas[:maximo]:
        d = r.detalle
        lineas.append(
            f"{_MARCAS_PUJA[d['clasificacion']]} <b>{e(d['nombre'])}</b> "
            f"({d['posicion']}) · salida {euros(d['precio_salida'])} → puja "
            f"<b>{euros(r.importe)}</b> (máx. {euros(d['puja_maxima'])}) · "
            f"gana al {pct(d['p_ganar'])}"
        )
        lineas += _porque(r)
    if len(pujas) > maximo:
        lineas.append(f"… y {len(pujas) - maximo} más (python main.py recomendar)")
    return lineas


def _ventas(resultado: ResultadoMotor) -> list[str]:
    recs = _de_tipo(resultado, "venta")
    if not recs:
        return []
    lineas = ["", "<b>Ventas</b>"]
    for r in recs:
        d = r.detalle
        lineas.append(
            f"{_ACCIONES_VENTA[r.accion]} <b>{e(d['nombre'])}</b> ({d['posicion']}) · "
            f"esperas {euros(r.importe)}"
            + (" · ya en el mercado" if d["ya_en_mercado"] else "")
        )
        lineas += _porque(r)
    return lineas


def _ofertas(resultado: ResultadoMotor) -> list[str]:
    recs = _de_tipo(resultado, "oferta_recibida")
    if not recs:
        return []
    lineas = ["", "<b>Ofertas recibidas</b>"]
    for r in recs:
        lineas.append(
            f"{_MARCAS_OFERTA[r.accion]}: <b>{e(r.detalle['nombre'])}</b> · "
            f"ofrecen {euros(r.importe)}"
        )
        lineas += _porque(r)
    return lineas


def alineacion(resultado: ResultadoMotor) -> str | None:
    """🧩 Once recomendado (HU-04), con el capitán y el banquillo."""
    once = resultado.once
    if once is None:
        return None
    jugadores = resultado.inputs["jugadores"]
    lineas = [
        f"🧩 <b>Alineación para la jornada {resultado.inputs['jornada']}</b> · "
        f"{once.formacion}"
    ]
    for jid, posicion in zip(once.titulares, once.posiciones, strict=True):
        j = jugadores[jid]
        capitan = (
            f" · <b>capitán {mult(once.multiplicador)}</b>"
            if jid == once.capitan_id
            else ""
        )
        lineas.append(
            f"<code>{posicion}</code> {e(j['nombre'])} · {coma(j['ep'])} pts{capitan}"
        )
    lineas.append(f"Total: <b>{coma(once.ep_total)} pts esperados</b>")
    for r in _de_tipo(resultado, "alineacion"):
        banquillo = r.detalle["banquillo"]
        if banquillo:
            nombres = ", ".join(e(jugadores[b]["nombre"]) for b in banquillo)
            lineas.append(f"Banquillo: {nombres}")
    return "\n".join(lineas)


def avisos(resultado: ResultadoMotor) -> list[Aviso]:
    """Los avisos que no se repiten mientras no cambien: 🚨 urgentes (saldo negativo,
    cláusulas en riesgo, bajas en mi plantilla) y 💰 clausulazos. Con el motor sin
    datos no se da ninguno por resuelto: no se devuelve nada."""
    if resultado.precio is None:
        return []
    return [
        _aviso_saldo(resultado),
        _aviso_blindar(resultado),
        _aviso_bajas(resultado),
        _aviso_clausulazos(resultado),
    ]


def _urgente(titulo: str, lineas: list[str]) -> str:
    return "\n".join([f"🚨 <b>{titulo}</b>", *lineas])


def _aviso_saldo(resultado: ResultadoMotor) -> Aviso:
    recs = [r for r in _de_tipo(resultado, "saldo") if r.detalle.get("urgente")]
    if not recs:
        return Aviso("saldo")
    r = recs[0]
    lineas = [e(f.descripcion) for f in r.factores]
    nombres = resultado.inputs.get("jugadores", {})
    plan = r.detalle["plan"]
    if plan["jugadores"]:
        quienes = ", ".join(e(nombres[j]["nombre"]) for j in plan["jugadores"])
        lineas.append(f"Para cubrirlo: vende {quienes} ({euros(plan['ingreso'])})")
    # Se repite en cada mercado que quede antes de la jornada, hasta que se corrija.
    firma = [resultado.inputs.get("jornada"), r.detalle["mercados_antes_de_jornada"]]
    return Aviso("saldo", _urgente("Saldo negativo", lineas), firma)


def _aviso_blindar(resultado: ResultadoMotor) -> Aviso:
    recs = [r for r in _de_tipo(resultado, "clausula") if r.accion == "blindar"]
    if not recs:
        return Aviso("blindar")
    lineas = []
    for r in recs:
        d = r.detalle
        lineas.append(
            f"<b>{e(d['nombre'])}</b>: riesgo de robo {pct(d['riesgo'], 1)} · sube la "
            f"cláusula a {euros(d['clausula_despues'])} (coste {euros(r.importe)})"
        )
        lineas += _porque(r, 1)
    firma = sorted(r.jugador_id for r in recs)
    return Aviso("blindar", _urgente("Cláusulas en riesgo", lineas), firma)


def _aviso_bajas(resultado: ResultadoMotor) -> Aviso:
    jugadores = resultado.inputs.get("jugadores", {})
    bajas = {jid: j for jid, j in jugadores.items() if j.get("estado") in _BAJAS}
    if not bajas:
        return Aviso("bajas")
    titulares = set(resultado.once.titulares) if resultado.once else set()
    vender = {r.jugador_id for r in _de_tipo(resultado, "venta")}
    lineas = []
    for jid, j in sorted(bajas.items()):
        vuelta = f" (vuelta: {e(j['vuelta'])})" if j.get("vuelta") else ""
        if jid in titulares:
            que_hacer = "sigue en el once recomendado: revísalo"
        elif jid in vender:
            que_hacer = "fuera del once; está en las ventas recomendadas"
        else:
            que_hacer = "fuera del once recomendado"
        lineas.append(
            f"<b>{e(j['nombre'])}</b> {_BAJAS[j['estado']]}{vuelta} · {que_hacer}"
        )
    firma = sorted([jid, j["estado"]] for jid, j in bajas.items())
    return Aviso("bajas", _urgente("Bajas en tu plantilla", lineas), firma)


def _aviso_clausulazos(resultado: ResultadoMotor) -> Aviso:
    recs = [r for r in _de_tipo(resultado, "clausula") if r.accion == "clausular"]
    if not recs:
        return Aviso("clausulazos")
    lineas = ["💰 <b>Oportunidad de clausulazo</b>"]
    for r in recs:
        d = r.detalle
        lineas.append(
            f"<b>{e(d['nombre'])}</b> (de {e(d['rival'])}) · cláusula "
            f"{euros(r.importe)} · beneficio esperado {euros(round(r.score))}"
        )
        lineas += _porque(r)
    firma = sorted(r.jugador_id for r in recs)
    return Aviso("clausulazos", "\n".join(lineas), firma, urgente=False)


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
