"""Línea de órdenes del bot.

- `setup`: asistente de configuración (claves, Telegram y reglas de la liga).
- `backfill`: lo primero tras `setup`: el histórico de los jugadores (se reanuda si se
  corta) y, al acabar, una recogida de tu liga.
- `recoger`: la pasada diaria de datos.
- `recomendar`: motor sobre lo ya guardado (sin red); con --telegram manda el informe.
- `vender <importe>`: plan de venta para llegar a un saldo.
- `rivales`: ficha de cada rival (sobreprecio, actividad y necesidades).
- `liga [--cambiar]`: en qué liga está la sesión y si es la de los datos; con
  --cambiar, la de la sesión pasa a ser la del bot (a propósito).
- `reinicio [--deshacer]`: anota que la liga se ha reiniciado ahora (el bot lo
  detecta solo si bajan los puntos de todos); --deshacer quita el último.
- `copia`: copia de seguridad de la BD ahora (también se hace sola cada día).
- `evaluar`: resultado real de las recomendaciones de los últimos días (sin red).
- `calibrar`: backtesting de M1-M2 (juega, puntos), M3 (valor) y M5 (pujas rivales)
  con lo guardado y los parámetros que propone (sin red; cambiarlos es a mano).
- `informe`, `vigilar`, `prejornada`: una tarea programada, ya (recoge y avisa).
- `pendientes`: hace las tareas que toquen ahora (para el planificador del sistema).
- `servicio`: se queda corriendo y hace cada tarea a su hora.
- `escuchar`: el menú de Telegram (/menu y botones); se queda corriendo."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, load_dotenv

from core.api_client import MisterClient, MisterError, TokenCaducado
from core.candado import candado
from core.config import cargar_config
from core.database import BaseDatos
from core.epocas import avisar_epoca, deshacer_epoca
from core.evaluacion import DIAS_EVALUACION, evaluar_onces, evaluar_recomendaciones
from core.latido import latir
from core.liga import Estado, LigaDistinta, cambiar_liga
from core.liga import estado as estado_liga
from core.notifier import ErrorTelegram, Notifier
from core.paths import RAIZ, data_dir, ruta_bd
from core.recogida import ResumenBackfill, backfill, recoger
from core.scheduler import Tarea
from core.tareas import (
    MENSAJE_TOKEN_CADUCADO,
    ORDEN_LIGA,
    Entorno,
    Reintentar,
    cargar_reintentos,
    ejecutar,
    enviar_telegram,
    estado_recogida,
    guardar_reintentos,
    hacer_pendientes,
    jornadas_conocidas,
    recoger_a_mano,
    recomendar,
    servicio,
)
from core.tareas import avisar_error as _avisar_error
from core.tiempo import MADRID, dia_madrid
from logic.evaluacion import NOMBRES as NOMBRES_EVALUACION
from logic.evaluacion import resumen as resumen_evaluacion
from logic.evaluacion_once import resumen_onces
from logic.features import cargar_datos, cargar_situacion
from logic.formato import coma, euros, mult, pct
from logic.recommender import ResultadoMotor
from logic.rivals import ModeloRivales, construir_modelo
from logic.tipos import Recomendacion

MENSAJE_SIN_TOKEN = (
    "Falta MISTER_REFRESH_TOKEN, la cookie refresh-token de Mister: "
    "`python main.py setup` explica cómo copiarla"
)
MENSAJE_SIN_TELEGRAM = (
    "Falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en .env: `python main.py setup`"
)


def _crear_cliente(config: dict, token: str, comando: str) -> MisterClient:
    ajustes = dict(config["api"])
    if comando == "backfill":
        for clave in ("pausa_min_s", "pausa_max_s", "max_peticiones"):
            ajustes[clave] = config["backfill"][clave]
    return MisterClient(token, **ajustes)


MENSAJE_OCUPADO = (
    "El bot ya está recogiendo datos de la liga (sus tareas o el menú): no hace falta "
    "repetirlo ahora"
)
_TEXTO_BAJAR = {
    "backfill": "Bajando el histórico de los jugadores, despacio para no cargar a "
    "Mister (la primera vez, una media hora). Si se corta, vuelve a lanzarlo: sigue "
    "donde iba.",
    "recoger": "Recogiendo los datos de tu liga (unos minutos)...",
}


def texto_backfill(r: ResumenBackfill) -> str:
    texto = f"Histórico: {r.descargados} fichas bajadas"
    if r.estadisticas:
        texto += f" y {r.estadisticas} estadísticas de partidos"
    if r.completo:
        return texto + ". Completo."
    return (
        f"{texto}. Quedan {r.pendientes + r.estadisticas_pendientes}: vuelve a lanzar "
        "`python main.py backfill` para seguir."
    )


def _de_tipo(resultado: ResultadoMotor, *tipos: str) -> list[Recomendacion]:
    return [r for r in resultado.recomendaciones if r.tipo in tipos]


def _factores(r: Recomendacion, n: int | None = 3) -> list[str]:
    """Los `n` primeros factores de `r` (todos con `n=None`) como líneas del informe."""
    return [f"      · {f.descripcion}" for f in r.factores[:n]]


def texto_resultado(resultado: ResultadoMotor) -> str:
    """El resultado del motor en español legible."""
    lineas: list[str] = []
    if resultado.precio is not None:
        precio = resultado.precio
        lineas.append(f"Precio del punto: {euros(precio.euros_por_punto)}")
        lineas += [f"  - {f.descripcion}" for f in precio.factores]
    jugadores = resultado.inputs.get("jugadores", {})
    once = resultado.once
    if once is not None:
        jornada = resultado.inputs["jornada"]
        lineas += ["", f"Once recomendado para la jornada {jornada}: {once.formacion}"]
        for jid, posicion in zip(once.titulares, once.posiciones, strict=True):
            j = jugadores[jid]
            es_capitan = jid == once.capitan_id
            marca = f"  <- capitán {mult(once.multiplicador)}" if es_capitan else ""
            lineas.append(
                f"  {posicion}  {j['nombre']}: {coma(j['ep'])} pts esperados, "
                f"juega al {pct(j['p_juega'])}{marca}"
            )
        lineas.append(
            f"Total: {coma(once.ep_total)} pts esperados "
            f"({coma(once.ep_total - once.ep_sin_capitan)} por el capitán)"
        )
        for r in _de_tipo(resultado, "alineacion"):
            lineas += [f"  · {f.descripcion}" for f in r.factores]
            banquillo = r.detalle["banquillo"]
            if banquillo:
                nombres = ", ".join(jugadores[b]["nombre"] for b in banquillo)
                lineas.append(f"Banquillo: {nombres}")
        if resultado.alternativas:
            lineas += ["", "Alternativas:"]
            for alt in resultado.alternativas:
                capitan = jugadores[alt.capitan_id]["nombre"]
                lineas.append(
                    f"  {alt.formacion}, capitán {capitan} "
                    f"({mult(alt.multiplicador)}): {coma(alt.ep_total)} pts"
                )
    lineas += _texto_mercado(resultado)
    lineas += _texto_ventas(resultado)
    lineas += _texto_ofertas(resultado)
    lineas += _texto_clausulas(resultado)
    lineas += _texto_saldo(resultado)
    if resultado.alertas:
        lineas += ["", "Avisos:"] + [f"  ! {a}" for a in resultado.alertas]
    return "\n".join(lineas)


_MARCAS = {"clara": "🟢", "interesante": "🟡"}


def _texto_mercado(resultado: ResultadoMotor) -> list[str]:
    """Sección de pujas: las recomendadas (🟢/🟡) o "Hoy no pujes" con el motivo, y
    algunas ofertas cercanas (⚪) para contexto."""
    recs = _de_tipo(resultado, "puja", "mercado")
    if not recs:
        return []
    lineas = ["", "Mercado:"]
    for r in recs:
        d = r.detalle
        if r.tipo == "mercado":
            lineas.append(f"  Hoy no pujes: {d['motivo']}")
            continue
        rivales = ""
        if d.get("pujas_rivales_p50") is not None:
            rivales = (
                f" · rivales: p50 {euros(d['pujas_rivales_p50'])} / "
                f"p80 {euros(d['pujas_rivales_p80'])}"
            )
        lineas.append(
            f"  {_MARCAS[d['clasificacion']]} {d['nombre']} ({d['posicion']}) · "
            f"salida {euros(d['precio_salida'])} · puja sugerida {euros(r.importe)} "
            f"(máx. {euros(d['puja_maxima'])}) · gana al {pct(d['p_ganar'])} · "
            f"beneficio esperado {euros(round(r.score))} · {', '.join(d['tipos'])}"
            f"{rivales}"
        )
        mostrados = _factores(r)
        lineas += mostrados
        if d.get("texto_riesgo") and f"      · {d['texto_riesgo']}" not in mostrados:
            lineas.append(f"      · {d['texto_riesgo']}")
    contexto = resultado.inputs.get("mercado", {}).get("contexto", [])
    if contexto:
        lineas.append("  Otras ofertas (no merecen la pena hoy):")
        for o in contexto:
            lineas.append(
                f"  ⚪ {o['nombre']} ({o['posicion']}) · salida "
                f"{euros(o['precio_salida'])} · vale {euros(o['valor_justo'])} "
                f"para ti · {o['motivo']}"
            )
    return lineas


_ACCIONES_VENTA = {"vender": "Vender", "poner_en_mercado": "Poner en el mercado"}


def _texto_ventas(resultado: ResultadoMotor) -> list[str]:
    """Sección de ventas: vender y poner en el mercado, con sus factores."""
    if "ventas" not in resultado.inputs:
        return []
    recs = _de_tipo(resultado, "venta")
    lineas = ["", "Ventas:"]
    if not recs:
        return [*lineas, "  Nada que vender"]
    for r in recs:
        d = r.detalle
        ya = " · ya en el mercado" if d["ya_en_mercado"] else ""
        lineas.append(
            f"  {_ACCIONES_VENTA[r.accion]}: {d['nombre']} ({d['posicion']}) · "
            f"precio esperado {euros(r.importe)} · vale {euros(d['valor_justo'])} "
            f"para ti · ganancia {euros(round(r.score))}{ya}"
        )
        lineas += _factores(r)
        if d["cuando"]:
            lineas.append(f"      · {d['cuando']}")
    return lineas


_MARCAS_OFERTA = {"aceptar": "✅ Aceptar", "rechazar": "❌ Rechazar"}


def _texto_ofertas(resultado: ResultadoMotor) -> list[str]:
    """Secciones de ofertas: las recibidas (aceptar o rechazar, con el porqué) y las
    que se podrían hacer a los rivales. Solo recomiendan: las envía el usuario."""
    if "ofertas" not in resultado.inputs:
        return []
    recibidas = _de_tipo(resultado, "oferta_recibida")
    lineas = ["", "Ofertas recibidas:"]
    if not recibidas:
        lineas.append("  Ninguna pendiente")
    for r in recibidas:
        d = r.detalle
        extra = f" · cesión de {d['dias_cesion']} días" if d["dias_cesion"] else ""
        lineas.append(
            f"  {_MARCAS_OFERTA[r.accion]}: {d['nombre']} · ofrecen "
            f"{euros(r.importe)}{extra} · margen {euros(round(r.score))}"
        )
        lineas += _factores(r, None)
    hechas = _de_tipo(resultado, "oferta_rival")
    lineas += ["", "Ofertas que podrías hacer:"]
    if not hechas:
        lineas.append("  Ninguna que merezca la pena")
    for r in hechas:
        d = r.detalle
        lineas.append(
            f"  Ofrecer {euros(r.importe)} por {d['nombre']} ({d['posicion']}) · "
            f"beneficio esperado {euros(round(r.score))}"
        )
        lineas += _factores(r, None)
    return lineas


def _texto_clausulas(resultado: ResultadoMotor) -> list[str]:
    """Sección de cláusulas: blindajes y clausulazos recomendados (o por qué no hay).
    Solo recomienda: subir cláusulas y clausular lo hace el usuario."""
    datos = resultado.inputs.get("clausulas")
    if datos is None:
        return []
    recs = _de_tipo(resultado, "clausula")
    blindar = [r for r in recs if r.accion == "blindar"]
    clausular = [r for r in recs if r.accion == "clausular"]
    lineas = ["", "Cláusulas:"]
    for r in blindar:
        d = r.detalle
        lineas.append(
            f"  Blindar: {d['nombre']} · sube {d['pasos']} "
            f"{'paso' if d['pasos'] == 1 else 'pasos'} la cláusula "
            f"({euros(d['clausula_antes'])} → {euros(d['clausula_despues'])}) · "
            f"coste {euros(r.importe)} · riesgo de robo "
            f"{pct(d['riesgo'], 1)} en los próximos días"
        )
        lineas += _factores(r)
    if not blindar:
        motivo = datos["defensa"]["motivo"]
        lineas.append("  Nada que blindar" + (f" ({motivo})" if motivo else ""))
    for r in clausular:
        d = r.detalle
        lineas.append(
            f"  Clausular: {d['nombre']} (de {d['rival']}) · cláusula "
            f"{euros(r.importe)} · beneficio esperado {euros(round(r.score))}"
        )
        lineas += _factores(r)
    if not clausular:
        lineas.append("  Ningún clausulazo que merezca la pena")
    protegidos = datos["ataque"]["protegidos"]
    if protegidos:
        lineas.append("  Ahora protegidos, pero interesantes:")
        for p in protegidos:
            lineas.append(
                f"      · {p['nombre']} · cláusula {euros(p['clausula'])} · "
                f"{p['disponible_texto']}"
            )
    return lineas


def _texto_saldo(resultado: ResultadoMotor) -> list[str]:
    """Sección de saldo: actual, pujas recomendadas, proyectado y alertas."""
    saldo = resultado.inputs.get("saldo")
    if saldo is None:
        return []
    actual = (
        saldo["saldo_futuro"] if saldo["saldo_futuro"] is not None else saldo["saldo"]
    )
    lineas = [
        "",
        "Saldo:",
        f"  Saldo actual: {euros(actual) if actual is not None else 'desconocido'}",
        f"  Pujas recomendadas: {euros(saldo['pujas'])}",
    ]
    if saldo.get("ofertas_aceptadas"):
        lineas.append(
            f"  Ofertas recibidas que aceptarías: {euros(saldo['ofertas_aceptadas'])}"
        )
    if saldo.get("clausulas"):
        lineas.append(
            f"  Cláusulas recomendadas (clausulazos y blindajes): "
            f"{euros(saldo['clausulas'])}"
        )
    lineas.append(
        f"  Saldo proyectado al empezar la jornada: {euros(saldo['saldo_proyectado'])}"
    )
    lineas += [f"  ! {a}" for a in saldo["alertas"]]
    nombres = resultado.inputs.get("jugadores", {})
    for plan in saldo["plan"][:1]:
        if plan["jugadores"]:
            lineas.append(
                _linea_plan(
                    "Plan de venta",
                    plan["jugadores"],
                    plan["ingreso"],
                    plan["perdida_ep_h"],
                    nombres,
                )
            )
    return lineas


def _linea_plan(
    etiqueta: str, jugadores, ingreso: int, perdida_ep: float, nombres: dict
) -> str:
    """Una línea de plan de venta: a quién, cuánto ingresa y cuántos puntos cuesta."""
    quienes = ", ".join(nombres[j]["nombre"] for j in jugadores)
    return (
        f"  {etiqueta}: {quienes} · ingresas {euros(ingreso)} · "
        f"pierdes {coma(perdida_ep)} pts esperados"
    )


def texto_plan_venta(resultado: ResultadoMotor, objetivo: int) -> str:
    """Los planes de "vender para conseguir X" en español."""
    if not resultado.planes_venta:
        avisos = [f"  ! {a}" for a in resultado.alertas]
        cabecera = f"No se puede calcular el plan para {euros(objetivo)}"
        return "\n".join([cabecera, *avisos])
    nombres = resultado.inputs.get("jugadores", {})
    lineas = [f"Vender para conseguir {euros(objetivo)}:"]
    for i, plan in enumerate(resultado.planes_venta, start=1):
        if not plan.jugadores:
            lineas += [f"  {f.descripcion}" for f in plan.factores]
            continue
        etiqueta = "Plan recomendado" if i == 1 else f"Alternativa {i - 1}"
        lineas.append(
            _linea_plan(
                etiqueta, plan.jugadores, plan.ingreso, plan.perdida_ep_h, nombres
            )
        )
        lineas += [f"      · {f.descripcion}" for f in plan.factores]
    return "\n".join(lineas)


def texto_rivales(modelo: ModeloRivales) -> str:
    """Una ficha por rival activo: lo que se sabe de cómo puja y cómo está."""
    lineas = [
        f"Rivales ({len(modelo.perfiles)}): {modelo.n_subastas} compras al mercado "
        f"observadas en la liga · {modelo.liga_masa * 100:.0f} % a la salida; el "
        f"resto, {(modelo.liga_mediana - 1) * 100:+.0f} % "
        f"(± {modelo.liga_sigma * 100:.0f} %) · "
        f"confianza {modelo.confianza * 100:.0f} %"
    ]
    for rid, p in sorted(modelo.perfiles.items()):
        nombre = modelo.nombres.get(rid, f"manager {rid}")
        necesidades = " · ".join(
            f"{pos} {v * 100:.0f} %" for pos, v in p.necesidades.items()
        )
        if p.distancia_puntos is None:
            distancia = "desconocida"
        elif p.distancia_puntos == 0:
            distancia = "empatado contigo"
        elif p.distancia_puntos > 0:
            distancia = f"{p.distancia_puntos} pts por delante de ti"
        else:
            distancia = f"{-p.distancia_puntos} pts por detrás de ti"
        if p.saldo_flujo is None:
            saldo = "desconocido"
        else:
            saldo = (
                f"{'+' if p.saldo_flujo > 0 else ''}{euros(p.saldo_flujo)} desde el "
                "primer movimiento del feed (relativo: no conocemos su saldo inicial, "
                "poca fiabilidad)"
            )
        lineas += [
            "",
            f"{nombre} (confianza {p.confianza * 100:.0f} %)",
            f"  Compras en el histórico: {p.n_compras} · {p.masa * 100:.0f} % a la "
            f"salida; el resto, {(p.mediana_ratio - 1) * 100:+.0f} % "
            f"(± {p.sigma_log * 100:.0f} %) · "
            f"actividad {coma(p.compras_por_semana)} compras/semana",
            f"  Necesidades: {necesidades}",
            f"  Saldo por flujo: {saldo}",
            f"  Puntos: {distancia}",
        ]
        lineas += [f"  · {f}" for f in p.factores]
    return "\n".join(lineas)


def rivales(config: dict, bd: BaseDatos, ahora: datetime) -> ModeloRivales:
    """Modelo de los rivales con lo que hay en la BD (no usa la red ni guarda nada)."""
    datos = cargar_datos(bd, ahora)
    situacion = cargar_situacion(bd, ahora)
    return construir_modelo(datos, situacion, config, ahora)


def _copia(config: dict, bd: BaseDatos, ahora: datetime) -> Path:
    from core.copias import copia_ahora

    return copia_ahora(bd, config, ahora)


def _evaluar(config: dict, bd: BaseDatos, ahora: datetime) -> tuple[dict, list]:
    evaluar_recomendaciones(bd, ahora)
    desde = dia_madrid(ahora) - timedelta(days=DIAS_EVALUACION)
    return resumen_evaluacion(bd.resultados_desde(desde)), evaluar_onces(
        bd, config, ahora
    )


def texto_onces(evaluaciones: list) -> str:
    """El once del bot frente al mejor posible a toro pasado y a lo que hice yo."""
    if not evaluaciones:
        return (
            "Once: aún no hay jornadas que medir (hace falta el once recomendado "
            "antes de la jornada y las fichas releídas después)"
        )
    lineas = ["Once, con los puntos reales (bot · tú · mejor posible):"]
    for ev in evaluaciones:
        bot = "?" if ev.bot is None else coma(ev.bot)
        tu = "?" if ev.real is None else str(ev.real)
        capitan = (
            ""
            if ev.puntos_capitan_bot is None
            else f" · capitán del bot {coma(ev.puntos_capitan_bot)} pts"
            + (" (el mejor)" if ev.capitan_acertado else "")
        )
        lineas.append(f"  J{ev.jornada}: {bot} · {tu} · {coma(ev.mejor)}{capitan}")
    r = resumen_onces(evaluaciones)
    if r["perdidos_bot"] is not None:
        lineas.append(
            f"  El bot deja {coma(r['perdidos_bot'])} pts por jornada respecto al "
            "mejor posible"
        )
    return "\n".join(lineas)


def texto_evaluacion(resumen: dict) -> str:
    """Cómo les ha ido a las recomendaciones, se siguieran o no."""
    if not resumen:
        return "Aún no hay recomendaciones que evaluar"
    lineas = [f"Recomendaciones de los últimos {DIAS_EVALUACION} días:"]
    for tipo, r in resumen.items():
        lineas.append(f"\n{NOMBRES_EVALUACION.get(tipo, tipo)}: {r['total']}")
        if r["sabidas_si_seguidas"]:
            lineas.append(
                f"  Seguidas: {r['seguidas']} de {r['sabidas_si_seguidas']} "
                "que ya se pueden comprobar"
            )
        if r["delta_7d_medio"] is not None:
            lineas.append(
                f"  Valor a 7 días: {euros(r['delta_7d_medio'])} de media "
                f"({r['con_valor_7d']} con dato)"
            )
        if r["pujas_resueltas"]:
            lineas.append(
                f"  Habrían ganado: {r['ganarian']} de {r['pujas_resueltas']} "
                "(si nadie compró al jugador, cualquier puja ganaba)"
            )
    return "\n".join(lineas)


def _calibrar(config: dict, bd: BaseDatos, ahora: datetime) -> dict:
    from core import backtest_puntos, backtest_rivales, recalibracion
    from core.backtest_valor import calibrar, calibrar_sorpresa, panel

    datos = recalibracion.leer(bd, config, ahora)
    p = panel(datos.valores, config["features"]["dias_volatilidad"])
    return {
        "valor": calibrar(p, config),
        "sorpresa": calibrar_sorpresa(
            p, bd.puntos_hasta(ahora), bd.jornadas_todas(), config
        ),
        "rivales": backtest_rivales.calibrar(datos.resueltas, datos.modelo, config),
        "puntos": backtest_puntos.comparar_casos(datos.casos),
        "ajuste_puntos": (
            backtest_puntos.validar(datos.casos, config),
            backtest_puntos.ajustar(datos.casos),
        ),
    }


DIAS_SIMULAR = 90


def _simular(config: dict, bd: BaseDatos, ahora: datetime):
    from core.simulacion import simular
    from logic.simulacion import resumir

    return resumir(simular(bd, config, ahora, DIAS_SIMULAR))


def texto_simulacion(r) -> str:
    """«¿Y si lo hubiera comprado?» con todas las ofertas vistas (logic/simulacion)."""
    if not r.ofertas:
        return "Aún no hay ofertas con el valor a 7 días conocido"
    lineas = [
        f"¿Y si lo hubiera comprado? {r.ofertas} ofertas vistas de los últimos"
        f" {DIAS_SIMULAR} días, con los modelos de ahora.",
        "Ganancia a 7 días: valor + puntos que suma a tu once − lo pagado.",
        "",
    ]
    filas = [
        ("Te propuse y no hiciste", r.sin_seguir),
        ("Compensaban (claras)", r.grupos.get("clara")),
        ("Compensaban (interesantes)", r.grupos.get("interesante")),
        ("Descartadas (a precio de salida)", r.descartadas),
    ]
    lineas += [
        f"{nombre:34s} {g.n:4d} · salen bien {pct(g.aciertos / g.n)}"
        f" · real {euros(round(g.real))} de media · esperaba {euros(round(g.esperado))}"
        for nombre, g in filas
        if g is not None
    ]
    if r.ratio_dinero is not None:
        lineas += [
            "",
            f"Por cada euro de subida que esperaba en las que compensaban:"
            f" {coma(r.ratio_dinero, 2)}",
        ]
    if r.ratio_puntos is not None:
        lineas.append(f"Por cada punto que esperaba: {coma(r.ratio_puntos, 2)}")
    lineas.append(
        "(«Compensaban»: según los modelos de ahora y aunque no te llegara el dinero."
        " Las pujas que un rival habría superado no cuentan"
        + (
            f", ni {r.sin_medir} ofertas con sus jornadas aún por saber"
            if r.sin_medir
            else ""
        )
        + ". Los modelos se calibraron en parte con estas fechas)"
    )
    return "\n".join(lineas)


def _en_linea(pesos: dict[str, float]) -> str:
    return "{" + ", ".join(f"{k}: {v:.4f}" for k, v in pesos.items()) + "}"


def texto_calibracion(resultado: dict) -> str:
    """Backtesting de M3 por horizonte y los pesos propuestos, listos para pegar en
    `config.yaml` (solo si convencen: el cambio es a mano)."""

    def fila(nombre: str, m) -> str:
        if m is None:
            return f"  {nombre:28s} sin datos suficientes"
        return (
            f"  {nombre:28s} acierta la dirección el {pct(m.acierto_signo, 1)} · "
            f"error medio {coma(m.error_medio * 100, 2)} pp · R² {coma(m.r2, 3)}"
        )

    lineas = ["Backtesting de M3 (validación avanzando en el tiempo, mes a mes)"]
    propuesta = ["", "Pesos propuestos (tendencia_valor en config.yaml):"]
    for h, r in resultado["valor"].items():
        desde, hasta = r["desde"], r["hasta"]
        periodo = f"{desde:%d/%m/%Y} – {hasta:%d/%m/%Y}" if desde is not None else "—"
        lineas += [
            "",
            f"A {h} día{'s' if h > 1 else ''} ({periodo}):",
            fila("Pesos de la configuración", r["actuales"]),
            fila("Recalibrados cada mes", r["recalibrados"]),
            fila("Sin cambio (referencia)", r["sin_cambio"]),
        ]
        if r["pesos_nuevos"]:
            propuesta.append(f"  pesos_{h}d:")
            nuevos = r["pesos_nuevos"]
            if isinstance(nuevos, dict):
                propuesta += [f"    {k}: {v:.4f}" for k, v in nuevos.items()]
            else:  # uno por franja de `franjas_valor`
                propuesta += [f"    - {_en_linea(w)}" for w in nuevos]
    sorpresas = resultado.get("sorpresa") or []
    if sorpresas:
        lineas += [
            "",
            "Sorpresa de la jornada (€ por punto sobre lo esperado; error medio del"
            " valor en €, validado jornada a jornada):",
        ]
        lineas += [
            f"  A {c.horizonte} d, {c.dias} d después: {euros(round(c.eur_punto))}/pt"
            f" (de {euros(round(c.minimo))} a {euros(round(c.maximo))} según las"
            f" jornadas) · solo inercia {euros(round(c.error_sin))} · con sorpresa"
            f" {euros(round(c.error_con))} · con la config"
            f" {euros(round(c.error_config))}"
            for c in sorpresas
        ]
    for grupo, c in resultado["puntos"].items():
        if c is None:
            continue
        lineas += [
            "",
            f"M1 y M2, jornadas {grupo} ({c.casos} jugador-jornada; referencia: su"
            " media de la temporada):",
            f"  Puntos: error medio {coma(c.error_bot, 2)} (referencia"
            f" {coma(c.error_media, 2)}) · correlación {coma(c.correlacion_bot, 2)}"
            f" ({coma(c.correlacion_media, 2)}) · sesgo"
            f" {coma(c.sesgo_bot, 2, signo=True)}",
            f"  ¿Juega?: Brier {coma(c.brier_bot, 3)} (referencia"
            f" {coma(c.brier_frecuencia, 3)}; menos es mejor)",
        ]
        lineas += [
            f"    P(juega) {tramo:8s} {n:5d} casos · media {pct(p)} · jugó {pct(j)}"
            for tramo, n, p, j in c.calibracion
        ]
    validacion, nuevos = resultado.get("ajuste_puntos") or (None, None)
    if validacion is not None:
        v = validacion
        lineas += [
            "",
            f"M1 y M2 reajustados antes de cada jornada ({v.jornadas} jornadas,"
            f" {v.casos} casos) frente a la configuración:",
            f"  Puntos: error cuadrático {coma(v.ecm_actual, 3)} →"
            f" {coma(v.ecm_nuevo, 3)} · ¿juega?: Brier {coma(v.brier_actual, 4)} →"
            f" {coma(v.brier_nuevo, 4)}",
        ]
    if nuevos is not None:
        correccion = nuevos["disponibilidad"]["correccion"]
        previa = nuevos["puntos_esperados"]["previa_precio"]
        propuesta += [
            "",
            "Corrección de M1 (disponibilidad.correccion) y previa de M2"
            " (puntos_esperados.previa_precio):",
            *(f"  {k}: {_en_linea(w)}" for k, w in correccion.items()),
            f"  previa_precio: {_en_linea(previa)}",
        ]
    franjas = resultado["rivales"]
    if franjas:
        lineas += ["", "M5: ofertas del mercado compradas por algún rival, por franja:"]
        lineas += [
            f"  {f.nombre:8s} {f.ofertas:4d} ofertas · compradas {pct(f.compradas, 1)}"
            f" · el modelo dice {pct(f.predichas, 1)} · q_base"
            f" {coma(f.q_base_actual, 3)} → {coma(f.q_base_nuevo, 3)}"
            if f.ofertas
            else f"  {f.nombre:8s}    0 ofertas · q_base {coma(f.q_base_actual, 3)}"
            f" → {coma(f.q_base_nuevo, 3)} (la de la franja anterior)"
            for f in franjas
        ]
        propuesta += [
            "",
            "q_base propuesto (rivales en config.yaml; una franja sin ofertas repite"
            " la anterior):",
            f"  q_base: [{', '.join(f'{f.q_base_nuevo:.3f}' for f in franjas)}]",
        ]
    return "\n".join(lineas + propuesta)


def _informe_sin_red(
    calcular: Callable[[dict, BaseDatos, datetime], Any],
    formatear: Callable[[Any], str],
) -> int:
    """Órdenes que solo leen la BD: calculan con ella y escriben el informe."""
    with BaseDatos(ruta_bd()) as bd:
        resultado = calcular(cargar_config(), bd, datetime.now(UTC))
    # Una consola con otra codificación no debe tumbar el informe por una flecha.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    print(formatear(resultado))
    return 0


def _recomendar_telegram(config: dict, notifier: Notifier) -> int:
    with BaseDatos(ruta_bd()) as bd:
        error = None
        try:
            resultado = recomendar(config, bd, datetime.now(UTC))
            enviar_telegram(resultado, config, bd, notifier)
        except ErrorTelegram as e:
            print(e, file=sys.stderr)
            return 1
        except Exception as e:
            # Sin informe ni aviso, el usuario no se enteraría de que algo falla.
            error = f"{type(e).__name__}: {e}"
            raise
        finally:
            _avisar_error(notifier, bd, "recomendar", error)
    print("Informe enviado por Telegram")
    return 0


def _configurar_log(comando: str) -> None:
    """A la consola y a `DATA_DIR/logs/bot.log` (rotativo: 5 archivos de 1 MB). El menú,
    siempre en marcha, tiene el suyo (`menu.log`): Windows no deja renombrar un archivo
    que otro proceso tiene abierto, y los demás no podrían rotar el de todos. Los
    secretos nunca llegan al log: ni el cliente de Mister ni el notifier los
    escriben. Si ya hay dónde escribir (p. ej. pytest), no se toca nada."""
    if logging.getLogger().handlers:
        return
    carpeta = data_dir() / "logs"
    carpeta.mkdir(exist_ok=True)
    archivo = RotatingFileHandler(
        carpeta / ("menu.log" if comando == "escuchar" else "bot.log"),
        maxBytes=1_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), archivo],
    )


@contextmanager
def _entorno(token: str, notifier: Notifier) -> Iterator[Entorno]:
    """Config, BD y Notifier frescos para una vuelta de tareas programadas (el
    silencio se cambia desde ⚙️ Ajustes con el servicio en marcha)."""
    config = cargar_config()
    notifier = Notifier.desde_entorno(config) or notifier
    with BaseDatos(ruta_bd()) as bd:
        yield Entorno(
            config, bd, notifier, lambda: _crear_cliente(config, token, "tareas")
        )


def _tarea_ahora(tipo: str, bd: BaseDatos, ahora: datetime) -> Tarea | None:
    """La tarea `tipo` para hacerla ya, a mano (sin marcarla como hecha). Su momento
    es de ayer: el informe no espera a que Mister actualice los valores."""
    jornada_id = None
    if tipo.startswith("prejornada"):
        # La siguiente en empezar (no la de id más bajo: un aplazado la desordena).
        futuras = [
            (inicio, j) for j, inicio in jornadas_conocidas(bd) if inicio > ahora
        ]
        if not futuras:
            return None
        jornada_id = min(futuras)[1]
    ayer = ahora - timedelta(days=1)
    return Tarea(f"manual:{tipo}", tipo, ayer, ahora + timedelta(days=1), jornada_id)


def _tareas(comando: str, token: str, notifier: Notifier) -> int:
    """`informe`, `vigilar` y `prejornada` (una tarea, ya), `pendientes` (lo que toque
    ahora) y `servicio` (se queda corriendo)."""
    candado_ruta = data_dir() / "tareas.lock"
    if comando == "servicio":
        print("Servicio en marcha (Ctrl+C para pararlo). Log: DATA_DIR/logs/bot.log")
        try:
            servicio(lambda: _entorno(_token_actual() or token, notifier), candado_ruta)
        except KeyboardInterrupt:
            print("Servicio parado")
        return 0
    with _entorno(token, notifier) as e, candado(candado_ruta) as mio:
        if not mio:
            # Para `pendientes` no es un fallo: el servicio u otra vuelta ya se ocupa.
            print("Otro proceso del bot está haciendo las tareas", file=sys.stderr)
            return 0 if comando == "pendientes" else 1
        if comando == "pendientes":
            ruta_reintentos = data_dir() / "reintentos.json"
            no_antes = cargar_reintentos(ruta_reintentos)
            hechas = hacer_pendientes(e, no_antes)
            guardar_reintentos(ruta_reintentos, no_antes)
            latir(e.notifier)
            for tarea, estado in hechas:
                print(f"{tarea.clave}: {estado}")
            if not hechas:
                print("Nada pendiente")
            return 0
        tarea = _tarea_ahora(comando, e.bd, e.ahora())
        if tarea is None:
            print("No hay ninguna jornada próxima en la BD", file=sys.stderr)
            return 1
        try:
            print(f"{comando}: {ejecutar(tarea, e)}")
        except Reintentar as r:
            print(f"{comando}: no se ha podido ({r})", file=sys.stderr)
            return 1
        return 0


_TEXTO_LIGA = {
    Estado.MISMA: "La sesión está en la liga del bot (fijada el {desde}). Todo bien.",
    Estado.SIN_FIJAR: "Aún no hay liga fijada: se fijará la de la sesión al recoger.",
    Estado.OTRA: (
        "La sesión está en OTRA liga, no en la del bot (fijada el {desde}): la "
        "recogida está parada. Vuelve a tu liga en la web de Mister o, si el cambio "
        "es a propósito, python main.py liga --cambiar"
    ),
    Estado.SIN_FIJAR_OTRA: (
        "Aún no hay liga fijada y la sesión está en OTRA liga que la de los datos "
        "guardados: la recogida se parará. Vuelve a tu liga en la web de Mister o, "
        "si es a propósito, python main.py liga --cambiar"
    ),
}
_TEXTO_CAMBIADA = {
    Estado.MISMA: "La sesión ya estaba en la liga del bot: no se ha cambiado nada.",
    Estado.SIN_FIJAR: "Hecho: la liga de la sesión queda fijada como la del bot.",
    Estado.OTRA: (
        "Hecho: la liga de la sesión es ahora la del bot. Los datos que ya había "
        "son de la anterior y se quedan en la BD; para vigilar otra liga sin "
        "mezclarlos, lo normal es otra carpeta de datos (DATA_DIR)."
    ),
}
_TEXTO_CAMBIADA[Estado.SIN_FIJAR_OTRA] = _TEXTO_CAMBIADA[Estado.OTRA]


def texto_liga(actual: Estado, guardada: dict | None, cambiar: bool) -> str:
    """`actual`: el estado antes de cambiar nada; `guardada`: la liga fijada."""
    if cambiar:
        return _TEXTO_CAMBIADA[actual]
    desde = guardada["desde"].astimezone(MADRID) if guardada else None
    return _TEXTO_LIGA[actual].format(desde=desde and desde.strftime("%d/%m/%Y"))


def _liga(cliente: MisterClient, cambiar: bool) -> int:
    with BaseDatos(ruta_bd()) as bd:
        guardada = bd.liga()
        if cambiar:
            actual = cambiar_liga(cliente, bd, datetime.now(UTC))
        else:
            actual = estado_liga(cliente, bd)
    print(texto_liga(actual, guardada, cambiar))
    return 0


def _reinicio(bd: BaseDatos, ahora: datetime, config: dict, deshacer: bool) -> str:
    if deshacer:
        quitada = deshacer_epoca(bd, ahora, config)
        if quitada is None:
            return "No hay ningún reinicio anotado."
        dia = quitada.astimezone(MADRID).strftime("%d/%m/%Y %H:%M")
        return f"Quitado el reinicio del {dia}: vuelve a contar como la misma época."
    bd.anotar_epoca(ahora, "manual", ahora)
    return (
        "Reinicio anotado: empieza una época nueva desde ahora (no se borra nada). "
        "Para quitarlo: python main.py reinicio --deshacer"
    )


def _token_actual() -> str | None:
    """El del `.env`, leído cada vez: el servicio y el menú no se reinician al cambiar
    la cookie."""
    return dotenv_values(RAIZ / ".env").get("MISTER_REFRESH_TOKEN")


def _escuchar() -> int:
    """El menú de Telegram: el token de Mister solo hace falta para recoger ahora."""
    from core.escucha import Escucha

    def proponer(*datos):
        # Al pulsar 🧪 Modelos, no al arrancar: trae pandas (50 MB) y este proceso está
        # siempre en marcha.
        from core.recalibracion import proponer as proponer_modelos

        return proponer_modelos(*datos)

    config = cargar_config()
    notifier = Notifier.desde_entorno(config)
    if notifier is None:
        print(MENSAJE_SIN_TELEGRAM, file=sys.stderr)
        return 1
    candado_ruta = data_dir() / "tareas.lock"

    def recoger_ya() -> str:
        token = _token_actual()
        if not token:
            return "Falta MISTER_REFRESH_TOKEN en el .env del bot"
        with _entorno(token, notifier) as e:
            return recoger_a_mano(e, candado_ruta)

    escucha = Escucha(
        notifier,
        lambda: BaseDatos(ruta_bd()),
        config,
        recomendar,
        texto_plan_venta,
        recargar=cargar_config,
        recoger=recoger_ya,
        proponer=proponer,
    )
    logging.getLogger(__name__).info("Menú de Telegram: escuchando")
    # systemd lo para con SIGTERM: como Ctrl+C, para salir sin una traza.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        escucha.bucle()
    except KeyboardInterrupt:
        pass
    return 0


ORDENES_TAREAS = ("informe", "vigilar", "prejornada", "pendientes", "servicio")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py", description=__doc__)
    parser.add_argument(
        "comando",
        choices=[
            "backfill",
            "recoger",
            "recomendar",
            "vender",
            "rivales",
            "evaluar",
            "simular",
            "calibrar",
            "copia",
            "liga",
            "reinicio",
            "escuchar",
            *ORDENES_TAREAS,
            "setup",
        ],
    )
    parser.add_argument(
        "importe", nargs="?", type=int, help="saldo a conseguir (€), solo para vender"
    )
    parser.add_argument(
        "--telegram",
        action="store_true",
        help="recomendar: manda el informe por Telegram en vez de mostrarlo",
    )
    parser.add_argument(
        "--cambiar",
        action="store_true",
        help="liga: la liga en que está ahora la sesión pasa a ser la del bot",
    )
    parser.add_argument(
        "--deshacer",
        action="store_true",
        help="reinicio: quita el último reinicio anotado (no lo era)",
    )
    args = parser.parse_args(argv)
    if args.cambiar and args.comando != "liga":
        parser.error("--cambiar solo sirve con liga")
    if args.deshacer and args.comando != "reinicio":
        parser.error("--deshacer solo sirve con reinicio")
    if args.comando == "vender" and (args.importe is None or args.importe <= 0):
        parser.error("vender necesita un importe en euros, p. ej. vender 5000000")
    if args.comando == "setup":
        from core.setup import asistente

        return asistente()

    load_dotenv(RAIZ / ".env")  # DATA_DIR y, para las demás órdenes, el token
    _configurar_log(args.comando)
    if args.telegram:
        if args.comando != "recomendar":
            parser.error("--telegram solo sirve con recomendar")
        config = cargar_config()
        notifier = Notifier.desde_entorno(config)
        if notifier is None:
            print(MENSAJE_SIN_TELEGRAM, file=sys.stderr)
            return 1
        return _recomendar_telegram(config, notifier)
    if args.comando == "recomendar":
        return _informe_sin_red(recomendar, texto_resultado)
    if args.comando == "rivales":
        return _informe_sin_red(rivales, texto_rivales)
    if args.comando == "evaluar":
        return _informe_sin_red(
            _evaluar,
            lambda r: texto_evaluacion(r[0]) + "\n\n" + texto_onces(r[1]),
        )
    if args.comando == "reinicio":
        return _informe_sin_red(
            lambda config, bd, ahora: _reinicio(bd, ahora, config, args.deshacer),
            lambda texto: texto,
        )
    if args.comando == "copia":
        return _informe_sin_red(_copia, lambda ruta: f"Copia hecha: {ruta}")
    if args.comando == "simular":
        return _informe_sin_red(_simular, texto_simulacion)
    if args.comando == "calibrar":
        return _informe_sin_red(_calibrar, texto_calibracion)
    if args.comando == "vender":
        return _informe_sin_red(
            lambda config, bd, ahora: recomendar(
                config, bd, ahora, args.importe, guardar=False
            ),
            lambda resultado: texto_plan_venta(resultado, args.importe),
        )
    if args.comando == "escuchar":
        return _escuchar()
    token = os.environ.get("MISTER_REFRESH_TOKEN")
    if not token:
        print(MENSAJE_SIN_TOKEN, file=sys.stderr)
        return 1

    config = cargar_config()
    notifier = Notifier.desde_entorno(config)
    if args.comando in ORDENES_TAREAS:
        if notifier is None:
            print(MENSAJE_SIN_TELEGRAM, file=sys.stderr)
            return 1
        return _tareas(args.comando, token, notifier)
    cliente = _crear_cliente(config, token, args.comando)
    if args.comando == "liga":
        try:
            return _liga(cliente, args.cambiar)
        except TokenCaducado:
            print(MENSAJE_TOKEN_CADUCADO, file=sys.stderr)
            return 2
        except MisterError as e:
            print(f"{type(e).__name__}: {e}", file=sys.stderr)
            return 1
    if args.comando == "backfill":
        # Sin el candado de las tareas: puede durar horas y dejaría sin informe.
        codigo = _bajar("backfill", cliente, config, notifier)
        if codigo != 0:
            return codigo
        # El histórico no trae nada de la liga: sin esto no hay qué recomendar.
        cliente = _crear_cliente(config, token, "recoger")
    with candado(data_dir() / "tareas.lock") as mio:
        if not mio:
            print(MENSAJE_OCUPADO, file=sys.stderr)
            return 1
        return _bajar("recoger", cliente, config, notifier)


def _bajar(
    comando: str, cliente: MisterClient, config: dict, notifier: Notifier | None
) -> int:
    """`backfill` o `recoger`, con su fila en `ejecuciones` y su aviso si falla."""
    print(_TEXTO_BAJAR[comando], flush=True)
    with BaseDatos(ruta_bd()) as bd:
        ejecucion = bd.iniciar_ejecucion(comando, datetime.now(UTC))
        estado, error, codigo = "error", None, 1
        try:
            if comando == "backfill":
                resumen = backfill(
                    cliente, bd, con_estadisticas=config["backfill"]["estadisticas"]
                )
                estado = "ok" if resumen.completo else "incompleta"
                texto = texto_backfill(resumen)
            else:
                empezo = datetime.now(UTC)
                resumen = recoger(cliente, bd, config)
                estado = estado_recogida(resumen, datetime.now(UTC) - empezo)
                texto = str(resumen)
            codigo = 0
        except TokenCaducado:
            error, codigo = MENSAJE_TOKEN_CADUCADO, 2
        except LigaDistinta as e:
            # El mismo aviso que el de las tareas: uno solo, se olvide desde donde
            # se olvide.
            # En `ejecuciones`, con el tipo delante como en las tareas: el menú lo
            # busca así para saber si la liga está bien.
            error, codigo = f"{type(e).__name__}: {e}", 3
            _avisar_error(notifier, bd, ORDEN_LIGA, str(e), firma=e.sesion)
        except MisterError as e:
            error = f"{type(e).__name__}: {e}"
        except BaseException as e:
            # Fallo propio (BD, código...) o Ctrl+C: se deja constancia y se propaga.
            error = f"{type(e).__name__}: {e}"
            if not isinstance(e, Exception):
                notifier = None  # Ctrl+C lo ha pedido el usuario: no es un error
            raise
        finally:
            bd.terminar_ejecucion(
                ejecucion, datetime.now(UTC), estado, cliente.peticiones, error
            )
            if codigo != 3:
                _avisar_error(notifier, bd, comando, error)
            if codigo == 0:
                _avisar_error(notifier, bd, ORDEN_LIGA, None)
            avisar_epoca(notifier, bd, datetime.now(UTC), config)
        if codigo == 0:
            print(texto)
        else:
            print(error, file=sys.stderr)
        return codigo


if __name__ == "__main__":
    sys.exit(main())
