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
    """Ficha de un rival. `mediana_ratio` y `sigma_log` describen cuánto sobrepaga
    (lognormal de `precio / valor`) ya suavizados hacia la liga; `necesidades` va de
    0 (nada especial) a 1; `saldo_flujo` es relativo (ver `_saldo_flujo`)."""

    manager_id: int
    n_compras: int  # subastas observadas con valor (las que informan del sobrepago)
    mediana_ratio: float
    sigma_log: float
    compras_por_semana: float
    necesidades: dict[str, float]
    saldo_flujo: int | None
    distancia_puntos: int | None  # sus puntos − los míos; positivo = va por delante
    confianza: float
    factores: tuple[str, ...] = ()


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
    valor`, siendo `valor` el del día (Madrid) anterior al del evento o, si falta, el
    más reciente anterior. Sin valor anterior, la compra se descarta."""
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
        if i < 0 or precios[i] <= 0:
            continue
        subastas.append(
            Subasta(
                comprador,
                e["jugador_id"],
                e["fecha"],
                e["precio"],
                precios[i],
                math.log(e["precio"] / precios[i]),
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
    logs_liga = [s.log_ratio for s in subastas]
    mu_liga, sigma_liga = _suavizar(logs_liga, mu_defecto, sigma_defecto, k)

    limites = sorted(cfg["franjas_valor"])
    ajustes: tuple[float, ...] = ()
    if limites:
        franjas: dict[int, list[float]] = defaultdict(list)
        for s in subastas:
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
        propias = [s.log_ratio for s in subastas if s.comprador_id == rid]
        mu, sigma = _suavizar(propias, mu_liga, sigma_liga, k)
        puntos = liga.puntos.get(rid)
        perfiles[rid] = PerfilRival(
            manager_id=rid,
            n_compras=len(propias),
            mediana_ratio=math.exp(mu),
            sigma_log=sigma,
            compras_por_semana=actividad[rid],
            necesidades=_necesidades(liga.plantillas_rivales.get(rid), config),
            saldo_flujo=_saldo_flujo(rid, liga, fecha_corte),
            distancia_puntos=puntos - mis_puntos
            if puntos is not None and mis_puntos is not None
            else None,
            confianza=_confianza(len(propias), k),
            factores=_factores_perfil(
                len(propias), mu - mu_liga, rid in liga.plantillas_rivales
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
    )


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
    return oferta.get("valor") or oferta["precio_salida"]


def _ajuste_franja(oferta: dict, modelo: ModeloRivales, config: dict) -> float:
    if not modelo.ajustes_franja:
        return 0.0
    limites = sorted(config["rivales"]["franjas_valor"])
    return modelo.ajustes_franja[bisect_right(limites, _referencia(oferta))]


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


def probabilidad_puja(
    perfil: PerfilRival,
    posicion: str | None,
    modelo: ModeloRivales,
    config: dict,
    referencia: float | None = None,
) -> float:
    """`q = clip(q_base × actividad_relativa × (peso_necesidad × necesidad[pos] +
    (1 − peso_necesidad)), 0, q_max)`: la probabilidad de que este rival puje por un
    jugador de esa posición y ese valor (`referencia`, que elige la franja de
    `q_base`). `actividad_relativa` = sus compras por semana / las de un rival medio
    (1 si nadie ha comprado); `necesidad[pos]` = `necesidad_base` si la posición se
    desconoce."""
    cfg = config["rivales"]
    if modelo.actividad_media > 0:
        relativa = perfil.compras_por_semana / modelo.actividad_media
    else:
        relativa = 1.0
    necesidad = perfil.necesidades.get(posicion, cfg["necesidad_base"])
    peso = cfg["peso_necesidad"]
    q = q_base(config, referencia) * relativa * (peso * necesidad + (1 - peso))
    return min(max(q, 0.0), cfg["q_max"])


def probabilidades_puja(
    oferta: dict, modelo: ModeloRivales, config: dict
) -> dict[int, float]:
    """`q` de cada rival por la oferta (`posicion` y `vendedor_id` opcionales en el
    dict). Quien vende el jugador no puja por él."""
    posicion = oferta.get("posicion")
    vendedor = oferta.get("vendedor_id")
    referencia = _referencia(oferta)
    return {
        rid: probabilidad_puja(perfil, posicion, modelo, config, referencia)
        for rid, perfil in modelo.perfiles.items()
        if rid != vendedor
    }


def _cdf(x: float, referencia: float, mu: float, sigma: float) -> float:
    """P(puja ≤ x) para una puja lognormal de mediana `referencia × exp(mu)`."""
    if x <= 0:
        return 0.0
    z = math.log(x / referencia) - mu
    if sigma <= 0:
        return 1.0 if z >= 0 else 0.0
    return 0.5 * (1 + math.erf(z / (sigma * math.sqrt(2))))


def _rivales_de_puja(
    oferta: dict, modelo: ModeloRivales, config: dict
) -> list[tuple[float, float, float]]:
    """`(q, mu, sigma)` de cada rival que puede pujar (q > 0), con `mu` ya ajustado
    por la franja de valor."""
    ajuste = _ajuste_franja(oferta, modelo, config)
    qs = probabilidades_puja(oferta, modelo, config)
    return [
        (
            q,
            math.log(modelo.perfiles[rid].mediana_ratio) + ajuste,
            modelo.perfiles[rid].sigma_log,
        )
        for rid, q in qs.items()
        if q > 0
    ]


def _p_maximo_hasta(x: float, referencia: float, rivales: list) -> float:
    p = 1.0
    for q, mu, sigma in rivales:
        p *= 1 - q + q * _cdf(x, referencia, mu, sigma)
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
    probabilidad `q_i` y, si puja, lo hace según una lognormal de mediana
    `valor × mediana_ratio_i` y σ `sigma_log_i`. Crece con `x` y queda entre
    `Π(1 − q_i)` (nadie puja) y 1."""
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
    nadie = math.prod(1 - q for q, _, _ in rivales)
    if not rivales or nadie >= 1:
        return 0, 0
    techo = max(
        referencia * math.exp(mu + _SIGMAS_COLA * sigma) for _, mu, sigma in rivales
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
    """Fracción sobre el valor que la liga suele pagar por jugadores de esa franja
    (0,12 = +12 %). None si no hay ninguna subasta observada."""
    if modelo.n_subastas == 0:
        return None
    ajuste = _ajuste_franja(oferta, modelo, config)
    return modelo.liga_mediana * math.exp(ajuste) - 1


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
            "n_subastas": modelo.n_subastas,
            "confianza": modelo.confianza,
        },
        "rivales": {
            rid: {
                "n_compras": p.n_compras,
                "mediana_ratio": p.mediana_ratio,
                "sigma_log": p.sigma_log,
                "compras_por_semana": p.compras_por_semana,
                "necesidades": p.necesidades,
                "saldo_flujo": p.saldo_flujo,
                "distancia_puntos": p.distancia_puntos,
                "confianza": p.confianza,
            }
            for rid, p in modelo.perfiles.items()
        },
    }
