"""Línea de órdenes del bot: `python main.py backfill` (fichas y estadísticas por
jornada; se reanuda si se corta), `python main.py recoger` y `python main.py recomendar`
(motor de recomendaciones sobre lo ya guardado; no usa la red)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, datetime, timedelta

from dotenv import load_dotenv

from core.api_client import MisterClient, MisterError, TokenCaducado
from core.config import cargar_config
from core.database import BaseDatos
from core.paths import RAIZ, ruta_bd
from core.recogida import backfill, recoger
from logic.features import cargar_datos, cargar_situacion
from logic.recommender import ResultadoMotor, ejecutar_motor

MENSAJE_SIN_TOKEN = (
    "Falta MISTER_REFRESH_TOKEN: copia la cookie refresh-token de Mister en .env"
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


def _euros(x: int) -> str:
    return f"{x:,}".replace(",", ".") + " €"


def _coma(x: float, decimales: int = 1) -> str:
    return f"{x:.{decimales}f}".replace(".", ",")


def texto_resultado(resultado: ResultadoMotor) -> str:
    """El resultado del motor en español legible."""
    lineas: list[str] = []
    if resultado.precio is not None:
        precio = resultado.precio
        lineas.append(f"Precio del punto: {_euros(precio.euros_por_punto)}")
        lineas += [f"  - {f.descripcion}" for f in precio.factores]
    jugadores = resultado.inputs.get("jugadores", {})
    once = resultado.once
    if once is not None:
        jornada = resultado.inputs["jornada"]
        lineas += ["", f"Once recomendado para la jornada {jornada}: {once.formacion}"]
        for jid, posicion in zip(once.titulares, once.posiciones, strict=True):
            j = jugadores[jid]
            es_capitan = jid == once.capitan_id
            marca = f"  <- capitán {_x(once.multiplicador)}" if es_capitan else ""
            lineas.append(
                f"  {posicion}  {j['nombre']}: {_coma(j['ep'])} pts esperados, "
                f"juega al {j['p_juega'] * 100:.0f} %{marca}"
            )
        lineas.append(
            f"Total: {_coma(once.ep_total)} pts esperados "
            f"({_coma(once.ep_total - once.ep_sin_capitan)} por el capitán)"
        )
        for r in (r for r in resultado.recomendaciones if r.tipo == "alineacion"):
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
                    f"  {alt.formacion}, capitán {capitan} ({_x(alt.multiplicador)}): "
                    f"{_coma(alt.ep_total)} pts"
                )
    lineas += _texto_mercado(resultado)
    if resultado.alertas:
        lineas += ["", "Avisos:"] + [f"  ! {a}" for a in resultado.alertas]
    return "\n".join(lineas)


_MARCAS = {"clara": "🟢", "interesante": "🟡"}


def _texto_mercado(resultado: ResultadoMotor) -> list[str]:
    """Sección de pujas: las recomendadas (🟢/🟡) o "Hoy no pujes" con el motivo, y
    algunas ofertas cercanas (⚪) para contexto."""
    recs = [r for r in resultado.recomendaciones if r.tipo in ("puja", "mercado")]
    if not recs:
        return []
    lineas = ["", "Mercado:"]
    for r in recs:
        d = r.detalle
        if r.tipo == "mercado":
            lineas.append(f"  Hoy no pujes: {d['motivo']}")
            continue
        lineas.append(
            f"  {_MARCAS[d['clasificacion']]} {d['nombre']} ({d['posicion']}) · "
            f"salida {_euros(d['precio_salida'])} · puja sugerida {_euros(r.importe)} "
            f"(máx. {_euros(d['puja_maxima'])}) · gana al {d['p_ganar'] * 100:.0f} % · "
            f"beneficio esperado {_euros(round(r.score))} · {', '.join(d['tipos'])}"
        )
        lineas += [f"      · {f.descripcion}" for f in r.factores[:3]]
    contexto = resultado.inputs.get("mercado", {}).get("contexto", [])
    if contexto:
        lineas.append("  Otras ofertas (no merecen la pena hoy):")
        for o in contexto:
            lineas.append(
                f"  ⚪ {o['nombre']} ({o['posicion']}) · salida "
                f"{_euros(o['precio_salida'])} · vale {_euros(o['valor_justo'])} "
                f"para ti · {o['motivo']}"
            )
    return lineas


def _x(multiplicador: float) -> str:
    return "x" + f"{multiplicador:g}".replace(".", ",")


def recomendar(config: dict, bd: BaseDatos, ahora: datetime) -> ResultadoMotor:
    """Calcula las recomendaciones con lo que hay en la BD y las guarda."""
    datos = cargar_datos(bd, ahora)
    datos_ayer = cargar_datos(bd, ahora - timedelta(days=1))
    situacion = cargar_situacion(bd, ahora)
    resultado = ejecutar_motor(datos, datos_ayer, situacion, config, ahora)
    if resultado.recomendaciones:
        bd.guardar_recomendaciones(resultado.recomendaciones, ahora, resultado.inputs)
    return resultado


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="main.py", description=__doc__)
    parser.add_argument("comando", choices=["backfill", "recoger", "recomendar"])
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    load_dotenv(RAIZ / ".env")  # DATA_DIR y, para las demás órdenes, el token
    if args.comando == "recomendar":
        with BaseDatos(ruta_bd()) as bd:
            resultado = recomendar(cargar_config(), bd, datetime.now(UTC))
        # Una consola con otra codificación no debe tumbar el informe por una flecha.
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        print(texto_resultado(resultado))
        return 0
    token = os.environ.get("MISTER_REFRESH_TOKEN")
    if not token:
        print(MENSAJE_SIN_TOKEN, file=sys.stderr)
        return 1

    config = cargar_config()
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
            raise
        finally:
            bd.terminar_ejecucion(
                ejecucion, datetime.now(UTC), estado, cliente.peticiones, error
            )
        if codigo == 0:
            print(resumen)
        else:
            print(error, file=sys.stderr)
        return codigo


if __name__ == "__main__":
    sys.exit(main())
