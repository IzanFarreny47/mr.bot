"""Plantillas de los mensajes de Telegram (HTML de Telegram: <b>, <i>, <code> y
<blockquote expandable>, que se muestra cerrado y se abre al tocarlo).

El informe es un solo mensaje: título, saldo, una sección por tipo de acción
(━━ 🚨 URGENTE ━━, 🛒 FICHAJES...) con una línea por acción y la cifra delante, el
capitán, y plegados el once completo, el porqué y los avisos. Cifras cortas (1,37M) y
nombres por el apellido. Cada etiqueta se cierra en la línea en que se abre, salvo los
plegables, que `trocear` nunca parte."""

from __future__ import annotations

import re
from collections.abc import Set
from datetime import datetime, timedelta
from html import escape
from typing import Any

from core.models import ORDEN_POSICIONES
from core.notifier import Aviso
from core.tiempo import MADRID, dia_madrid
from logic.evaluacion import NOMBRES
from logic.formato import coma, corto, hora_madrid, mult, pct
from logic.recommender import ResultadoMotor
from logic.simulacion import CompraSimulada, ResumenSimulacion
from logic.tipos import Recomendacion

_BAJAS = {"lesion": "lesionado", "sancion": "sancionado"}
_CAIDA_FUERTE = 0.10  # del valor en 7 días
_DIAS = ("LUN", "MAR", "MIÉ", "JUE", "VIE", "SÁB", "DOM")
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


