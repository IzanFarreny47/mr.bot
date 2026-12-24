"""M5: modelo de los rivales y de la competencia en las pujas (plan C.2). Pura.

Las pujas son ciegas: del feed solo vemos el precio que ganó cada subasta, no lo que
pujaron los demás. De ahí sale cuánto sobrepaga cada rival (`precio / valor`) y, con su
plantilla y su actividad, qué probabilidad tiene de pujar por un jugador concreto. La
mejor puja rival de una oferta es entonces el máximo de las pujas de los rivales que
participan, y `P(gano | puja = x)` es la probabilidad de que ese máximo quede
por debajo.

Qué se mide y qué no (limitaciones):
- Solo cuentan las compras al mercado (`tipo == "compra"`); los traspasos entre managers
  se negocian y los clausulazos pagan la cláusula, no una puja.
- Se ve el precio ganador, no las pujas perdidas: el sobrepago observado está sesgado
  al alza (es el máximo de varias pujas). Para pujar, que es lo que se usa, es lo que
  hace falta batir.
- El saldo de un rival es relativo (no conocemos el saldo de partida).
- Cuántas ofertas acaban sin pujas no sale del feed: `q_base` se calibra aparte
  (`core/backtest_rivales.py`).
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import NormalDist

from core.tiempo import dia_madrid
from logic.features import DatosLiga, DatosMotor, Situacion

# Tipos del feed con dinero entre un manager y el juego o entre managers.
_TIPOS_CON_PRECIO = ("compra", "venta", "traspaso", "clausulazo")
_DIAS_SEMANA = 7
_ITERACIONES_BISECCION = 60
_SIGMAS_COLA = 8  # hasta dónde se busca el máximo de la puja rival (en σ)


@dataclass(frozen=True, slots=True)
class Subasta:
    """Una compra al mercado ya resuelta, con el valor que tenía el día anterior."""

    comprador_id: int
    jugador_id: int
    fecha: datetime
    precio: int
    valor: int  # euros, el del día (Madrid) anterior a la fecha
    log_ratio: float  # ln(precio / valor)


@dataclass(frozen=True, slots=True)
class PerfilRival:
    """Ficha de un rival. Su puja, si puja, es una mezcla (auditoría 2026-11-19,
    M5-1): con probabilidad `masa` el precio de salida o unos euros más (en esta liga,
    más de la mitad de las compras); si no, una lognormal de `precio / salida` de
    mediana `mediana_ratio` y σ `sigma_log`. Todo suavizado hacia la liga.
    `necesidades` va de 0 (nada especial) a 1; `saldo_flujo` es relativo (ver
    `_saldo_flujo`)."""

    manager_id: int
    n_compras: int  # subastas observadas con valor (las que informan del sobrepago)
    mediana_ratio: float  # de la cola (las que no van a la salida)
    sigma_log: float
    compras_por_semana: float
    necesidades: dict[str, float]
    saldo_flujo: int | None
    distancia_puntos: int | None  # sus puntos − los míos; positivo = va por delante
    confianza: float
    factores: tuple[str, ...] = ()
    masa: float = 0.0  # probabilidad de pujar la salida (o unos euros más)


@dataclass(frozen=True, slots=True)
class ModeloRivales:
    perfiles: dict[int, PerfilRival]
    liga_mediana: float  # ratio precio / valor típico de toda la liga
    liga_sigma: float  # σ del logaritmo del ratio
    n_subastas: int
    confianza: float
    nombres: dict[int, str] = field(default_factory=dict)
    actividad_media: float = 0.0  # compras por semana de un rival medio
    # Desvío (en log) del sobrepago de cada franja de valor respecto al de la liga;
    # vacío si no hay franjas. Posición i = franja i de `rivales.franjas_valor`.
    ajustes_franja: tuple[float, ...] = ()
    liga_masa: float = 0.0  # parte de las compras de la liga a la salida


@dataclass(frozen=True, slots=True)
class Defensa:
    """El rival directo más amenazante por un jugador y lo que vale quitárselo."""

    rival_id: int
    q: float
    distancia_puntos: int
    valor: int  # euros


# --- Subastas observadas ---------------------------------------------------------


def _series_valor(valores: list[dict]) -> dict[int, tuple[list, list]]:
    por_jugador: dict[int, list[tuple]] = defaultdict(list)
    for v in valores:
        por_jugador[v["jugador_id"]].append((v["fecha"], v["valor"]))
    series = {}
    for jid, filas in por_jugador.items():
        filas.sort()
        series[jid] = ([f for f, _ in filas], [v for _, v in filas])
    return series


def subastas_observadas(
    liga: DatosLiga, valores: list[dict], mi_id: int | None, fecha_corte: datetime
) -> list[Subasta]:
    """Compras al mercado de otros managers hasta el corte, con `ratio = precio /
    salida`: el precio de salida de la oferta vista (los rivales pujan contra él) o,
    si no se vio, el valor del día (Madrid) anterior al del evento (o el más reciente
    anterior), que suele coincidir. Sin ninguno, la compra se descarta. `valor` es el
    del día anterior (elige la franja)."""
    series = _series_valor(valores)
    subastas = []
    for e in liga.eventos:
        comprador = e["comprador_id"]
        if (
            e["tipo"] != "compra"
            or comprador is None
            or comprador == mi_id
            or e["fecha"] > fecha_corte
            or e["precio"] <= 0
        ):
            continue
        fechas, precios = series.get(e["jugador_id"], ([], []))
        i = bisect_right(fechas, dia_madrid(e["fecha"]) - timedelta(days=1)) - 1
        valor = precios[i] if i >= 0 else None
        salida = e.get("precio_salida") or valor
        if not salida or salida <= 0:
            continue
        subastas.append(
            Subasta(
                comprador,
                e["jugador_id"],
                e["fecha"],
                e["precio"],
                valor or salida,
                math.log(e["precio"] / salida),
            )
        )
    return subastas


# --- Perfil de cada rival --------------------------------------------------------


def _suavizar(
    logs: list[float], mu_previo: float, sigma_previo: float, k: float
) -> tuple[float, float]:
    """Media y σ de `logs` mezcladas con `k` observaciones ficticias de (`mu_previo`,
    `sigma_previo`): sin datos sale el previo; con muchos, los suyos. La media del
    logaritmo es la mediana de la lognormal."""
    n = len(logs)
    if n == 0:
        return mu_previo, sigma_previo
    media = sum(logs) / n
    ss = sum((x - media) ** 2 for x in logs)
    mu = (sum(logs) + k * mu_previo) / (n + k)
    return mu, math.sqrt((ss + k * sigma_previo**2) / (n + k))


def _necesidades(posiciones: tuple[str, ...] | None, config: dict) -> dict[str, float]:
    """Por posición: `base + (1 − base) × falta`, con `falta` = fracción que le falta
    para llegar a `liga.minimos_recomendados` (0 = cubierta, 1 = le faltan todos). Con
    la plantilla desconocida, solo la necesidad base."""
    base = config["rivales"]["necesidad_base"]
    minimos = config["liga"]["minimos_recomendados"]
    tiene = defaultdict(int)
    for pos in posiciones or ():
        tiene[pos] += 1
    resultado = {}
    for pos, minimo in minimos.items():
        falta = (
            max(0, minimo - tiene[pos]) / minimo
            if posiciones is not None and minimo
            else 0.0
        )
        resultado[pos] = base + (1 - base) * falta
    return resultado


def _saldo_flujo(manager_id: int, liga: DatosLiga, fecha_corte: datetime) -> int | None:
    """Σ ventas − Σ compras + Σ cobros de jornada desde el primer evento conocido.

    Es RELATIVO: no conocemos su saldo inicial ni lo que cobró antes del primer evento,
    así que solo dice cuánto ha ganado o gastado en el periodo del feed. Confianza
    baja: tampoco cuenta cláusulas pagadas por subir su cláusula, cesiones ni primas."""
    eventos = [e for e in liga.eventos if e["fecha"] <= fecha_corte]
    if not eventos:
        return None
    primero = min(e["fecha"] for e in eventos)
    flujo = 0
    for e in eventos:
        if e["tipo"] not in _TIPOS_CON_PRECIO:
            continue
        if e["comprador_id"] == manager_id:
            flujo -= e["precio"]
        if e["vendedor_id"] == manager_id:
            flujo += e["precio"]
    for r in liga.resultados:
        if r["manager_id"] == manager_id and primero <= r["fin"] <= fecha_corte:
            flujo += r["cobro"]
    return flujo


def _confianza(n: int, k: float) -> float:
    return n / (n + k) if n + k > 0 else 0.0


def es_rival_directo(distancia_puntos: int | None, config: dict) -> bool:
    """A `rivales.distancia_rival_directo` puntos o menos de mí, por delante o por
    detrás. Sin clasificación conocida, no."""
    return (
        distancia_puntos is not None
        and abs(distancia_puntos) <= config["rivales"]["distancia_rival_directo"]
    )


def construir_modelo(
    datos: DatosMotor, situacion: Situacion, config: dict, fecha_corte: datetime
) -> ModeloRivales:
    """Modelo de los rivales con lo conocido a `fecha_corte` (ignora lo posterior)."""
    cfg = config["rivales"]
    liga = situacion.liga
    k = cfg["prior_compras"]
    mi_id = situacion.mi_id
    subastas = subastas_observadas(liga, datos.valores, mi_id, fecha_corte)

    mu_defecto = math.log(1 + config["mercado"]["sobrepago_rival_por_defecto"])
    sigma_defecto = config["mercado"]["dispersion_pujas_rivales"]
    # Las que van a la salida (o unos euros más) forman la masa; el resto, la cola.
    en_masa = math.log(1 + cfg["umbral_masa"])
    cola = [s for s in subastas if s.log_ratio >= en_masa]
    masa_liga = _proporcion(
        len(subastas) - len(cola), len(subastas), cfg["masa_previa"], k
    )
    logs_liga = [s.log_ratio for s in cola]
    mu_liga, sigma_liga = _suavizar(logs_liga, mu_defecto, sigma_defecto, k)

    limites = sorted(cfg["franjas_valor"])
    ajustes: tuple[float, ...] = ()
    if limites:
        franjas: dict[int, list[float]] = defaultdict(list)
        for s in cola:
            franjas[bisect_right(limites, s.valor)].append(s.log_ratio)
        ajustes = tuple(
            _suavizar(franjas[i], mu_liga, sigma_liga, k)[0] - mu_liga
            for i in range(len(limites) + 1)
        )

    rivales = [m for m in liga.managers if not m["es_yo"] and m["id"] != mi_id]
    semanas = cfg["dias_actividad"] / _DIAS_SEMANA
    desde = fecha_corte - timedelta(days=cfg["dias_actividad"])
    compras_recientes: dict[int, int] = defaultdict(int)
    for e in liga.eventos:
        if e["tipo"] == "compra" and desde < e["fecha"] <= fecha_corte:
            compras_recientes[e["comprador_id"]] += 1
    actividad = {m["id"]: compras_recientes[m["id"]] / semanas for m in rivales}
    actividad_media = sum(actividad.values()) / len(actividad) if actividad else 0.0

    mis_puntos = liga.puntos.get(mi_id) if mi_id is not None else None
    if mis_puntos is None:
        mis_puntos = situacion.mis_puntos
    perfiles = {}
    for m in rivales:
        rid = m["id"]
        suyas = [s.log_ratio for s in subastas if s.comprador_id == rid]
        propias = [x for x in suyas if x >= en_masa]
        mu, sigma = _suavizar(propias, mu_liga, sigma_liga, k)
        masa = _proporcion(len(suyas) - len(propias), len(suyas), masa_liga, k)
        puntos = liga.puntos.get(rid)
        perfiles[rid] = PerfilRival(
            manager_id=rid,
            n_compras=len(suyas),
            masa=masa,
            mediana_ratio=math.exp(mu),
            sigma_log=sigma,
            compras_por_semana=actividad[rid],
            necesidades=_necesidades(liga.plantillas_rivales.get(rid), config),
            saldo_flujo=_saldo_flujo(rid, liga, fecha_corte),
            distancia_puntos=puntos - mis_puntos
            if puntos is not None and mis_puntos is not None
            else None,
            confianza=_confianza(len(suyas), k),
            factores=_factores_perfil(
                len(suyas), mu - mu_liga, rid in liga.plantillas_rivales
            ),
        )
    n = len(subastas)
    return ModeloRivales(
        perfiles=perfiles,
        liga_mediana=math.exp(mu_liga),
        liga_sigma=sigma_liga,
        n_subastas=n,
        confianza=_confianza(n, k),
        nombres={m["id"]: m["nombre"] for m in rivales},
        actividad_media=actividad_media,
        ajustes_franja=ajustes,
        liga_masa=masa_liga,
    )


def _proporcion(aciertos: int, n: int, previa: float, k: float) -> float:
    """Proporción suavizada con `k` observaciones ficticias de `previa`."""
    return (aciertos + k * previa) / (n + k) if n + k > 0 else previa


def _factores_perfil(
    n: int, desvio: float, plantilla_conocida: bool
) -> tuple[str, ...]:
    factores = []
    if n == 0:
        factores.append("Sin compras observadas: se usa el sobrepago medio de la liga")
    elif abs(desvio) >= math.log(1.01):
        pct = (math.exp(desvio) - 1) * 100
        factores.append(f"Paga un {pct:+.0f} % respecto a la media de la liga")
    if not plantilla_conocida:
        factores.append("Plantilla desconocida: solo se supone la necesidad base")
    return tuple(factores)


# --- Probabilidad de puja y de ganar ---------------------------------------------


def _referencia(oferta: dict) -> float:
    """Los rivales pujan contra el precio de salida (antes se usaba el valor de hoy,
    que en un tercio de las ofertas difiere de la salida: auditoría 2026-11-19,
    M5-2). La franja de `q_base` sigue eligiéndose con el valor."""
    return oferta["precio_salida"] or oferta.get("valor")


def _ajuste_franja(oferta: dict, modelo: ModeloRivales, config: dict) -> float:
    if not modelo.ajustes_franja:
        return 0.0
    limites = sorted(config["rivales"]["franjas_valor"])
    return modelo.ajustes_franja[bisect_right(limites, _valor_franja(oferta))]


def _valor_franja(oferta: dict) -> float:
    """Con qué se elige la franja de `q_base` y del sobrepago: el valor (como al
    calibrarlas), o la salida si no se sabe."""
    return oferta.get("valor") or oferta["precio_salida"]


def q_base(config: dict, referencia: float | None) -> float:
    """`rivales.q_base`: un número, o uno por franja de `rivales.franjas_valor` (en
    esta liga se puja mucho más por los caros: calibrado con `python main.py
    calibrar`). Sin referencia, la franja más baja."""
    cfg = config["rivales"]
    q = cfg["q_base"]
    if not isinstance(q, list):
        return q
    if referencia is None:
        return q[0]
    return q[min(bisect_right(sorted(cfg["franjas_valor"]), referencia), len(q) - 1)]


def _atractivo(delta_7d: float | None, cfg: dict) -> float:
    """Cuánto multiplica la probabilidad de puja la tendencia de su valor."""
    tope = cfg["tendencia_max"]
    return math.exp(cfg["peso_tendencia"] * max(-tope, min(tope, delta_7d or 0.0)))


def probabilidad_puja(
    perfil: PerfilRival,
    posicion: str | None,
    modelo: ModeloRivales,
    config: dict,
    referencia: float | None = None,
    delta_7d: float | None = None,
) -> float:
    """`q = clip(q_base × actividad_relativa × atractivo × (peso_necesidad ×
    necesidad[pos] + (1 − peso_necesidad)), 0, q_max)`: la probabilidad de que este
    rival puje por un jugador de esa posición y ese valor (`referencia`, que elige la
    franja de `q_base`). `actividad_relativa` = sus compras por semana / las de un
    rival medio, las dos con `suavizado_actividad` compras de más (quien lleva tres
    semanas sin comprar también puede hacerlo); `atractivo`: pujan más por los que
    suben (`delta_7d`, su cambio de valor en 7 días); `necesidad[pos]` =
    `necesidad_base` si la posición se desconoce."""
    cfg = config["rivales"]
    extra = cfg["suavizado_actividad"]
    if modelo.actividad_media + extra > 0:
        relativa = (perfil.compras_por_semana + extra) / (
            modelo.actividad_media + extra
        )
    else:
        relativa = 1.0
    necesidad = perfil.necesidades.get(posicion, cfg["necesidad_base"])
    peso = cfg["peso_necesidad"]
    q = q_base(config, referencia) * relativa * (peso * necesidad + (1 - peso))
    q *= _atractivo(delta_7d, cfg)
    return min(max(q, 0.0), cfg["q_max"])


def probabilidades_puja(
    oferta: dict, modelo: ModeloRivales, config: dict
) -> dict[int, float]:
    """`q` de cada rival por la oferta (`posicion`, `vendedor_id` y `delta_pct_7d`
    opcionales en el dict). Quien vende el jugador no puja por él."""
    posicion = oferta.get("posicion")
    vendedor = oferta.get("vendedor_id")
    referencia = _valor_franja(oferta)
    delta_7d = oferta.get("delta_pct_7d")
    return {
        rid: probabilidad_puja(perfil, posicion, modelo, config, referencia, delta_7d)
        for rid, perfil in modelo.perfiles.items()
        if rid != vendedor
    }


def _cdf(
    x: float,
    salida: float,
    mu: float,
    sigma: float,
    masa: float,
    margen: float,
    umbral: float = 0.0,
) -> float:
    """P(la puja del rival queda por debajo de `x`, que gana). Mezcla: con `masa`, la
    salida o unos euros más (se le gana con `x ≥ salida + margen`; un empate a la
    salida se da por perdido, no se conoce la regla de Mister); si no, una lognormal
    de `x / salida` de mediana `exp(mu)` truncada en `umbral` (la cola se estima solo
    con las compras por encima de la salida + `umbral`: nadie de ella pujó menos)."""
    if x <= salida:
        return 0.0
    gana_masa = masa if x >= salida + margen else 0.0
    return gana_masa + (1 - masa) * _cola(math.log(x / salida), mu, sigma, umbral)


def _cola(log_ratio: float, mu: float, sigma: float, umbral: float) -> float:
    """P(cola ≤ ratio) para una lognormal truncada por debajo en `log(1 + umbral)`."""
    corte = math.log(1 + umbral)
    if log_ratio <= corte:
        return 0.0
    if sigma <= 0:
        return 1.0 if log_ratio >= mu else 0.0
    normal = NormalDist(mu, sigma)
    base = normal.cdf(corte)
    if base >= 1:
        return 1.0
    return (normal.cdf(log_ratio) - base) / (1 - base)


def _rivales_de_puja(
    oferta: dict, modelo: ModeloRivales, config: dict
) -> list[tuple[float, float, float, float, float]]:
    """`(q, mu, sigma, masa, margen)` de cada rival que puede pujar (q > 0), con `mu`
    ya ajustado por la franja de valor."""
    ajuste = _ajuste_franja(oferta, modelo, config)
    qs = probabilidades_puja(oferta, modelo, config)
    margen = config["rivales"]["margen_masa"]
    umbral = config["rivales"]["umbral_masa"]
    return [
        (
            q,
            math.log(modelo.perfiles[rid].mediana_ratio) + ajuste,
            modelo.perfiles[rid].sigma_log,
            modelo.perfiles[rid].masa,
            margen,
            umbral,
        )
        for rid, q in qs.items()
        if q > 0
    ]


def _p_maximo_hasta(x: float, referencia: float, rivales: list) -> float:
    p = 1.0
    for q, mu, sigma, masa, margen, umbral in rivales:
        p *= 1 - q + q * _cdf(x, referencia, mu, sigma, masa, margen, umbral)
    return p


@dataclass(frozen=True, slots=True)
class PujasOferta:
    """Los rivales de una oferta calculados una vez: `probabilidades` (q de cada rival
    que puede pujar, sin el vendedor) y `rivales` (`(q, mu, sigma)` de los de q > 0).
    Sirve para evaluar muchas pujas `x` y las demás cifras de M5 sin repetirlo."""

    referencia: float
    probabilidades: dict[int, float]
    rivales: list[tuple[float, float, float]]

    def p_ganar(self, x: float) -> float:
        return _p_maximo_hasta(x, self.referencia, self.rivales)


def preparar(oferta: dict, modelo: ModeloRivales, config: dict) -> PujasOferta:
    return PujasOferta(
        _referencia(oferta),
        probabilidades_puja(oferta, modelo, config),
        _rivales_de_puja(oferta, modelo, config),
    )


def p_ganar(oferta: dict, x: int, modelo: ModeloRivales, config: dict) -> float:
    """`P(gano | puja = x) = Π_i (1 − q_i + q_i × F_i(x))`: cada rival puja con
    probabilidad `q_i` y, si puja, lo hace según la mezcla de `_cdf` (masa en la
    salida y cola lognormal). Crece con `x` y queda entre `Π(1 − q_i)` (nadie puja)
    y 1."""
    return preparar(oferta, modelo, config).p_ganar(x)


def pujas_rivales_esperadas(
    oferta: dict,
    modelo: ModeloRivales,
    config: dict,
    preparada: PujasOferta | None = None,
) -> tuple[int, int]:
    """`(p50, p80)` de la mejor puja rival SI alguno puja: cuantiles de la
    distribución del máximo, por bisección. `(0, 0)` si nadie puede pujar."""
    preparada = preparada or preparar(oferta, modelo, config)
    referencia, rivales = preparada.referencia, preparada.rivales
    nadie = math.prod(1 - r[0] for r in rivales)
    if not rivales or nadie >= 1:
        return 0, 0
    techo = max(
        referencia * math.exp(mu + _SIGMAS_COLA * sigma)
        for _, mu, sigma, _, _, _ in rivales
    )

    def cuantil(p: float) -> int:
        objetivo = nadie + p * (1 - nadie)
        bajo, alto = 0.0, techo
        for _ in range(_ITERACIONES_BISECCION):
            medio = (bajo + alto) / 2
            if _p_maximo_hasta(medio, referencia, rivales) < objetivo:
                bajo = medio
            else:
                alto = medio
        return round(alto)

    return cuantil(0.5), cuantil(0.8)


def rival_mas_probable(
    oferta: dict,
    modelo: ModeloRivales,
    config: dict,
    preparada: PujasOferta | None = None,
) -> tuple[int, float] | None:
    """`(manager_id, q)` del rival con más probabilidad de pujar; None si no hay."""
    qs = (preparada or preparar(oferta, modelo, config)).probabilidades
    if not qs:
        return None
    rid = max(qs, key=lambda r: (qs[r], -r))
    return rid, qs[rid]


def rivales_esperados(
    oferta: dict,
    modelo: ModeloRivales,
    config: dict,
    preparada: PujasOferta | None = None,
) -> float:
    """Número esperado de rivales que pujan: Σ q_i."""
    qs = (preparada or preparar(oferta, modelo, config)).probabilidades
    return sum(qs.values())


def sobrepago_tipico(oferta: dict, modelo: ModeloRivales, config: dict) -> float | None:
    """Lo que la liga suele pagar sobre el precio de salida por jugadores de esa
    franja (0,12 = +12 %): la mediana de la mezcla. Con más de la mitad de las
    compras a la salida, 0 (antes daba la media de la cola, un +10 % que no se
    paga casi nunca: auditoría 2026-11-19). None si no hay ninguna subasta."""
    if modelo.n_subastas == 0:
        return None
    masa = modelo.liga_masa
    if masa >= 0.5:
        return 0.0
    ajuste = _ajuste_franja(oferta, modelo, config)
    mu = math.log(modelo.liga_mediana) + ajuste
    sigma = modelo.liga_sigma
    if sigma <= 0:
        return math.exp(mu) - 1
    # La mediana de la mezcla, con la cola truncada en el umbral de la masa.
    normal = NormalDist(mu, sigma)
    base = normal.cdf(math.log(1 + config["rivales"]["umbral_masa"]))
    t = (0.5 - masa) / (1 - masa)
    return math.exp(normal.inv_cdf(min(base + t * (1 - base), 1 - 1e-12))) - 1


def valor_defensivo(
    oferta: dict,
    ep_h: float,
    euros_por_punto: int,
    modelo: ModeloRivales,
    config: dict,
    preparada: PujasOferta | None = None,
) -> Defensa | None:
    """Lo que vale para mí quitarle el jugador a un rival directo.

    Rival directo: a `distancia_rival_directo` puntos o menos de mí (por delante o por
    detrás) y que necesita la posición (su necesidad supera la base). Entre ellos, el
    de mayor `q` por ese jugador. `valor = factor_defensivo × q × EP_H × €/punto`: los
    puntos que le quitas valen menos que los míos. None si no hay ninguno."""
    cfg = config["rivales"]
    posicion = oferta.get("posicion")
    if ep_h <= 0:
        return None
    qs = (preparada or preparar(oferta, modelo, config)).probabilidades
    candidatos = [
        (qs[rid], rid, p.distancia_puntos)
        for rid, p in modelo.perfiles.items()
        if rid in qs
        and es_rival_directo(p.distancia_puntos, config)
        and p.necesidades.get(posicion, 0.0) > cfg["necesidad_base"]
    ]
    if not candidatos:
        return None
    q, rid, distancia = max(candidatos, key=lambda c: (c[0], -c[1]))
    valor = round(cfg["factor_defensivo"] * q * ep_h * euros_por_punto)
    return Defensa(rid, q, distancia, valor) if valor > 0 else None


def resumen_modelo(modelo: ModeloRivales) -> dict:
    """Resumen para guardar en los `inputs` (JSON): por ID de manager, sin nombres."""
    return {
        "liga": {
            "mediana_ratio": modelo.liga_mediana,
            "sigma_log": modelo.liga_sigma,
            "masa": modelo.liga_masa,
            "n_subastas": modelo.n_subastas,
            "confianza": modelo.confianza,
        },
        "rivales": {
            rid: {
                "n_compras": p.n_compras,
                "mediana_ratio": p.mediana_ratio,
                "sigma_log": p.sigma_log,
                "masa": p.masa,
                "compras_por_semana": p.compras_por_semana,
                "necesidades": p.necesidades,
                "saldo_flujo": p.saldo_flujo,
                "distancia_puntos": p.distancia_puntos,
                "confianza": p.confianza,
            }
            for rid, p in modelo.perfiles.items()
        },
    }
