"""¿Y si lo hubiera comprado?: rehace los mercados pasados con lo que se sabía en cada
momento y compara lo que el bot esperaba con lo que pasó (`logic/simulacion.py`).

Se valoran todas las ofertas vistas, recomendadas o no y compradas o no, con los
modelos de ahora. Sin red y sin guardar nada."""

from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median

from core.backtest_rivales import HORAS_MARGEN, HORAS_OFERTA
from core.database import BaseDatos
from core.tiempo import dia_madrid
from logic.compras import NO, Compra
from logic.features import (
    DIAS_HISTORIAL,
    cargar_datos,
    cargar_situacion,
    fechas_efectivas,
)
from logic.recommender import MercadoValorado, valorar_mercado
from logic.simulacion import CompraSimulada
from logic.valuation import (
    cache_onces,
    ep_mejor_once,
    jornadas_de_puja,
    mejor_once,
)

DIAS_VALOR = 7
COBERTURA_MINIMA = 0.95  # de las filas de una jornada normal


def simular(
    bd: BaseDatos, config: dict, ahora: datetime, dias: int
) -> list[CompraSimulada]:
    """Las ofertas de los últimos `dias` días de las que ya se sabe el valor a los 7."""
    desde = ahora - timedelta(days=dias)
    ultima = bd.ultima_recogida_buena()
    hasta = min(ahora, ultima) if ultima is not None else ahora
    compras = bd.compras_desde(desde)
    propuestas = [
        r
        for r in bd.recomendaciones_desde(dia_madrid(desde))
        if r["tipo"] == "puja" and r["jugador_id"] is not None and r["importe"]
    ]
    mi_id = bd.mi_id()
    acabadas = _jornadas_completas(bd, hasta)
    # Una vez para todas las lecturas: un año antes de la más antigua.
    historico = bd.valores_hasta(dia_madrid(hasta), DIAS_HISTORIAL + dias + 1)
    vistas: set[tuple[int, datetime]] = set()
    casos: list[CompraSimulada] = []
    for corte in bd.lecturas_mercado(desde, hasta - timedelta(days=DIAS_VALOR)):
        situacion = cargar_situacion(bd, corte)
        nuevas = tuple(
            o
            for o in situacion.mercado
            if (o["jugador_id"], o["fecha_cierre"]) not in vistas
            # Lo que venden los managers suele acabar vendido a Mister: no se sabe si
            # el dueño habría aceptado la puja.
            and o["vendedor_id"] is None
        )
        if not nuevas:
            continue
        vistas |= {(o["jugador_id"], o["fecha_cierre"]) for o in nuevas}
        datos = cargar_datos(bd, corte, historico)
        mercado = valorar_mercado(datos, situacion, config, corte)
        if mercado is None:
            continue
        ids = {o["jugador_id"] for o in nuevas} | set(situacion.mis_jugadores)
        dia = dia_madrid(corte)
        valores = bd.valores_entre(ids, dia, dia + timedelta(days=DIAS_VALOR))
        puntos = bd.puntos_en_jornadas(ids)
        with cache_onces():  # los mismos onces para todas las ofertas de la lectura
            posibles = [
                _caso(
                    oferta, corte, mercado, config, valores, puntos, acabadas, compras,
                    propuestas, mi_id,
                )
                for oferta in nuevas
            ]  # fmt: skip
        casos += [c for c in posibles if c is not None]
    return casos


def _jornadas_completas(bd: BaseDatos, hasta: datetime) -> set[int]:
    """Las acabadas con las fichas de casi todos releídas. A medio leer faltan sobre
    todo los que no jugaron, y lo comprado parecería mejor de lo que fue."""
    filas = bd.filas_por_jornada()
    if not filas:
        return set()
    minimo = COBERTURA_MINIMA * float(median(filas.values()))
    return {
        jornada
        for jornada, (_, fin) in fechas_efectivas(bd.jornadas_todas()).items()
        if fin is not None and fin <= hasta and filas.get(jornada, 0) >= minimo
    }