def informe(
    resultado: ResultadoMotor,
    config: dict,
    titulo: str = "⚽ MISTER",
    nuevo: list[str] | None = None,
    repetidas: Set[tuple[int, str]] = frozenset(),
    calladas: Set[tuple[int, str]] = frozenset(),
) -> str:
    """⚽ El informe del día (HU-01, HU-04) en un solo mensaje. Los de las tareas
    programadas (Fase 6) cambian el `titulo`: 🔔 AVISO, ⏱️ PREJORNADA... `nuevo`: lo
    que ha cambiado, para no tener que buscarlo en el informe entero. `repetidas`: las
    ventas que ya se han dicho varios días van plegadas; `calladas`: las que el usuario
    no quiere volver a ver, fuera."""
    ahora = resultado.fecha_corte.astimezone(MADRID)
    emoji, _, nombre = titulo.partition(" ")
    cabecera = f"{emoji} <b>{nombre} · {_DIAS[ahora.weekday()]} {ahora:%d/%m}"
    jornada = resultado.inputs.get("jornada")
    if jornada is not None:
        cabecera += f" · JORNADA {jornada}"
    lineas = [cabecera + "</b>"]
    if nuevo:
        lineas.append(f"🆕 {' · '.join(nuevo)}")
    if resultado.precio is None:  # el motor no ha podido recomendar: solo el motivo
        return "\n".join(lineas + [f"• {e(a)}" for a in resultado.alertas])
    lineas += _saldo(resultado)
    porques: list[str] = []
    en_silencio = _ventas_dichas(resultado, calladas)
    ya_dichas = _ventas_dichas(resultado, repetidas) - en_silencio
    ocultas = en_silencio | ya_dichas
    secciones = [
        ("🚨", "URGENTE", _urgente(resultado, config, porques)),
        ("🛒", "FICHAJES", _fichajes(resultado, config, porques)),
        ("💰", "CLAUSULAZOS", _clausulazos(resultado, porques)),
        ("🏷️", "VENTAS", _ventas(resultado, porques, ocultas)),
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
    siguen = _filas_venta(resultado, [], ya_dichas)
    if siguen:
        plegables.append(_plegable(f"🔁 Siguen por vender ({len(siguen)})", siguen))
    ofertas = _ofertas_rivales(resultado)
    if ofertas:
        plegables.append(
            _plegable("🤝 Ofertas que podrías hacer (casi nunca aceptan)", ofertas)
        )
    capitanes = _capitanes(resultado)
    if capitanes:
        plegables.append(_plegable("👑 Capitanes x3 que te faltan", capitanes))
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
    proyectado = saldo["saldo_proyectado"]
    if corto(proyectado) == corto(actual):
        return [f"💶 Tienes {corto(actual)}"]
    return [
        f"💶 Tienes {corto(actual)} · tras los fichajes, {corto(proyectado)} "
        + (
            "<i>(con la oferta que aceptas, sin más ventas)</i>"
            if saldo.get("ofertas_aceptadas")
            else "<i>(sin contar ventas)</i>"
        )
    ]


def _urgente(resultado: ResultadoMotor, config: dict, porques: list[str]) -> list[str]:
    """Saldo negativo al empezar la jornada y cláusulas en riesgo."""
    return _venta_urgente(resultado, porques) + _blindajes(resultado, config, porques)


def _venta_urgente(resultado: ResultadoMotor, porques: list[str]) -> list[str]:
    """Lo que hay que vender para no empezar la jornada en negativo."""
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
    return filas


def _blindajes(
    resultado: ResultadoMotor, config: dict, porques: list[str]
) -> list[str]:
    """Mis cláusulas que conviene subir."""
    filas = []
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
    ahora = resultado.fecha_corte
    cierres = [cierre_corto(r.detalle.get("cierra"), ahora) for r in pujas[:maximo]]
    # Las que antes cierran, arriba; dentro de cada cierre, por lo buenas que son.
    orden = sorted(
        range(len(cierres)), key=lambda i: (pujas[i].detalle.get("cierra") or "", i)
    )
    ultimo = None
    for i in orden:
        r, cierre = pujas[i], cierres[i]
        if cierre is not None and cierre != ultimo:
            filas.append(f"⏰ <i>Hasta {cierre}</i>")
            ultimo = cierre
        d = r.detalle
        opcional = " · opcional" if d["clasificacion"] != "clara" else ""
        # Comprar a uno que va a la baja puede tener sentido (puntos, quitárselo a
        # un rival), pero tiene que verse.
        baja = d.get("cambio_7d", 0.0) <= -umbral
        filas.append(
            f"<b>{corto(r.importe, exacto=True)}</b> ➜ {_nombre(d['nombre'])} "
            f"<i>{d['posicion']}</i>{_maximo(r)}{opcional}{' 🔻' if baja else ''}"
        )
        motivo = _motivo(r)
        aviso = f". Ojo: se espera que baje un {pct(-d['cambio_7d'])}" if baja else ""
        _porque(
            porques,
            d["nombre"],
            f"sale por {corto(d['precio_salida'])}, la ganas al {pct(d['p_ganar'])}"
            + (f". {motivo}" if motivo else "")
            + (". Ya no llega a la próxima jornada" if d.get("no_llega") else "")
            + aviso,
        )
    if len(pujas) > maximo:
        filas.append(f"<i>… y {len(pujas) - maximo} más, menos claras</i>")
    for r in _de_tipo(resultado, "mercado"):
        filas.append(f"Hoy no pujes: <i>{e(acortar(r.detalle['motivo']))}</i>")
    return filas


def _ofertas_rivales(resultado: ResultadoMotor) -> list[str]:
    """Ofertas directas que podría hacer, con el dueño. Aparte de los fichajes: que el
    otro acepte es raro y no tienen hora de cierre."""
    filas = []
    for r in _de_tipo(resultado, "oferta_rival"):
        d = r.detalle
        dueno = resultado.managers.get(d.get("dueno_id"))
        de = f" <i>(de {e(dueno)})</i>" if dueno else ""
        motivo = _motivo(r)
        filas.append(
            f"<b>{corto(r.importe, exacto=True)}</b> ➜ ofrece por "
            f"{_nombre(d['nombre'])} <i>{d['posicion']}</i>{de}"
            + (f": {e(acortar(motivo))}" if motivo else "")
        )
    return filas


def _maximo(r: Recomendacion) -> str:
    """Hasta dónde merece la pena subir, si es más de lo que se propone."""
    tope = r.detalle.get("puja_maxima")
    if not tope or r.importe is None or corto(tope) == corto(r.importe):
        return ""
    return f" <i>(máx. {corto(tope)})</i>"


def cierre_corto(cierra: str | datetime | None, ahora: datetime) -> str | None:
    """«hoy a las 17:00», «mañana a las 05:00», «el sáb a las 17:00»."""
    if cierra is None:
        return None
    if isinstance(cierra, str):
        cierra = datetime.fromisoformat(cierra)
    local = cierra.astimezone(MADRID)
    dias = (local.date() - ahora.astimezone(MADRID).date()).days
    dia = {0: "hoy", 1: "mañana"}.get(dias) or f"el {_DIAS[local.weekday()].lower()}"
    return f"{dia} a las {local:%H:%M}"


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


def _ventas_dichas(resultado: ResultadoMotor, dichas: Set[tuple[int, str]]) -> set[int]:
    """Los jugadores cuya venta de hoy ya está en `dichas` (jugador, acción). Pasar de
    «a la venta» a «véndelo ya» es nuevo, aunque lo otro ya se dijera o se callara."""
    return {
        r.jugador_id
        for r in _de_tipo(resultado, "venta")
        if callada(r.jugador_id, r.accion, dichas)
    }


def callada(jugador_id: int, accion: str, dichas: Set[tuple[int, str]]) -> bool:
    return (jugador_id, accion) in dichas or (jugador_id, "vender") in dichas


def _filas_venta(
    resultado: ResultadoMotor, porques: list[str], solo: Set[int]
) -> list[str]:
    """Una línea por cada venta recomendada de `solo` que no está ya en el mercado."""
    filas = []
    for r in _de_tipo(resultado, "venta"):
        d = r.detalle
        if d["ya_en_mercado"] or r.jugador_id not in solo:
            continue  # ya está hecho (o no toca aquí)
        que = "véndelo ya" if r.accion == "vender" else "a la venta"
        # Cada día que pasa vale menos: esperar cuesta dinero.
        cae = d.get("cambio_7d", 0.0) <= -_CAIDA_FUERTE
        filas.append(
            f"{_nombre(d['nombre'])} ➜ {que}{' hoy 🔻' if cae else ''} "
            f"<i>(~{corto(r.importe)})</i>"
        )
        motivo = _motivo(r) or ""
        if cae and "que baje" not in motivo:
            motivo += f". Se espera que baje un {pct(-d['cambio_7d'])}"
        _porque(porques, d["nombre"], motivo)
    return filas


def _ventas(
    resultado: ResultadoMotor, porques: list[str], ocultas: Set[int] = frozenset()
) -> list[str]:
    """Ventas (sin las `ocultas`) y ofertas recibidas (lo que sale de mi plantilla) y
    el aviso de quedarse por debajo de la reserva."""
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
        if r.accion == "cubrir_saldo" and not r.detalle.get("urgente"):
            plan = r.detalle["plan"]
            falta = corto(-r.detalle["saldo_proyectado"])
            vende = ", ".join(_quien(resultado, j) for j in plan["jugadores"])
            filas.append(f"Si ganas todas tus pujas te faltan {falta} ➜ vende {vende}")
        if r.accion == "reponer_reserva":
            filas.append(
                f"Reserva ➜ quedarías en {corto(r.detalle['saldo_proyectado'])}"
            )
            porques.append(f"<b>Reserva</b>: {e(acortar(_motivo(r) or ''))}")
    # Los del plan de las pujas ya están dichos arriba.
    del_plan = {
        j
        for r in _de_tipo(resultado, "saldo")
        for j in (r.detalle.get("plan") or {}).get("jugadores", ())
    }
    visibles = {r.jugador_id for r in _de_tipo(resultado, "venta")}
    visibles -= set(ocultas) | del_plan
    filas += _filas_venta(resultado, porques, visibles)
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


def _capitanes(resultado: ResultadoMotor) -> list[str]:
    """Los que mejorarían a mi capitán: lo que sumarían y cómo se consiguen."""
    filas = []
    for c in resultado.inputs.get("capitanes") or []:
        if c["dueno_id"] is not None:
            como = f"de {e(resultado.managers.get(c['dueno_id'], 'otro manager'))}"
            if c.get("clausula"):
                como += f", cláusula {corto(c['clausula'])}"
            if c.get("protegido"):
                como += ", protegido"
        elif c.get("precio_salida"):
            cierre = cierre_corto(c.get("cierra"), resultado.fecha_corte)
            como = f"en el mercado por {corto(c['precio_salida'])}"
            como += f", hasta {cierre}" if cierre else ""
        else:
            como = "sin dueño: puja cuando salga al mercado"
        filas.append(
            f"<b>{_nombre(c['nombre'])}</b> <i>{c['posicion']} {corto(c['valor'])}"
            f"{' (bajará de 5M)' if c.get('bajara') else ''}</i> "
            f"{coma(c['mejora'], signo=True)} pts/jornada · {como}"
        )
    return filas


def _once_completo(resultado: ResultadoMotor) -> list[str]:
    """Una línea por línea del campo, de la portería a la delantera."""
    once = resultado.once
    jugadores = resultado.inputs["jugadores"]
    por_linea: dict[str, list[str]] = {p: [] for p in ORDEN_POSICIONES}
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
    jugadores = resultado.inputs.get("jugadores", {})
    dudas = (j for _, j in sorted(jugadores.items()) if j.get("estado") == "duda")
    lineas += [_linea_duda(j) for j in dudas]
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


def _linea_duda(j: dict) -> str:
    return f"<b>{_nombre(j['nombre'])}</b> en duda · juega al {pct(j['p_juega'])}"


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
        Aviso("blindar", firma=blindar or None, por_elementos=True),
        Aviso("bajas", firma=bajas or None, por_elementos=True),
        Aviso(
            "clausulazos", firma=clausular or None, urgente=False, por_elementos=True
        ),
    ]


