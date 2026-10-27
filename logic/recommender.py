"""Recomendador: encadena variables, modelos, valoración, decisiones y guardarraíles.

Paso 4a: precio del punto y alineación (D3). Paso 4b: pujas en el mercado (D1).
Paso 5: ventas (D2) y saldo (D6). Paso 6: rivales (M5) y competencia en las pujas.
Paso 7: ofertas directas (D5), cuyas aceptaciones cuentan como ingreso en D6, riesgo
(M4) y cláusulas (D4), cuyo gasto cuenta en D6.
Pura: la BD se lee antes (`cargar_datos`, `cargar_situacion`) y la fecha se pasa
como argumento.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from core.tiempo import dia_madrid
from logic import availability, expected_points, market_trend, risk
from logic.clausulas import (
    preparar_defensa,
    recomendar_clausulas,
    riesgos_clausula,
)
from logic.compras import recomendar_compras
from logic.features import DatosMotor, Features, Situacion, calcular_features
from logic.ofertas import evaluar_ofertas
from logic.optimizer import (
    Once,
    cambia_multiplicador,
    mejores_onces,
    multiplicador_capitan,
    valor_inicio_estimado,
)
from logic.rivals import construir_modelo, resumen_modelo
from logic.rules import datos_frescos, validar_once
from logic.saldo import gestionar_saldo
from logic.tipos import Factor, Recomendacion, principales
from logic.valuation import (
    PerfilJugador,
    PrecioPunto,
    cache_onces,
    candidatos_jornada,
    millones,
    perfil_jugador,
    precio_punto,
)
from logic.ventas import PlanVenta, Senales, evaluar_ventas, vender_para

_SEGUNDOS_HORA = 3600


@dataclass(frozen=True, slots=True)
class ResultadoMotor:
    fecha_corte: datetime
    precio: PrecioPunto | None
    once: Once | None
    alternativas: tuple[Once, ...]
    alertas: tuple[str, ...]
    recomendaciones: tuple[Recomendacion, ...]
    # Lo esencial usado para decidir, listo para guardar (JSON) y para mostrar.
    inputs: dict
    planes_venta: tuple[PlanVenta, ...] = ()  # solo si se pidió "vender para X"


def _x(multiplicador: float) -> str:
    return "x" + f"{multiplicador:g}".replace(".", ",")


def _pts(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def _sin_recomendar(
    fecha_corte: datetime, alerta: str, inputs: dict | None = None
) -> ResultadoMotor:
    return ResultadoMotor(fecha_corte, None, None, (), (alerta,), (), inputs or {})


def _alertas_multiplicador(
    once: Once,
    perfiles: dict[int, PerfilJugador],
    nombres: dict[int, str],
    config: dict,
) -> list[str]:
    alertas = []
    for jid in once.titulares:
        p = perfiles[jid]
        if not cambia_multiplicador(p.valor, p.valor_inicio, config):
            continue
        antes = multiplicador_capitan(p.valor, config)
        despues = multiplicador_capitan(p.valor_inicio, config)
        rol = "capitán" if jid == once.capitan_id else "como capitán"
        alertas.append(
            f"{nombres[jid]} ({millones(p.valor)}) valdrá unos "
            f"{millones(p.valor_inicio)} al empezar la jornada: pasa de "
            f"{_x(antes)} a {_x(despues)} {rol}"
        )
    return alertas


def _recomendacion_once(
    once: Once,
    alternativas: tuple[Once, ...],
    perfiles: dict[int, PerfilJugador],
    nombres: dict[int, str],
    confianzas: dict[int, float],
    mis_ids: tuple[int, ...],
) -> Recomendacion:
    capitan = perfiles[once.capitan_id]
    extra = once.ep_total - once.ep_sin_capitan
    nombre = nombres[once.capitan_id]
    factores = [
        Factor(
            f"Capitán {nombre}: {_x(once.multiplicador)} (vale "
            f"{millones(capitan.valor_inicio)}) con {_pts(capitan.eps[0])} pts "
            f"esperados → +{_pts(extra)}",
            extra,
        ),
    ]
    if alternativas:
        ventaja = once.ep_total - alternativas[0].ep_total
        factores.append(
            Factor(
                f"{ventaja:+.1f} pts sobre la mejor alternativa "
                f"({alternativas[0].formacion})".replace(".", ","),
                ventaja,
            )
        )
    if not once.completo:
        factores.append(
            Factor(
                "Hay titulares con poca probabilidad de jugar (plantilla corta)", 0.0
            )
        )
    titulares = set(once.titulares)
    return Recomendacion(
        tipo="alineacion",
        accion=f"Alinear {once.formacion}, capitán {nombre} ({_x(once.multiplicador)})",
        jugador_id=once.capitan_id,
        importe=None,
        score=once.ep_total,
        confianza=sum(confianzas[j] for j in once.titulares) / len(once.titulares),
        factores=principales(factores),
        detalle={
            "formacion": once.formacion,
            "titulares": list(once.titulares),
            "banquillo": [j for j in mis_ids if j not in titulares],
            "capitan_id": once.capitan_id,
            "multiplicador": once.multiplicador,
            "ep_total": once.ep_total,
            "ep_sin_capitan": once.ep_sin_capitan,
            "completo": once.completo,
        },
    )


def _inputs(
    fecha_corte: datetime,
    situacion: Situacion,
    precio: PrecioPunto,
    distancia: int | None,
    perfiles: dict[int, PerfilJugador],
    nombres: dict[int, str],
    confianzas: dict[int, float],
) -> dict:
    return {
        "fecha_corte": fecha_corte.isoformat(timespec="seconds"),
        "jornada": situacion.proxima_jornada.numero
        if situacion.proxima_jornada
        else None,
        "datos_leidos_en": situacion.datos_leidos_en.isoformat(timespec="seconds")
        if situacion.datos_leidos_en
        else None,
        "distancia_lider": distancia,
        "precio_punto": {
            "euros_por_punto": precio.euros_por_punto,
            "valor_dinero": precio.valor_dinero,
            "jornadas_restantes_mitad": precio.jornadas_restantes_mitad,
        },
        "jugadores": {
            jid: {
                "nombre": nombres[jid],
                "posicion": p.posicion,
                "ep": p.eps[0] if p.eps else 0.0,
                "p_juega": p.p_juega,
                "p20": p.p20,
                "valor": p.valor,
                "valor_inicio": p.valor_inicio,
                "confianza": confianzas[jid],
            }
            for jid, p in perfiles.items()
        },
    }


def ejecutar_motor(
    datos: DatosMotor,
    datos_ayer: DatosMotor | None,
    situacion: Situacion,
    config: dict,
    fecha_corte: datetime,
    objetivo_venta: int | None = None,
) -> ResultadoMotor:
    """Todo el recorrido del motor. `datos_ayer` son los mismos datos cargados con
    corte un día antes (M3 compara la P(titular) y las bajas con las de ayer).
    Con `objetivo_venta` (€) calcula además los planes de "vender para conseguir X"."""
    with cache_onces():
        return _ejecutar_motor(
            datos, datos_ayer, situacion, config, fecha_corte, objetivo_venta
        )


def _ejecutar_motor(
    datos: DatosMotor,
    datos_ayer: DatosMotor | None,
    situacion: Situacion,
    config: dict,
    fecha_corte: datetime,
    objetivo_venta: int | None,
) -> ResultadoMotor:
    if not datos_frescos(situacion.datos_leidos_en, fecha_corte, config):
        leido = situacion.datos_leidos_en
        if leido is None:
            motivo = "No hay datos de la liga en la base de datos"
        else:
            horas = (fecha_corte - leido).total_seconds() / _SEGUNDOS_HORA
            motivo = (
                f"Los datos de la liga tienen {horas:.0f} h "
                f"(máximo {config['reglas']['horas_max_datos']} h)"
            )
        return _sin_recomendar(
            fecha_corte, f"{motivo}: no se recomienda nada hasta actualizarlos"
        )
    jornada = situacion.proxima_jornada
    if jornada is None:
        return _sin_recomendar(
            fecha_corte, "No hay ninguna jornada próxima en el calendario"
        )
    if not situacion.mis_jugadores:
        return _sin_recomendar(fecha_corte, "No se conoce tu plantilla")

    hoy = calcular_features(datos, config, fecha_corte)
    ayer: Features | None = None
    if datos_ayer is not None:
        ayer = calcular_features(datos_ayer, config, fecha_corte - timedelta(days=1))
    disp = availability.predecir_todos(hoy, config)
    disp_ayer = availability.predecir_todos(ayer, config) if ayer else None
    puntos = expected_points.predecir_todos(hoy, disp, config)
    valores = market_trend.predecir_todos(hoy, ayer, puntos, disp, disp_ayer, config)

    distancia = (
        max(0, situacion.puntos_lider - situacion.mis_puntos)
        if situacion.puntos_lider is not None and situacion.mis_puntos is not None
        else None
    )
    precio = precio_punto(config, jornada.numero, distancia)

    alertas: list[str] = []
    dias = (
        max(0, (dia_madrid(jornada.inicio) - dia_madrid(fecha_corte)).days)
        if jornada.inicio
        else 0
    )
    perfiles: dict[int, PerfilJugador] = {}
    nombres: dict[int, str] = {}
    confianzas: dict[int, float] = {}
    senales: dict[int, Senales] = {}
    for jid in situacion.mis_jugadores:
        j = hoy.jugadores.get(jid)
        if j is None:
            alertas.append(f"El jugador {jid} de tu plantilla no está en el catálogo")
            continue
        valor = valores[jid]
        perfiles[jid] = perfil_jugador(
            j, disp[jid], puntos[jid], valor,
            valor_inicio_estimado(valor.valor, valor, dias, config),
        )  # fmt: skip
        nombres[jid] = j.nombre
        confianzas[jid] = puntos[jid].confianza
        senales[jid] = Senales(
            disp[jid].p_disponible,
            disp[jid].p_titular,
            valor.pct_1d,
            valor.pct_7d,
            valor.techo_probable,
            confianzas[jid],
        )
        if not valor.valor:
            alertas.append(
                f"{j.nombre} no tiene valor de mercado: el capitán no es fiable"
            )
        if not j.proximos:
            alertas.append(f"{j.nombre} no tiene partido en la próxima jornada")
    if hoy.fecha_datos_externos is None:
        alertas.append(
            "Sin datos de lesiones ni alineaciones probables: la confianza es menor"
        )

    inputs = _inputs(
        fecha_corte, situacion, precio, distancia, perfiles, nombres, confianzas
    )
    onces = mejores_onces(candidatos_jornada(list(perfiles.values()), 0), config)
    validos = []
    for once in onces:
        problemas = validar_once(once, disp, config)
        if problemas:
            alertas += [f"Once descartado ({once.formacion}): {p}" for p in problemas]
        else:
            validos.append(once)
    if not validos:
        alertas.append("Con tu plantilla no se puede formar ningún once válido")
        return ResultadoMotor(fecha_corte, precio, None, (), tuple(alertas), (), inputs)

    mejor, alternativas = validos[0], tuple(validos[1:])
    alertas += _alertas_multiplicador(mejor, perfiles, nombres, config)
    if not mejor.completo:
        flojos = [
            nombres[j]
            for j in mejor.titulares
            if perfiles[j].p_juega < config["disponibilidad"]["umbral_alinear"]
        ]
        alertas.append(
            "Plantilla corta: el once incluye jugadores con poca probabilidad de "
            f"jugar ({', '.join(flojos)})"
        )
    recomendacion = _recomendacion_once(
        mejor, alternativas, perfiles, nombres, confianzas, situacion.mis_jugadores
    )

    perfiles_mercado: dict[int, PerfilJugador] = {}
    confianzas_mercado: dict[int, float] = {}
    for oferta in situacion.mercado:
        jid = oferta["jugador_id"]
        if jid not in hoy.jugadores or jid in perfiles_mercado:
            continue
        valor = valores[jid]
        perfiles_mercado[jid] = perfil_jugador(
            hoy.jugadores[jid], disp[jid], puntos[jid], valor,
            valor_inicio_estimado(valor.valor, valor, dias, config),
        )  # fmt: skip
        confianzas_mercado[jid] = min(disp[jid].confianza, puntos[jid].confianza)
    perfiles_rivales: dict[int, PerfilJugador] = {}
    confianzas_rivales: dict[int, float] = {}
    for jugadores in situacion.liga.jugadores_rivales.values():
        for rival in jugadores:
            jid = rival["jugador_id"]
            if jid not in hoy.jugadores or jid in perfiles_rivales:
                continue
            perfiles_rivales[jid] = perfiles_mercado.get(jid) or perfil_jugador(
                hoy.jugadores[jid], disp[jid], puntos[jid], valores[jid],
                valor_inicio_estimado(valores[jid].valor, valores[jid], dias, config),
            )  # fmt: skip
            confianzas_rivales[jid] = min(disp[jid].confianza, puntos[jid].confianza)

    # M4: el riesgo de cláusula de mis jugadores sale de la parte de defensa de D4.
    defensa = preparar_defensa(situacion, perfiles, hoy, precio, config)
    robo = riesgos_clausula(defensa, config)
    riesgos = risk.predecir_todos(
        robo,
        hoy.jugadores,
        disp,
        valores,
        [*perfiles, *perfiles_mercado, *perfiles_rivales],
        config,
    )
    inputs["riesgo"] = {
        jid: {"total": r.total, "componentes": r.componentes}
        for jid, r in riesgos.items()
    }
    rivales = construir_modelo(datos, situacion, config, fecha_corte)
    inputs["rivales"] = resumen_modelo(rivales)
    compras = recomendar_compras(
        situacion,
        perfiles_mercado,
        list(perfiles.values()),
        hoy,
        confianzas_mercado,
        precio,
        config,
        rivales,
        riesgos,
    )
    alertas += compras.alertas
    inputs["mercado"] = compras.inputs

    ventas = evaluar_ventas(situacion, perfiles, senales, hoy, precio, config)
    alertas += ventas.alertas
    inputs["ventas"] = ventas.inputs

    ofertas = evaluar_ofertas(
        situacion,
        perfiles,
        confianzas,
        perfiles_rivales,
        confianzas_rivales,
        hoy,
        precio,
        rivales,
        compras.recomendaciones,
        config,
    )
    inputs["ofertas"] = ofertas.inputs
    # Los que ya se van (oferta que se acepta, venta recomendada) ni se blindan ni
    # entran en el plan de venta de emergencia; "poner en mercado" no es salir seguro.
    ya_salen = {
        r.jugador_id
        for r in (*ofertas.recomendaciones, *ventas.recomendaciones)
        if (r.tipo == "oferta_recibida" and r.accion == "aceptar")
        or (r.tipo == "venta" and r.accion == "vender")
    }
    clausulas = recomendar_clausulas(
        situacion,
        defensa,
        perfiles,
        confianzas,
        perfiles_rivales,
        confianzas_rivales,
        hoy,
        precio,
        rivales,
        list(compras.recomendaciones),
        ofertas.inputs["ingreso_aceptado"],
        config,
        [r for r in ofertas.recomendaciones if r.tipo == "oferta_rival"],
        ya_salen,
    )
    inputs["clausulas"] = clausulas.inputs
    # Las ofertas que se recomienda aceptar entran en el saldo como ingreso y los
    # clausulazos y blindajes como gasto.
    saldo = gestionar_saldo(
        situacion,
        compras.recomendaciones,
        perfiles,
        hoy,
        precio,
        config,
        ofertas.inputs["ingreso_aceptado"],
        clausulas.inputs["gasto"],
        clausulas.inputs["gasto_blindajes"],
        ya_salen,
    )
    inputs["saldo"] = saldo.inputs
    planes: tuple[PlanVenta, ...] = ()
    if objetivo_venta is not None:
        planes = tuple(
            vender_para(objetivo_venta, situacion, perfiles, hoy, precio, config)
        )
    return ResultadoMotor(
        fecha_corte=fecha_corte,
        precio=precio,
        once=mejor,
        alternativas=alternativas,
        alertas=tuple(alertas),
        recomendaciones=(
            recomendacion,
            *saldo.recomendaciones,
            *ventas.recomendaciones,
            *ofertas.recomendaciones,
            *clausulas.recomendaciones,
            *compras.recomendaciones,
        ),
        inputs=inputs,
        planes_venta=planes,
    )
