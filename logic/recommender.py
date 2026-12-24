"""Recomendador: encadena variables, modelos, valoración, decisiones y guardarraíles.

Paso 4a: precio del punto y alineación (D3). Paso 4b: pujas en el mercado (D1).
Paso 5: ventas (D2) y saldo (D6). Paso 6: rivales (M5) y competencia en las pujas.
Paso 7: ofertas directas (D5), riesgo (M4) y cláusulas (D4). Las decisiones D1, D2,
D5, D4 y D6 se encadenan con el plan del día (`logic/plan.py`): cada una lee lo que ya
han comprometido las anteriores (dinero, plazas, jugadores que salen y entran).
Pura: la BD se lee antes (`cargar_datos`, `cargar_situacion`) y la fecha se pasa
como argumento.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from core.tiempo import dia_madrid
from logic import availability, expected_points, market_trend, risk
from logic.availability import PrediccionDisponibilidad
from logic.capitanes import capitanes_que_faltan
from logic.clausulas import (
    Ataque,
    Defensa,
    mejor_ataque,
    preparar_defensa,
    recomendar_clausulas,
    riesgos_clausula,
)
from logic.compras import (
    Compra,
    ResultadoCompras,
    evaluar_oferta,
    recomendar_compras,
)
from logic.expected_points import PrediccionPuntos
from logic.features import DatosMotor, Features, Situacion, calcular_features
from logic.formato import coma, millones, mult
from logic.market_trend import PrediccionValor
from logic.ofertas import evaluar_ofertas
from logic.optimizer import (
    Once,
    cambia_multiplicador,
    mejores_onces,
    multiplicador_capitan,
    valor_inicio_estimado,
)
from logic.perfil import estilo
from logic.plan import PlanDia, plan_inicial
from logic.radar import radar
from logic.risk import PrediccionRiesgo
from logic.rivals import ModeloRivales, construir_modelo, resumen_modelo
from logic.rules import datos_frescos, validar_once, validar_plan
from logic.saldo import gestionar_saldo
from logic.tipos import Factor, Recomendacion, principales
from logic.valuation import (
    PerfilJugador,
    PrecioPunto,
    cache_onces,
    candidatos_jornada,
    perfil_jugador,
    precio_punto,
)
from logic.ventas import PlanVenta, Senales, evaluar_ventas, vender_para

_SEGUNDOS_HORA = 3600
_SIN_LIMITE = 10**12  # euros: valorar una oferta sin mirar el saldo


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
    # id → nombre, para mostrar. Aparte de `inputs`, que se guarda: sin nombres.
    managers: dict[int, str] = field(default_factory=dict)


def _sin_recomendar(fecha_corte: datetime, alerta: str) -> ResultadoMotor:
    return ResultadoMotor(fecha_corte, None, None, (), (alerta,), (), {})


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
            f"{mult(antes)} a {mult(despues)} {rol}"
        )
    return alertas


def _recomendacion_once(
    once: Once,
    alternativas: tuple[Once, ...],
    perfiles: dict[int, PerfilJugador],
    nombres: dict[int, str],
    mis_ids: tuple[int, ...],
) -> Recomendacion:
    capitan = perfiles[once.capitan_id]
    extra = once.ep_total - once.ep_sin_capitan
    nombre = nombres[once.capitan_id]
    factores = [
        Factor(
            f"Capitán {nombre}: {mult(once.multiplicador)} (vale "
            f"{millones(capitan.valor_inicio)}) con {coma(capitan.eps[0])} pts "
            f"esperados → +{coma(extra)}",
            extra,
        ),
    ]
    if alternativas:
        ventaja = once.ep_total - alternativas[0].ep_total
        factores.append(
            Factor(
                f"{coma(ventaja, signo=True)} pts sobre la mejor alternativa "
                f"({alternativas[0].formacion})",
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
        accion=f"Alinear {once.formacion}, capitán {nombre} "
        f"({mult(once.multiplicador)})",
        jugador_id=once.capitan_id,
        importe=None,
        score=once.ep_total,
        confianza=sum(perfiles[j].confianza for j in once.titulares)
        / len(once.titulares),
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
    features: Features,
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
                "confianza": p.confianza,
                "estado": features.jugadores[jid].estado_externo,
                "vuelta": features.jugadores[jid].vuelta_externa,
            }
            for jid, p in perfiles.items()
        },
    }


@dataclass(frozen=True, slots=True)
class _Modelos:
    """Las predicciones de M1, M2 y M3 de todos los jugadores del catálogo."""

    features: Features
    disp: dict[int, PrediccionDisponibilidad]
    puntos: dict[int, PrediccionPuntos]
    valores: dict[int, PrediccionValor]


@dataclass(frozen=True, slots=True)
class _Entrada:
    """Todo lo que necesitan las decisiones, ya calculado."""

    situacion: Situacion
    config: dict
    features: Features
    precio: PrecioPunto
    modelo: ModeloRivales
    riesgos: dict[int, PrediccionRiesgo]
    defensa: Defensa
    perfiles: dict[int, PerfilJugador]  # mis jugadores
    senales: dict[int, Senales]
    mercado: dict[int, PerfilJugador]
    rivales: dict[int, PerfilJugador]  # los de las plantillas de los rivales


def _precondiciones(
    situacion: Situacion, config: dict, fecha_corte: datetime
) -> str | None:
    """Por qué no se puede recomendar nada, o None si se puede."""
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
        return f"{motivo}: no se recomienda nada hasta actualizarlos"
    if situacion.proxima_jornada is None:
        return "No hay ninguna jornada próxima en el calendario"
    if not situacion.mis_jugadores:
        return "No se conoce tu plantilla"
    return None


def _predecir(
    datos: DatosMotor,
    datos_ayer: DatosMotor | None,
    config: dict,
    fecha_corte: datetime,
) -> _Modelos:
    hoy = calcular_features(datos, config, fecha_corte)
    ayer: Features | None = None
    if datos_ayer is not None:
        ayer = calcular_features(datos_ayer, config, fecha_corte - timedelta(days=1))
    disp = availability.predecir_todos(hoy, config)
    disp_ayer = availability.predecir_todos(ayer, config) if ayer else None
    puntos = expected_points.predecir_todos(hoy, disp, config)
    valores = market_trend.predecir_todos(hoy, ayer, disp, disp_ayer, config)
    return _Modelos(hoy, disp, puntos, valores)


def _momento(
    situacion: Situacion, config: dict, fecha_corte: datetime
) -> tuple[int | None, PrecioPunto, int]:
    """(mi distancia al líder o, en negativo, mi ventaja sobre el segundo; lo que vale
    un punto; días hasta la próxima jornada)."""
    jornada = situacion.proxima_jornada
    distancia = situacion.distancia_cabeza
    dias = (
        max(0, (dia_madrid(jornada.inicio) - dia_madrid(fecha_corte)).days)
        if jornada.inicio
        else 0
    )
    return distancia, precio_punto(config, jornada.numero, distancia), dias


def _dias_despues(situacion: Situacion, fecha_corte: datetime) -> tuple[int, ...]:
    """Días hasta el inicio de cada jornada posterior a la próxima."""
    proxima = situacion.proxima_jornada
    if proxima is None or proxima.inicio is None:
        return ()
    hoy = dia_madrid(fecha_corte)
    return tuple(
        (dia_madrid(i) - hoy).days
        for i in situacion.inicios_jornadas
        if i > proxima.inicio
    )


def _constructor_perfiles(
    modelos: _Modelos, dias: int, config: dict, dias_despues: tuple[int, ...] = ()
) -> Callable[[int], PerfilJugador | None]:
    """Función `jugador_id → perfil` (None si no está en el catálogo) para cualquier
    jugador: mío, del mercado o de un rival. Cada perfil se calcula una vez."""
    cache: dict[int, PerfilJugador] = {}

    def perfil(jid: int) -> PerfilJugador | None:
        if jid not in modelos.features.jugadores:
            return None
        if jid not in cache:
            valor = modelos.valores[jid]
            cache[jid] = perfil_jugador(
                modelos.features.jugadores[jid],
                modelos.disp[jid],
                modelos.puntos[jid],
                valor,
                valor_inicio_estimado(valor.valor, valor, dias, config),
                tuple(
                    valor_inicio_estimado(valor.valor, valor, d, config)
                    for d in dias_despues
                ),
            )
        return cache[jid]

    return perfil


def _perfiles(
    situacion: Situacion,
    modelos: _Modelos,
    perfil: Callable[[int], PerfilJugador | None],
) -> tuple[dict[int, PerfilJugador], dict[int, str], dict[int, Senales], list[str]]:
    """Perfiles, nombres y señales de mis jugadores, y los avisos sobre ellos."""
    perfiles: dict[int, PerfilJugador] = {}
    nombres: dict[int, str] = {}
    senales: dict[int, Senales] = {}
    alertas: list[str] = []
    for jid in situacion.mis_jugadores:
        mio = perfil(jid)
        if mio is None:
            alertas.append(f"El jugador {jid} de tu plantilla no está en el catálogo")
            continue
        j = modelos.features.jugadores[jid]
        disp, valor = modelos.disp[jid], modelos.valores[jid]
        perfiles[jid] = mio
        nombres[jid] = j.nombre
        senales[jid] = Senales(
            disp.p_disponible,
            disp.p_titular,
            valor.pct_1d,
            valor.pct_7d,
            valor.techo_probable,
        )
        if not valor.valor:
            alertas.append(
                f"{j.nombre} no tiene valor de mercado: el capitán no es fiable"
            )
        if not j.proximos:
            alertas.append(f"{j.nombre} no tiene partido en la próxima jornada")
        elif j.proximos[0].jugado:
            alertas.append(f"{j.nombre} ya jugó su partido de la próxima jornada")
    if modelos.features.fecha_datos_externos is None:
        alertas.append(
            "Sin datos de lesiones ni alineaciones probables: la confianza es menor"
        )
    return perfiles, nombres, senales, alertas


def _perfiles_ajenos(
    situacion: Situacion, perfil: Callable[[int], PerfilJugador | None]
) -> tuple[dict[int, PerfilJugador], dict[int, PerfilJugador]]:
    """Perfiles de los jugadores del mercado y de las plantillas de los rivales."""
    mercado: dict[int, PerfilJugador] = {}
    for oferta in situacion.mercado:
        if (p := perfil(oferta["jugador_id"])) is not None:
            mercado[oferta["jugador_id"]] = p
    rivales: dict[int, PerfilJugador] = {}
    for jugadores in situacion.liga.jugadores_rivales.values():
        for rival in jugadores:
            if (p := perfil(rival["jugador_id"])) is not None:
                rivales[rival["jugador_id"]] = p
    return mercado, rivales


def _elegir_once(
    perfiles: dict[int, PerfilJugador],
    disp: dict[int, PrediccionDisponibilidad],
    config: dict,
) -> tuple[list[Once], list[str]]:
    """Los onces válidos (el mejor primero) y un aviso por cada problema de los
    descartados."""
    onces = mejores_onces(candidatos_jornada(list(perfiles.values()), 0), config)
    validos: list[Once] = []
    alertas: list[str] = []
    for once in onces:
        problemas = validar_once(once, disp, config)
        if problemas:
            alertas += [f"Once descartado ({once.formacion}): {p}" for p in problemas]
        else:
            validos.append(once)
    return validos, alertas


def _repartir_dinero(
    e: _Entrada, plan: PlanDia, mi_plantilla: list[PerfilJugador]
) -> ResultadoCompras:
    """Las pujas, dejando dinero para un clausulazo si los dos juntos ganan más. Antes
    las pujas elegían primero y una mediana podía dejar sin dinero a un clausulazo mucho
    mejor."""

    def compras_con(p: PlanDia, config: dict) -> ResultadoCompras:
        return recomendar_compras(
            e.situacion, e.mercado, mi_plantilla, e.features, e.precio, config, p,
            e.modelo, e.riesgos,
        )  # fmt: skip

    def ataque_con(p: PlanDia) -> list[Ataque]:
        return mejor_ataque(
            e.situacion, e.defensa.contexto, e.perfiles, e.rivales, e.features,
            e.precio, e.modelo, p, e.config,
        )  # fmt: skip

    compras = compras_con(plan, e.config)
    ataque = ataque_con(plan)
    if not ataque or not compras.pujas:
        return compras

    def total(c: ResultadoCompras, a: list[Ataque]) -> float:
        return sum(r.score for r in c.pujas) + sum(x.beneficio for x in a)

    despues = ataque_con(plan.con(compras.recomendaciones))
    if {a.jugador_id for a in despues} == {a.jugador_id for a in ataque}:
        return compras  # caben los dos
    # Con dinero apartado no se financian pujas vendiendo: ese cálculo parte del saldo
    # entero y se gastaría lo apartado.
    mercado = e.config["mercado"]
    sin_financiar = {
        **e.config,
        "mercado": {**mercado, "financiar": {**mercado["financiar"], "activo": False}},
    }
    con_reserva = compras_con(
        plan.apartar(sum(a.clausula for a in ataque), len(ataque)), sin_financiar
    )
    seguro = ataque_con(plan.con(con_reserva.recomendaciones))
    gana = total(con_reserva, seguro) > total(compras, despues)
    return con_reserva if gana else compras


def _decisiones(
    e: _Entrada, inputs: dict, alertas: list[str]
) -> tuple[tuple[Recomendacion, ...], PlanDia]:
    """D1 → D2 → D5 → D4 → D6, en este orden: cada una parte del plan del día que han
    dejado las anteriores (`plan = plan.con(recomendaciones)`). Añade a `inputs` lo que
    usó cada una y a `alertas` sus avisos. Devuelve las recomendaciones (en el orden en
    que se muestran) y el plan final."""
    plan = plan_inicial(e.situacion, e.config)
    mi_plantilla = list(e.perfiles.values())

    compras = _repartir_dinero(e, plan, mi_plantilla)
    plan = replace(plan.con(compras.recomendaciones), financiado=compras.financiado)
    alertas += compras.alertas
    inputs["mercado"] = compras.inputs

    ventas = evaluar_ventas(
        e.situacion, e.perfiles, e.senales, e.features, e.precio, e.config
    )
    plan = plan.con(ventas.recomendaciones)
    alertas += ventas.alertas
    inputs["ventas"] = ventas.inputs

    ofertas = evaluar_ofertas(
        e.situacion, e.perfiles, e.rivales, e.features, e.precio, e.modelo, plan,
        e.config,
    )  # fmt: skip
    recibidas = [r for r in ofertas.recomendaciones if r.tipo == "oferta_recibida"]
    plan = plan.con(recibidas)
    inputs["ofertas"] = ofertas.inputs

    clausulas = recomendar_clausulas(
        e.situacion, e.defensa, e.perfiles, e.rivales, e.features, e.precio, e.modelo,
        plan, e.config,
    )  # fmt: skip
    plan = plan.con(clausulas.recomendaciones)
    inputs["clausulas"] = clausulas.inputs

    # Las ofertas a rivales, con lo que quede: casi ninguna se acepta, y antes su dinero
    # dejaba sin presupuesto a los clausulazos, que son seguros.
    sugeridas: list[Recomendacion] = []
    for r in ofertas.recomendaciones:
        if r.tipo != "oferta_rival" or r.jugador_id in plan.entran:
            continue
        if plan.plazas_libres > 0 and r.importe <= plan.disponible_jornada(False):
            sugeridas.append(r)
            plan = plan.con([r])

    saldo = gestionar_saldo(
        e.situacion, e.perfiles, e.features, e.precio, e.config, plan
    )
    plan = plan.con(saldo.recomendaciones)
    inputs["saldo"] = saldo.inputs

    parado = plan.disponible_jornada(usa_reserva=False)
    minimo = e.config["mercado"].get("aviso_saldo_parado")
    if minimo and parado >= minimo:
        alertas.append(
            f"Te sobran {millones(parado)}: hoy nada del mercado ni de las cláusulas "
            "los merece, pero parados no suman puntos"
        )

    alertas += [f"Plan del día incoherente: {p}" for p in validar_plan(plan, e.config)]
    recomendaciones = (
        *saldo.recomendaciones,
        *ventas.recomendaciones,
        *recibidas,
        *sugeridas,
        *clausulas.recomendaciones,
        *compras.recomendaciones,
    )
    return recomendaciones, plan


@dataclass(frozen=True, slots=True)
class MercadoValorado:
    """Todas las ofertas del mercado valoradas, sin mirar el dinero ni las plazas."""

    features: Features
    precio: PrecioPunto
    perfiles: list[PerfilJugador]  # mi plantilla
    mercado: dict[int, PerfilJugador]
    evaluadas: dict[int, Compra | dict]  # la compra o el porqué de que no lo sea


def valorar_mercado(
    datos: DatosMotor, situacion: Situacion, config: dict, fecha_corte: datetime
) -> MercadoValorado | None:
    """Lo que el bot pensaba de cada oferta a `fecha_corte`, se pudiera pagar o no
    (para `core/simulacion.py`). Sin los datos de ayer, que aquí apenas cambian nada.
    None sin plantilla o sin jornada próxima."""
    if situacion.proxima_jornada is None or not situacion.mis_jugadores:
        return None
    modelos = _predecir(datos, None, config, fecha_corte)
    _, precio, dias = _momento(situacion, config, fecha_corte)
    perfil = _constructor_perfiles(
        modelos, dias, config, _dias_despues(situacion, fecha_corte)
    )
    mios = [p for jid in situacion.mis_jugadores if (p := perfil(jid)) is not None]
    mercado, _ = _perfiles_ajenos(situacion, perfil)
    rivales = construir_modelo(datos, situacion, config, fecha_corte)
    riesgos = risk.predecir_todos(
        {}, modelos.features.jugadores, modelos.disp, modelos.valores, list(mercado),
        config,
    )  # fmt: skip
    evaluadas = {}
    with cache_onces():
        for oferta in situacion.mercado:
            jid = oferta["jugador_id"]
            suya = situacion.mi_id is not None and (
                oferta.get("vendedor_id") == situacion.mi_id
            )
            if jid in mercado and jid not in situacion.mis_jugadores and not suya:
                evaluadas[jid] = evaluar_oferta(
                    oferta, mercado[jid], modelos.features.jugadores[jid],
                    modelos.features, mios, precio, _SIN_LIMITE, config, rivales,
                    riesgos.get(jid),
                )  # fmt: skip
    return MercadoValorado(modelos.features, precio, mios, mercado, evaluadas)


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
    motivo = _precondiciones(situacion, config, fecha_corte)
    if motivo is not None:
        return _sin_recomendar(fecha_corte, motivo)
    modelos = _predecir(datos, datos_ayer, config, fecha_corte)
    hoy = modelos.features
    distancia, precio, dias = _momento(situacion, config, fecha_corte)
    perfil = _constructor_perfiles(
        modelos, dias, config, _dias_despues(situacion, fecha_corte)
    )
    perfiles, nombres, senales, alertas = _perfiles(situacion, modelos, perfil)

    inputs = _inputs(fecha_corte, situacion, precio, distancia, perfiles, nombres, hoy)
    validos, descartes = _elegir_once(perfiles, modelos.disp, config)
    alertas += descartes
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
    alineacion = _recomendacion_once(
        mejor, alternativas, perfiles, nombres, situacion.mis_jugadores
    )

    mercado, rivales_perfiles = _perfiles_ajenos(situacion, perfil)
    rivales = construir_modelo(datos, situacion, config, fecha_corte)
    inputs["rivales"] = resumen_modelo(rivales)
    # Con qué estilo se recomendó: lo que se espera de cada puja depende de él, y al
    # calibrar los umbrales hay que medir contra la base (sin estilo).
    inputs["estilo"] = estilo(config)
    # M4: el riesgo de cláusula de mis jugadores sale de la parte de defensa de D4,
    # que usa a cada rival (M5) como posible ladrón.
    defensa = preparar_defensa(situacion, perfiles, hoy, precio, config, rivales)
    riesgos = risk.predecir_todos(
        riesgos_clausula(defensa, config),
        hoy.jugadores,
        modelos.disp,
        modelos.valores,
        [*perfiles, *mercado, *rivales_perfiles],
        config,
    )
    inputs["riesgo"] = {
        jid: {"total": r.total, "componentes": r.componentes}
        for jid, r in riesgos.items()
    }
    recomendaciones, _ = _decisiones(
        _Entrada(
            situacion, config, hoy, precio, rivales, riesgos, defensa, perfiles,
            senales, mercado, rivales_perfiles,
        ),
        inputs,
        alertas,
    )  # fmt: skip
    inputs["capitanes"] = capitanes_que_faltan(
        situacion, list(perfiles.values()), hoy, perfil, config
    )
    inputs["radar"] = radar(
        situacion, list(perfiles.values()), rivales_perfiles, config
    )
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
        recomendaciones=(alineacion, *recomendaciones),
        inputs=inputs,
        planes_venta=planes,
        managers={m["id"]: m["nombre"] for m in situacion.liga.managers},
    )