def _quien(resultado: ResultadoMotor, jid: int) -> str:
    j = resultado.inputs.get("jugadores", {}).get(jid)
    return f"<b>{_nombre(j['nombre'])}</b>" if j else "un jugador"


def novedades(resultado: ResultadoMotor, nuevos: dict[str, Any]) -> list[str]:
    """Lo que ha hecho saltar un aviso, para su primera línea. `nuevos`: clave del aviso
    → lo que no estaba la última vez."""
    lineas = []
    if nuevos.get("saldo"):
        lineas.append("empezarías en <b>negativo</b>")
    for jid in nuevos.get("blindar") or []:
        lineas.append(f"cláusula de {_quien(resultado, jid)} en riesgo")
    for jid, estado in nuevos.get("bajas") or []:
        lineas.append(f"{_quien(resultado, jid)} {_BAJAS.get(estado, 'baja')}")
    return lineas


def cambios_prejornada(
    resultado: ResultadoMotor, antes: dict, ahora: dict
) -> list[str]:
    """Qué ha cambiado desde la prejornada (`core.tareas.firma_prejornada`): quién entra
    y sale del once, el capitán y lo urgente nuevo. Vacío si solo se resuelve algo."""
    lineas = []
    once_antes, once = set(antes.get("once") or []), set(ahora.get("once") or [])
    entran, salen = sorted(once - once_antes), sorted(once_antes - once)
    if entran:
        lineas.append("entra " + ", ".join(_quien(resultado, j) for j in entran))
    if salen:
        lineas.append("sale " + ", ".join(_quien(resultado, j) for j in salen))
    if ahora.get("capitan") and ahora["capitan"] != antes.get("capitan"):
        lineas.append(f"capitán {_quien(resultado, ahora['capitan'])}")
    avisos_antes, nuevos = antes.get("avisos") or {}, {}
    for clave, firma in (ahora.get("avisos") or {}).items():
        previos = avisos_antes.get(clave) or []
        if clave == "saldo":
            nuevos[clave] = firma != previos and firma
        else:
            nuevos[clave] = [x for x in firma if x not in previos]
    return lineas + novedades(resultado, nuevos)


