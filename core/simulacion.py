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
from logic.features import cargar_datos, cargar_situacion
from logic.recommender import MercadoValorado, valorar_mercado
from logic.simulacion import CompraSimulada
from logic.valuation import (
    cache_onces,
    ep_mejor_once,
    jornadas_que_cuentan,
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
    mi_id = bd.mi_id()
    acabadas = _jornadas_completas(bd, hasta)
    vistas: set[tuple[int, datetime]] = set()
    casos: list[CompraSimulada] = []
    for corte in bd.lecturas_mercado(desde, hasta - timedelta(days=DIAS_VALOR)):
        situacion = cargar_situacion(bd, corte)
        nuevas = tuple(
            o
            for o in situacion.mercado
            if (o["jugador_id"], o["fecha_cierre"]) not in vistas
        )
        if not nuevas:
            continue
        vistas |= {(o["jugador_id"], o["fecha_cierre"]) for o in nuevas}
        mercado = valorar_mercado(cargar_datos(bd, corte), situacion, config, corte)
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
                    mi_id,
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
        j["jornada_id"]
        for j in bd.jornadas_todas()
        if j["fin"] is not None
        and j["fin"] <= hasta
        and filas.get(j["jornada_id"], 0) >= minimo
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
    esperados, reales, n = _puntos_que_suma(m, perfil, config, puntos, acabadas)
    pujable = isinstance(evaluada, Compra)
    puja = evaluada.puja_sugerida if pujable else None
    comprador, precio = _quien_lo_compro(oferta, compras)
    return CompraSimulada(
        jugador_id=jid,
        nombre=jugador.nombre,
        corte=corte,
        precio_salida=oferta["precio_salida"],
        valor=antes,
        clasificacion=evaluada.clasificacion if pujable else NO,
        puja=puja,
        ganaria=None
        if puja is None
        else precio is None or comprador == mi_id or puja > precio,
        comprada_por_mi=comprador is not None and comprador == mi_id,
        dinero_esperado=perfil.delta_7d,
        dinero_real=despues - antes,
        puntos_esperados=esperados,
        puntos_reales=reales,
        jornadas=n,
        euros_por_punto=m.precio.euros_por_punto,
    )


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
    m: MercadoValorado, perfil, config: dict, puntos: dict, acabadas: set[int]
) -> tuple[float, float, int]:
    """(puntos esperados, puntos reales, jornadas) que suma el jugador a mi once en las
    jornadas del horizonte ya acabadas, con el descuento de siempre. Los reales son los
    esperados más lo que él se apartó de lo suyo, si entraba en el once. Del que sale se
    deja lo esperado: son los mismos pocos jugadores en todas las ofertas y lo que hizo
    ese día (azar) taparía si el bot acierta con el que se compra."""
    gamma = config["descuento_jornadas"]
    jid = perfil.jugador_id
    proximos = m.features.jugadores[jid].proximos
    ks = jornadas_que_cuentan(m.features, config)
    con_el = [*m.perfiles, perfil]
    esperados = reales = 0.0
    n = 0
    for k in ks if ks is not None else range(config["horizonte_jornadas"]):
        if k >= len(proximos) or k >= len(perfil.eps):
            break
        real = puntos.get((jid, proximos[k].jornada_id))
        if proximos[k].jornada_id not in acabadas or real is None:
            continue
        con = mejor_once(con_el, k, config)
        if con is None:
            continue
        marginal = ep_mejor_once(con_el, k, config) - ep_mejor_once(
            m.perfiles, k, config
        )
        sorpresa = 0.0
        if jid in con.titulares:
            veces = con.multiplicador if con.capitan_id == jid else 1.0
            sorpresa = veces * (real - perfil.eps[k])
        esperados += gamma**k * marginal
        reales += gamma**k * (marginal + sorpresa)
        n += 1
    return esperados, reales, n