def _caso(
    oferta: dict,
    corte: datetime,
    m: MercadoValorado,
    config: dict,
    valores: dict,
    puntos: dict,
    acabadas: set[int],
    compras: list[dict],
    propuestas: list[dict],
    mi_id: int | None,
) -> CompraSimulada | None:
    jid = oferta["jugador_id"]
    evaluada = m.evaluadas.get(jid)
    dia = dia_madrid(corte)
    antes = valores.get((jid, dia))
    despues = valores.get((jid, dia + timedelta(days=DIAS_VALOR)))
    if evaluada is None or not antes or not despues:
        return None
    perfil, jugador = m.mercado[jid], m.features.jugadores[jid]
    esperados, reales, pendientes, n = _puntos_que_suma(
        m, perfil, oferta["fecha_cierre"], config, puntos, acabadas
    )
    pujable = isinstance(evaluada, Compra)
    puja = evaluada.puja_sugerida if pujable else None
    comprador, precio = _quien_lo_compro(oferta, compras)
    mia = comprador is not None and comprador == mi_id
    return CompraSimulada(
        jugador_id=jid,
        nombre=jugador.nombre,
        corte=corte,
        precio_salida=oferta["precio_salida"],
        valor=antes,
        clasificacion=evaluada.clasificacion if pujable else NO,
        puja=puja,
        propuesta=_propuesta(oferta, propuestas),
        precio_rival=None if mia else precio,
        comprada_por_mi=mia,
        dinero_esperado=perfil.delta_7d,
        dinero_real=despues - antes,
        puntos_esperados=esperados,
        puntos_reales=reales,
        puntos_pendientes=pendientes,
        jornadas=n,
        euros_por_punto=m.precio.euros_por_punto,
    )


def _propuesta(oferta: dict, propuestas: list[dict]) -> int | None:
    """La última puja que el bot propuso de verdad por esa oferta."""
    cierre = oferta["fecha_cierre"]
    importes = [
        r["importe"]
        for r in propuestas
        if r["jugador_id"] == oferta["jugador_id"]
        and r["fecha_corte"] is not None
        and cierre - timedelta(hours=HORAS_OFERTA) <= r["fecha_corte"] <= cierre
    ]
    return importes[-1] if importes else None


def _quien_lo_compro(
    oferta: dict, compras: list[dict]
) -> tuple[int | None, int | None]:
    cierre = oferta["fecha_cierre"]
    for c in compras:
        if c["jugador_id"] == oferta["jugador_id"] and cierre - timedelta(
            hours=HORAS_OFERTA
        ) <= c["fecha"] <= cierre + timedelta(hours=HORAS_MARGEN):
            return c["comprador_id"], c["precio"]
    return None, None


def _puntos_que_suma(
    m: MercadoValorado,
    perfil,
    cierre: datetime,
    config: dict,
    puntos: dict,
    acabadas: set[int],
) -> tuple[float, float, float, int]:
    """(puntos esperados, puntos reales, esperados aún por saber, jornadas sabidas) que
    suma el jugador a mi once en el horizonte, con el descuento de siempre. Los reales
    son los esperados más lo que él se apartó de lo suyo, si entraba en el once. Del que
    sale se deja lo esperado: son los mismos pocos jugadores en todas las ofertas y lo
    que hizo ese día (azar) taparía si el bot acierta con el que se compra."""
    gamma = config["descuento_jornadas"]
    jid = perfil.jugador_id
    proximos = m.features.jugadores[jid].proximos
    ks = jornadas_de_puja(m.features, cierre, config)
    con_el = [*m.perfiles, perfil]
    esperados = reales = pendientes = 0.0
    n = 0
    for k in ks if ks is not None else range(config["horizonte_jornadas"]):
        if k >= len(proximos) or k >= len(perfil.eps):
            break
        if proximos[k].jugado:
            continue
        marginal = ep_mejor_once(con_el, k, config) - ep_mejor_once(
            m.perfiles, k, config
        )
        con = mejor_once(con_el, k, config)
        real = puntos.get((jid, proximos[k].jornada_id))
        if con is None or real is None or proximos[k].jornada_id not in acabadas:
            pendientes += gamma**k * marginal
            continue
        sorpresa = 0.0
        if jid in con.titulares:
            veces = con.multiplicador if con.capitan_id == jid else 1.0
            sorpresa = veces * (real - perfil.eps[k])
        esperados += gamma**k * marginal
        reales += gamma**k * (marginal + sorpresa)
        n += 1
    return esperados, reales, pendientes, n