def sin_datos(desde: datetime, ultima: datetime | None, error: str) -> str:
    """Mister lleva horas sin contestar: con qué datos se está decidiendo."""
    texto = f"Mister no contesta desde el {_momento(desde)} ({error})."
    if ultima is not None:
        texto += f" Lo último que sé es del {_momento(ultima)}: mira la web antes de"
        texto += " pujar."
    return texto + " Sigo intentándolo."


def _momento(m: datetime) -> str:
    return f"{_DIAS[m.astimezone(MADRID).weekday()].lower()} {hora_madrid(m)}"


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
    simulacion: ResumenSimulacion | None = None,
) -> str:
    """📈 El resumen de la semana (Fase 7): cómo voy en la liga y cómo les ha ido a
    las recomendaciones, se siguieran o no. `hoy` y `hace_una_semana` como los da
    `BaseDatos.foto_liga`; `evaluacion`, `logic.evaluacion.resumen`; `revisiones`,
    las de `core.recalibracion` (None si no se han podido hacer); `onces`, el de
    `logic.evaluacion_once.resumen_onces`; `simulacion`, el de
    `logic.simulacion.resumir`."""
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
        quienes = r.get("jugadores", r["total"])
        cuantos = f"{quienes} jugador{'es' if quienes != 1 else ''}"
        if r["total"] != quienes:  # el mismo, varios días
            cuantos += f" ({r['total']} avisos)"
        partes = [f"<b>{NOMBRES.get(tipo, e(tipo))}</b> {cuantos}"]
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
    lineas += _simulacion(simulacion)
    lineas += _onces(onces)
    lineas += _modelos(revisiones)
    return "\n".join(lineas)


def _con_signo(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}{corto(abs(round(x)))}"


def _simulacion(r: ResumenSimulacion | None) -> list[str]:
    """🔮 Qué habría pasado con las compras recomendadas que no se hicieron."""
    if r is None or r.sin_seguir is None:
        return []
    g = r.sin_seguir
    lineas = [
        "",
        _titulo("🔮", "¿Y SI LAS HUBIERAS HECHO?"),
        "<i>Compras recomendadas que no hiciste: valor a 7 días y puntos</i>",
        f"Bien {g.aciertos}/{g.n} · {_con_signo(g.real)} de media"
        f" (esperaba {_con_signo(g.esperado)})",
    ]
    if r.mejor is not None and r.mejor.beneficio_real(r.mejor.propuesta) > 0:
        lineas.append(f"👍 {_caso_simulado(r.mejor)}")
    if r.peor is not None and r.peor.beneficio_real(r.peor.propuesta) < 0:
        lineas.append(f"👎 {_caso_simulado(r.peor)}")
    return lineas


def _caso_simulado(c: CompraSimulada) -> str:
    return (
        f"<b>{e(c.nombre)}</b> ({dia_madrid(c.corte):%d/%m}):"
        f" {_con_signo(c.beneficio_real(c.propuesta))}"
    )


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


_ICONO_REVISION = {"al_dia": "✅", "faltan_datos": "⏳", **_ESTADOS_REVISION}
_NOMBRE_MODELO = {
    "M1-M2": "Si juega y cuántos puntos",
    "M3": "Cómo cambia el valor",
    "M5": "Si pujan los rivales",
    "Sesgos": "Si falla siempre hacia el mismo lado",
    "Datos": "Si llegan los datos para medir",
}


def _numeros_dentro(x: Any) -> int:
    """Cuántos números hay en unos pesos anidados (por franjas o grupos), que uno a uno
    no dicen nada en el móvil; 0 si es un valor suelto o una lista sencilla."""
    if isinstance(x, dict):
        return sum(_numeros_dentro(v) or 1 for v in x.values())
    if isinstance(x, list):
        return sum(_numeros_dentro(v) for v in x)
    return 0


