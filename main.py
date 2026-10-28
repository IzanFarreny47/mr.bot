"""Línea de órdenes del bot: `python main.py backfill` (fichas y estadísticas por
jornada; se reanuda si se corta), `python main.py recoger` y `python main.py recomendar`
(motor de recomendaciones sobre lo ya guardado; no usa la red; con --telegram manda
el informe, la alineación y los avisos por Telegram) y
`python main.py vender <importe>` (plan de venta para llegar a un saldo) y
`python main.py rivales` (ficha de cada rival: sobreprecio, actividad y necesidades)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from dotenv import load_dotenv

from core.api_client import MisterClient, MisterError, TokenCaducado
from core.config import cargar_config
from core.database import BaseDatos
from core.notifier import Aviso, ErrorTelegram, Notifier
from core.paths import RAIZ, ruta_bd
from core.recogida import backfill, recoger
from logic import mensajes
from logic.features import cargar_datos, cargar_situacion
from logic.formato import coma, euros, mult, pct
from logic.recommender import ResultadoMotor, ejecutar_motor
from logic.rivals import ModeloRivales, construir_modelo
from logic.tipos import Recomendacion

MENSAJE_SIN_TOKEN = (
    "Falta MISTER_REFRESH_TOKEN: copia la cookie refresh-token de Mister en .env"
)
MENSAJE_SIN_TELEGRAM = (
    "Falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en .env "
    "(python scripts/configurar_telegram.py)"
)
MENSAJE_TOKEN_CADUCADO = (
    "La sesión de Mister ha caducado: copia otra vez la cookie refresh-token "
    "en MISTER_REFRESH_TOKEN (.env)"
)


def _crear_cliente(config: dict, token: str, comando: str) -> MisterClient:
    ajustes = dict(config["api"])
    if comando == "backfill":
        for clave in ("pausa_min_s", "pausa_max_s", "max_peticiones"):
            ajustes[clave] = config["backfill"][clave]
    return MisterClient(token, **ajustes)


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
        f"observadas en la liga · sobreprecio típico "
        f"{(modelo.liga_mediana - 1) * 100:+.0f} % (± {modelo.liga_sigma * 100:.0f} %) "
        f"· confianza {modelo.confianza * 100:.0f} %"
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
            f"  Compras en el histórico: {p.n_compras} · sobreprecio típico "
            f"{(p.mediana_ratio - 1) * 100:+.0f} % (± {p.sigma_log * 100:.0f} %) · "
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
    datos_ayer = cargar_datos(bd, ahora - timedelta(days=1))
    situacion = cargar_situacion(bd, ahora)
    resultado = ejecutar_motor(
        datos, datos_ayer, situacion, config, ahora, objetivo_venta
    )
    if guardar and resultado.recomendaciones:
        bd.guardar_recomendaciones(resultado.recomendaciones, ahora, resultado.inputs)
    return resultado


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


def enviar_telegram(
    resultado: ResultadoMotor, config: dict, bd: BaseDatos, notifier: Notifier
) -> None:
    """El informe en un solo mensaje, que ya incluye los avisos: suena (aunque sea de
    noche) si trae alguno urgente nuevo, y los deja anotados para no repetirlos."""
    avisos = mensajes.avisos(resultado)
    urgente = any(a.urgente and notifier.es_nuevo(bd, a) for a in avisos)
    try:
        notifier.enviar(mensajes.informe(resultado, config), urgente=urgente)
    except ErrorTelegram as e:
        if not e.enviados:
            raise
        # El principio del informe (lo urgente va arriba) ya ha llegado.
        _anotar(notifier, bd, avisos)
        raise
    _anotar(notifier, bd, avisos)


def _anotar(notifier: Notifier, bd: BaseDatos, avisos: list[Aviso]) -> None:
    for aviso in avisos:
        notifier.anotar(bd, aviso)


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


def _avisar_error(
    notifier: Notifier | None, bd: BaseDatos, orden: str, error: str | None
) -> None:
    """Avisa por Telegram si la orden ha fallado y olvida el aviso si ha ido bien.
    Un fallo al avisar (Telegram, la BD) no tapa el de la orden: solo se anota."""
    if notifier is None:
        return
    aviso = mensajes.error_bot(orden, error) if error else Aviso(f"error:{orden}")
    try:
        notifier.avisar(bd, aviso)
    except Exception as e:
        logging.getLogger(__name__).warning("No se pudo avisar del error: %s", e)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py", description=__doc__)
    parser.add_argument(
        "comando", choices=["backfill", "recoger", "recomendar", "vender", "rivales"]
    )
    parser.add_argument(
        "importe", nargs="?", type=int, help="saldo a conseguir (€), solo para vender"
    )
    parser.add_argument(
        "--telegram",
        action="store_true",
        help="recomendar: manda el informe por Telegram en vez de mostrarlo",
    )
    args = parser.parse_args(argv)
    if args.comando == "vender" and (args.importe is None or args.importe <= 0):
        parser.error("vender necesita un importe en euros, p. ej. vender 5000000")

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    load_dotenv(RAIZ / ".env")  # DATA_DIR y, para las demás órdenes, el token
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
    if args.comando == "vender":
        return _informe_sin_red(
            lambda config, bd, ahora: recomendar(
                config, bd, ahora, args.importe, guardar=False
            ),
            lambda resultado: texto_plan_venta(resultado, args.importe),
        )
    token = os.environ.get("MISTER_REFRESH_TOKEN")
    if not token:
        print(MENSAJE_SIN_TOKEN, file=sys.stderr)
        return 1

    config = cargar_config()
    notifier = Notifier.desde_entorno(config)
    cliente = _crear_cliente(config, token, args.comando)
    with BaseDatos(ruta_bd()) as bd:
        ejecucion = bd.iniciar_ejecucion(args.comando, datetime.now(UTC))
        estado, error, codigo = "error", None, 1
        try:
            resumen = (
                backfill(cliente, bd)
                if args.comando == "backfill"
                else recoger(cliente, bd, config)
            )
            estado = "ok" if resumen.completo else "incompleta"
            codigo = 0
        except TokenCaducado:
            error, codigo = MENSAJE_TOKEN_CADUCADO, 2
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
            _avisar_error(notifier, bd, args.comando, error)
        if codigo == 0:
            print(resumen)
        else:
            print(error, file=sys.stderr)
        return codigo


if __name__ == "__main__":
    sys.exit(main())