def modelos(revisiones: list, propuesta: dict[str, dict], config: dict) -> str:
    """🧪 Cómo va cada modelo y, si hay propuesta, qué números cambiarían."""
    lineas = ["🧪 <b>MODELOS</b>"]
    for r in revisiones:
        nombre = _NOMBRE_MODELO.get(r.modelo, r.modelo)
        lineas.append(
            f"{_ICONO_REVISION[r.estado]} <b>{e(nombre)}</b> ({e(r.modelo)}): "
            f"{e(r.texto)}"
        )
    cambios = []
    for seccion, valores in propuesta.items():
        for clave, nuevo in valores.items():
            antes = config[seccion].get(clave)
            if n := _numeros_dentro(nuevo):
                cambios.append(f"<b>{e(clave)}</b>: {n} números nuevos")
            elif nuevo != antes:
                cambios.append(f"<b>{e(clave)}</b>: {e(str(antes))} → {e(str(nuevo))}")
    if cambios:
        lineas += ["", _plegable("🔢 Qué cambiaría", cambios)]
    elif any(r.estado == "revisar" for r in revisiones):
        lineas.append("<i>Lo marcado con ⚠️ hay que mirarlo a mano en el ordenador</i>")
    else:
        lineas.append("<i>Nada que cambiar por ahora</i>")
    return "\n".join(lineas)


def _patrimonio(foto: dict) -> int | None:
    if foto.get("valor_equipo") is None or foto.get("saldo") is None:
        return None
    return foto["valor_equipo"] + foto["saldo"]


def prueba() -> str:
    return (
        "🚨 <b>Alerta de prueba</b>\n"
        "Si te llega con sonido, las alertas urgentes funcionan."
    )


# --- Menú de Telegram (core/escucha.py) ---------------------------------------------


def menu(datos_de: datetime | None, pendiente: list[str] | None = None) -> str:
    """🏠 La cabecera del menú: qué hay y de cuándo son los datos. Con `pendiente`
    (lo que falta para que el bot esté listo), lo dice."""
    lineas = ["🏠 <b>MENÚ</b>"]
    if pendiente:
        lineas.append("🔒 Antes de nada, termina la configuración: pulsa ⚙️ Configurar")
    else:
        lineas.append("Elige qué quieres ver.")
    lineas.append("Solo leo: no toco nada en Mister.")
    if datos_de is not None:
        momento = datos_de.astimezone(MADRID)
        lineas.append(
            f"<i>Datos de la última recogida: {_DIAS[momento.weekday()].lower()} "
            f"{momento:%d/%m %H:%M}</i>"
        )
    return "\n".join(lineas)


def submenu(titulo: str, explicacion: str) -> str:
    """La cabecera de un submenú (📋 HOY, 🔎 CONSULTAR...)."""
    return f"<b>{titulo}</b>\n{explicacion}"


def configurar(pendiente: list[str]) -> str:
    """⚙️ Los primeros pasos: lo que falta para que el bot esté listo y lo que conviene
    revisar (las reglas de serie son las de una liga concreta)."""
    lineas = ["⚙️ <b>CONFIGURACIÓN</b>"]
    if pendiente:
        lineas += ["Falta:", *(f"▫️ {texto}" for texto in pendiente), ""]
    else:
        lineas += ["✅ Ya tengo los datos de tu liga: puedes usar el menú entero", ""]
    lineas += [
        "Revisa, porque los cálculos dependen de ello:",
        "📜 <b>Reglas</b>: que sean las de tu liga (dinero por punto, capitán, "
        "cláusulas, horas del mercado…)",
        "🎮 <b>Cómo juega</b>: tu estilo y el dinero que no quieres gastar",
        "🔔 <b>Avisos</b>: a qué hora quieres el informe y cuándo no hacer ruido",
        "",
        "<i>Después no hay que hacer nada: el informe llega solo cada día. Con /menu "
        "preguntas cuando quieras.</i>",
    ]
    return "\n".join(lineas)


def _con_porques(
    cabecera: str, filas: list[str], porques: list[str], vacio: str
) -> str:
    lineas = [cabecera, *(filas or [vacio])]
    if porques:
        lineas += ["", _plegable("🔎 Por qué", porques)]
    return "\n".join(lineas)


def mercado(resultado: ResultadoMotor, config: dict) -> str:
    """🛒 Todas las pujas que compensan (el informe solo enseña las primeras)."""
    if resultado.precio is None:
        return informe(resultado, config)
    sin_tope = {
        **config,
        "notificaciones": {**config["notificaciones"], "max_pujas": 10_000},
    }
    porques: list[str] = []
    filas = _fichajes(resultado, sin_tope, porques)
    filas = _saldo(resultado) + ([""] if filas else []) + filas
    texto = _con_porques(
        _titulo("🛒", "MERCADO"), filas, porques, "Nada en el mercado compensa hoy"
    )
    casi = _casi(resultado, config)
    if casi:
        texto += "\n" + _plegable("🤏 Casi compensan", casi)
    ofertas = _ofertas_rivales(resultado)
    if ofertas:
        texto += "\n" + _plegable("🤝 Ofertas que podrías hacer", ofertas)
    return texto


_MAX_CASI = 6


def _casi(resultado: ResultadoMotor, config: dict) -> list[str]:
    """Las que se quedan cerca de compensar o compensan pero no caben: si te gustan por
    otra cosa, aquí está hasta cuánto."""
    minimo = config["mercado"].get("casi", 1.0)
    cerca = [
        c
        for c in _valoradas(resultado).values()
        if c["precio_salida"] and _hasta(c) >= minimo * c["precio_salida"]
    ]
    cerca.sort(key=lambda c: -_hasta(c) / c["precio_salida"])
    return [
        f"<b>{_nombre(c['nombre'])}</b> <i>{c['posicion']}</i>: "
        f"{_no_compensa(c, resultado.fecha_corte)}"
        for c in cerca[:_MAX_CASI]
    ]


def _valoradas(resultado: ResultadoMotor) -> dict[int, dict]:
    """Las ofertas del mercado que se han valorado y no se recomiendan."""
    evaluadas = resultado.inputs.get("mercado") or {}
    return {c["jugador_id"]: c for c in evaluadas.get("valoradas", [])}


def _hasta(c: dict) -> int:
    """Lo máximo que merece la pena pagar por él, haya dinero o no."""
    return max(c["puja_maxima"], c.get("maximo_valor", 0))


def _no_compensa(c: dict, ahora: datetime) -> str:
    """Por qué no se puja por alguien del mercado, y hasta cuándo se puede."""
    maximo, salida = corto(_hasta(c)), corto(c["precio_salida"])
    if _hasta(c) <= 0:
        texto = f"no te aporta nada (sale por {salida})"
    elif _hasta(c) < c["precio_salida"]:
        texto = f"como mucho {maximo}, y sale por {salida}"
    else:
        texto = f"hasta {maximo} (sale por {salida}). {e(acortar(c['motivo']))}"
    return texto + _cierra(c.get("cierra"), ahora)


def recordatorio(
    resultado: ResultadoMotor, cierre: datetime, config: dict
) -> str | None:
    """⏰ Las pujas del informe que cierran en ese mercado, por si se han olvidado. None
    si no hay ninguna."""
    limite = cierre + timedelta(minutes=30)
    a_tiempo = [
        r
        for r in _de_tipo(resultado, "puja")
        if r.detalle.get("cierra")
        and datetime.fromisoformat(r.detalle["cierra"]) <= limite
    ]
    if not a_tiempo:
        return None
    filas = [
        f"<b>{corto(r.importe, exacto=True)}</b> ➜ {_nombre(r.detalle['nombre'])} "
        f"<i>{r.detalle['posicion']}</i>{_maximo(r)}"
        for r in a_tiempo[: config["notificaciones"]["max_pujas"]]
    ]
    cuando = cierre_corto(cierre, resultado.fecha_corte)
    return "\n".join(
        [f"⏰ <b>Cierra {cuando}</b> <i>(si no has pujado ya)</i>", *filas]
    )


def _once_con_bajas(m: dict) -> bool:
    return not m["huecos"] and not m["completo"]


def radar(resultado: ResultadoMotor) -> str:
    """📡 Cómo está cada rival para la próxima jornada y qué línea me falta."""
    r = resultado.inputs.get("radar")
    if not r:
        return "📡 Aún no hay datos de los rivales"
    lineas = [
        _titulo("📡", "RADAR"),
        "<i>Puntos de cada uno y lo que se espera de su mejor once en la próxima "
        "jornada</i>",
    ]
    mio = next((m for m in r["managers"] if m["es_yo"]), None)
    for n, m in enumerate(r["managers"], start=1):
        nombre = e(resultado.managers.get(m["manager_id"], "?"))
        nombre = f"<b>{nombre}</b>" if m["es_yo"] else nombre
        esperado = "sin jugadores"
        if m["ep"] is not None:
            esperado = f"{coma(m['ep'])} esperados"
            if m["huecos"]:
                esperado += " con huecos"
        fila = f"{n}. {nombre} {m['puntos'] or 0} · {esperado}"
        if _once_con_bajas(m):
            fila += " ⚠️"
        if m["jugadores"] < 14:
            fila += f" <i>(plantilla de {m['jugadores']})</i>"
        lineas.append(fila)
    if any(map(_once_con_bajas, r["managers"])):
        lineas.append("<i>⚠️ su once incluye a alguien que seguramente no juega</i>")
    lider = r["managers"][0]
    if mio is not None and mio is not lider:
        distancia = (lider["puntos"] or 0) - (mio["puntos"] or 0)
        if distancia > 0 and mio["ep"] is not None:
            cambio = mio["ep"] - (lider["ep"] or 0.0)
            que = "le recortarías" if cambio >= 0 else "perderías otros"
            lineas += [
                "",
                f"🏆 El líder te saca {distancia} pts: con estos onces "
                f"{que} {coma(abs(cambio))}"
                + (" (hoy no puede llenar el suyo)" if lider["huecos"] else ""),
            ]
    if r["linea_floja"]:
        nombres = {"POR": "portería", "DEF": "defensa", "MED": "medio", "DEL": "ataque"}
        lineas.append(
            f"🔧 Tu línea más floja: {nombres[r['linea_floja']]} "
            f"({coma(r['diferencia_linea'], signo=True)} pts por jugador frente a la "
            "media de los rivales)"
        )
    return "\n".join(lineas)


def veredicto(resultado: ResultadoMotor, jugador_id: int) -> str | None:
    """Qué haría el bot hoy con ese jugador, en una línea."""
    if resultado.precio is None:  # el motor no ha podido recomendar
        return None
    textos = {
        ("puja", "pujar"): lambda r: (
            f"✅ Puja {corto(r.importe, exacto=True)}{_maximo(r)}"
            + _cierra(r.detalle.get("cierra"), resultado.fecha_corte)
        ),
        ("clausula", "clausular"): lambda r: f"✅ Paga su cláusula: {corto(r.importe)}",
        ("clausula", "blindar"): lambda r: f"🚨 Blíndalo: cuesta {corto(r.importe)}",
        ("venta", "vender"): lambda r: f"🏷️ Véndelo <i>(~{corto(r.importe)})</i>",
        ("oferta_recibida", "aceptar"): lambda r: (
            f"✅ Acepta la oferta de {corto(r.importe)}"
        ),
        ("oferta_rival", "ofrecer"): lambda r: (
            f"🤝 Podrías ofrecer {corto(r.importe, exacto=True)}"
        ),
    }
    for r in _de_tipo(resultado, "saldo"):  # sus jugadores van dentro del plan
        if jugador_id in (r.detalle.get("plan") or {}).get("jugadores", ()):
            if r.detalle.get("urgente"):
                return "🚨 Véndelo: si no, empiezas la jornada en negativo"
            if r.accion == "vender_para_pujar":
                return "🏷️ Ponlo a la venta para pagar las pujas"
            return "🏷️ Véndelo si ganas todas tus pujas: te faltaría dinero"
    suyas = [r for r in resultado.recomendaciones if r.jugador_id == jugador_id]
    for r in suyas:
        texto = textos.get((r.tipo, r.accion))
        if texto is not None:
            motivo = _motivo(r)
            return texto(r) + (f". {e(acortar(motivo))}" if motivo else "")
    venta = next((r for r in suyas if r.tipo == "venta"), None)
    if venta is not None:
        motivo = _motivo(venta)
        if venta.detalle["ya_en_mercado"]:
            return "🏷️ Bien puesto a la venta" + (
                f". {e(acortar(motivo))}" if motivo else ""
            )
        return "🏷️ Ponlo a la venta" + (f". {e(acortar(motivo))}" if motivo else "")
    valorada = _valoradas(resultado).get(jugador_id)
    if valorada is not None:
        cabe = _hasta(valorada) >= valorada["precio_salida"]
        signo = "🤏" if cabe else "❌ No pujes:"
        return f"{signo} {_no_compensa(valorada, resultado.fecha_corte)}"
    if jugador_id in resultado.inputs.get("jugadores", {}):
        return "👍 Quédatelo"
    return None


def _cierra(cierra: str | None, ahora: datetime) -> str:
    cierre = cierre_corto(cierra, ahora)
    return f" · cierra {cierre}" if cierre else ""


def ventas_pendientes(resultado: ResultadoMotor) -> list[tuple[int, str, str]]:
    """(id, apellido, acción) de cada venta que aún no está en el mercado."""
    if resultado.precio is None:
        return []
    return [
        (r.jugador_id, (r.detalle["nombre"].split() or ["?"])[-1], r.accion)
        for r in _de_tipo(resultado, "venta")
        if not r.detalle["ya_en_mercado"]
    ]


def ventas(
    resultado: ResultadoMotor, calladas: Set[tuple[int, str]] = frozenset()
) -> str:
    """🏷️ Ventas, ofertas recibidas y lo que haya que vender por el saldo. Las
    `calladas` también: aquí se ha venido a mirar."""
    if resultado.precio is None:
        return "\n".join(f"• {e(a)}" for a in resultado.alertas)
    porques: list[str] = []
    urgentes = _venta_urgente(resultado, porques)
    filas = [f"🚨 {f}" for f in urgentes] + _ventas(resultado, porques)
    texto = _con_porques(
        _titulo("🏷️", "VENTAS"), filas, porques, "No hace falta vender a nadie"
    )
    if ventas_pendientes(resultado):
        texto += "\n<i>🔕 = que el informe no me lo repita en un tiempo</i>"
    mudas = _ventas_dichas(resultado, calladas)
    en_silencio = [n for jid, n, _ in ventas_pendientes(resultado) if jid in mudas]
    if en_silencio:
        texto += f"\n🔕 Sin repetir: {e(', '.join(en_silencio))}"
    return texto


def clausulas(resultado: ResultadoMotor, config: dict) -> str:
    """🛡️ Blindajes (mis cláusulas en riesgo) y clausulazos que compensan."""
    if resultado.precio is None:
        return "\n".join(f"• {e(a)}" for a in resultado.alertas)
    porques: list[str] = []
    blindajes = _blindajes(resultado, config, porques)
    clausulazos = _clausulazos(resultado, porques)
    filas = []
    if blindajes:
        filas += ["<b>Tus cláusulas</b>", *blindajes]
    if clausulazos:
        filas += [""] * bool(filas) + ["<b>Clausulazos</b>", *clausulazos]
    return _con_porques(
        _titulo("🛡️", "CLÁUSULAS"),
        filas,
        porques,
        "Nada que hacer: tus cláusulas están bien y no hay clausulazos que compensen",
    )


def once(resultado: ResultadoMotor) -> str:
    """🧩 El once y el capitán, con el once completo y las bajas a la vista."""
    if resultado.once is None:
        return "🧩 Aún no puedo recomendar un once (faltan datos de tu plantilla)"
    lineas = _once(resultado)[1:]  # sin la línea en blanco de separación
    lineas += _once_completo(resultado)
    bajas = _avisos_informe(resultado)
    if bajas:
        lineas += ["", _plegable(f"⚠️ Avisos ({len(bajas)})", bajas)]
    return "\n".join(lineas)


def ficha_jugador(
    f: dict, perfil: dict | None, ahora: datetime, que_hacer: str | None = None
) -> str:
    """🔎 Lo que se sabe de un jugador. `f`: `BaseDatos.ficha_jugador`; `perfil`: el
    del motor si es mío; `que_hacer`: su `veredicto`, lo primero."""
    lineas = [
        f"🔎 <b>{e(f['nombre'])}</b> · {e(f['posicion'])}"
        + (f" · {e(f['equipo'])}" if f.get("equipo") else "")
    ]
    if que_hacer:
        lineas.append(que_hacer)
    valores = dict(f["valores"])
    if valores:
        dia, hoy = max(valores.items())
        fila = f"💶 {corto(hoy)}"
        cambios = []
        for dias, texto in ((1, "ayer"), (7, "7 días")):
            antes = _valor_hace(valores, dia, dias)
            if antes:
                cambios.append(
                    f"{(hoy - antes) / antes:+.1%} {texto}".replace(".", ",")
                )
        if cambios:
            fila += f" ({' · '.join(cambios)})"
        lineas.append(fila)
    dueno = f["dueno"]
    if dueno is not None:
        de = "tuyo" if dueno["es_yo"] else f"de {e(dueno['nombre'])}"
        fila = f"👤 Es {de} · cláusula {corto(dueno['clausula'])}"
        if dueno["protegido_hasta"] > ahora:
            hasta = dueno["protegido_hasta"].astimezone(MADRID)
            fila += f" (protegida hasta el {hasta:%d/%m %H:%M})"
        lineas.append(fila)
    elif f["mercado"] is None:
        lineas.append("👤 Libre (no está en ninguna plantilla)")
    if f["mercado"] is not None:
        lineas.append(
            f"🛒 En el mercado: sale por {corto(f['mercado']['precio_salida'])}"
        )
    if f["puntos"]:
        # – no jugó; ? aún no se ha leído.
        racha = " · ".join(f"J{j} {'–' if p is None else p}" for j, p in f["puntos"])
        lineas.append(f"📊 {racha}")
    if perfil is not None:
        fila = (
            f"🔮 Próxima jornada: {coma(perfil['ep'])} pts esperados · "
            f"juega al {pct(perfil['p_juega'])}"
        )
        lineas.append(fila)
        if perfil.get("estado") in _BAJAS:
            lineas.append(_linea_baja(perfil))
        elif perfil.get("estado") == "duda" and perfil.get("vuelta"):
            lineas.append(f"🤕 {e(perfil['vuelta'])}")
    return "\n".join(lineas)


def _valor_hace(valores: dict, dia, dias: int) -> int | None:
    """El valor de hace `dias` días (o de uno o dos días antes, si ese falta)."""
    for margen in range(3):
        valor = valores.get(dia - timedelta(days=dias + margen))
        if valor:
            return valor
    return None


def estado_bot(
    ultima: dict | None,
    liga_ok: bool | None,
    epoca: datetime | None,
    siguiente: datetime | None,
    datos_de: datetime | None = None,
) -> str:
    """ℹ️ Cómo está el bot: última recogida, liga, época y próxima tarea."""
    lineas = ["ℹ️ <b>ESTADO DEL BOT</b>"]
    if ultima is None:
        lineas.append("Aún no ha recogido nada")
    else:
        fin = ultima["fin"].astimezone(MADRID)
        icono = "✅" if ultima["estado"] == "ok" else "⚠️"
        lineas.append(
            f"{icono} Última recogida: {e(ultima['tipo'])} del {fin:%d/%m %H:%M} "
            f"({e(ultima['estado'])})"
        )
        if ultima["estado"] == "error" and datos_de is not None:
            lineas.append(f"📅 Los datos que usa son del {_momento(datos_de)}")
    if liga_ok is not None:
        lineas.append(
            "✅ Liga: la de siempre" if liga_ok else "🚨 Liga: la sesión está en otra"
        )
    if epoca is not None:
        lineas.append(f"🔄 Época desde el {epoca.astimezone(MADRID):%d/%m/%Y}")
    if siguiente is not None:
        momento = siguiente.astimezone(MADRID)
        dia = _DIAS[momento.weekday()].lower()
        lineas.append(f"⏰ Próxima tarea: {dia} {momento:%d/%m %H:%M}")
    return "\n".join(lineas)
