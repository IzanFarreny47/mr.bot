"""D1: recomendaciones de puja en el mercado (plan C.4). Pura.

Para cada oferta: valor justo para mí, puja máxima (con margen, recorte por poca
confianza y los límites de saldo y exposición), puja sugerida que maximiza el beneficio
esperado y clasificación. Después, entre las buenas, la combinación que cabe en el saldo
y en las plazas libres (mochila exacta). La competencia sale de `competencia.p_ganar`,
que con el modelo de rivales (M5) usa los datos de la liga; M5 también aporta el valor
defensivo (quitarle un jugador a un rival directo) y las pujas rivales esperadas.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from logic import competencia, rivals
from logic.features import Features, FeaturesJugador, Situacion
from logic.formato import coma, millones, mult, pct
from logic.plan import PlanDia
from logic.risk import PrediccionRiesgo, motivos
from logic.rivals import ModeloRivales
from logic.rules import saldo_proyectado, tope_exposicion, validar_pujas
from logic.saldo import inicio_que_importa, mercados_antes_de_jornada
from logic.tipos import Factor, Recomendacion, principales
from logic.valuation import (
    PerfilJugador,
    PrecioPunto,
    Valoracion,
    ep_horizonte,
    jornadas_de_puja,
    mejor_once,
    valor_para_mi,
)
from logic.ventas import (
    coste_plan_venta,
    fuerza_calendario,
    plan_financiacion,
    precio_venta_esperado,
)

CLARA = "clara"
INTERESANTE = "interesante"
NO = "no"
SIN_TIPO = (
    "oportunidad"  # compra por debajo de su valor sin ser de ningún tipo concreto
)


@dataclass(frozen=True, slots=True)
class Compra:
    """Una oferta del mercado evaluada, con una puja posible."""

    jugador_id: int
    nombre: str
    posicion: str
    vendedor_id: int | None
    precio_salida: int
    valor_justo: int
    puja_maxima: int
    puja_sugerida: int
    p_ganar: float
    beneficio: float  # esperado, en euros
    clasificacion: str  # clara | interesante | no
    tipos: tuple[str, ...]  # el primero es el principal
    confianza: float
    factores: tuple[Factor, ...]
    # M5: mejor puja rival (si puja alguno), rival más probable y valor defensivo.
    rivales_p50: int | None = None
    rivales_p80: int | None = None
    rival_probable: int | None = None
    rivales_esperados: float = 0.0
    valor_defensivo: int = 0
    # M4: riesgo del jugador (0-1), fracción que recorta la puja máxima y su frase
    # (None si el recorte no llega al 1 %).
    riesgo: float = 0.0
    recorte_riesgo: float = 0.0
    texto_riesgo: str | None = None
    cambio_7d: float = 0.0  # M3: cambio de valor esperado en 7 días (fracción)
    cierra: str | None = None  # cuándo se resuelve la oferta (ISO)
    no_llega: bool = False  # se resuelve con la próxima jornada ya empezada


@dataclass(frozen=True, slots=True)
class ResultadoCompras:
    recomendaciones: tuple[Recomendacion, ...]  # las pujas o un único "no_pujar"
    pujas: tuple[Recomendacion, ...]  # solo las pujas (vacío si no se puja)
    alertas: tuple[str, ...]
    inputs: dict
    financiado: int = 0  # euros de las pujas que se pagan vendiendo (D6 lo cubre)
    coste_venta: float = 0.0  # lo que se pierde con esas ventas


def rejilla_pujas(precio_salida: int, puja_maxima: int, paso: int) -> list[int]:
    """Importes posibles: el precio de salida y los múltiplos del paso por encima,
    hasta la puja máxima."""
    if puja_maxima < precio_salida:
        return []
    primero = (precio_salida // paso + 1) * paso
    return [precio_salida, *range(primero, puja_maxima + 1, paso)]


def mejor_puja(
    oferta: dict,
    valor_justo: int,
    puja_maxima: int,
    config: dict,
    modelo: ModeloRivales | None = None,
    preparada: rivals.PujasOferta | None = None,
) -> tuple[int, float, float] | None:
    """`(puja, p_ganar, beneficio)` de la `x` de la rejilla que maximiza
    `p_ganar(x) × (valor_justo − x)`; a igualdad, la más barata. `preparada`: los
    rivales de la oferta, si ya se calcularon."""
    mejor: tuple[int, float, float] | None = None
    paso = config["mercado"]["paso_puja"]
    p_ganar = competencia.preparar(oferta, config, modelo, preparada)
    for x in rejilla_pujas(oferta["precio_salida"], puja_maxima, paso):
        p = p_ganar(x)
        beneficio = p * (valor_justo - x)
        if mejor is None or beneficio > mejor[2]:
            mejor = (x, p, beneficio)
    return mejor


def clasificar(beneficio: float, config: dict) -> str:
    cfg = config["mercado"]
    if beneficio >= cfg["umbral_compra_clara"]:
        return CLARA
    if beneficio >= cfg["umbral_interesante"]:
        return INTERESANTE
    return NO


def _tipos(
    perfil: PerfilJugador,
    valoracion: Valoracion,
    j: FeaturesJugador,
    features: Features,
    precio: PrecioPunto,
    config: dict,
) -> list[tuple[str, float]]:
    """Tipos de compra con su aporte en euros, de mayor a menor aporte. A igualdad
    manda el orden: puntuar, vuelta_lesion, calendario, especulativa."""
    cfg = config["mercado"]
    valor = perfil.valor
    tipos: list[tuple[str, float]] = []
    puntua = valoracion.ep_marginal_h >= cfg["umbral_ep_puntuar"]
    if puntua:
        tipos.append(("puntuar", float(valoracion.valor_puntos)))
    revaloriza = valor > 0 and perfil.delta_7d / valor >= cfg["umbral_revalorizacion"]
    if (
        j.estado_externo in ("lesion", "duda")
        and (j.pct_titular_ult or 0) >= cfg["umbral_titular_vuelta"]
        and (j.dist_max or 0) > cfg["umbral_revalorizacion"]
    ):
        ganancia = valoracion.valor_puntos + max(0, perfil.delta_7d)
        tipos.append(("vuelta_lesion", float(ganancia)))
    calendario = fuerza_calendario(j, features, config)
    # Fuerza > 1: la posición puntúa más que su media contra ese rival (rival fácil).
    if calendario and calendario[0] >= 1 + cfg["margen_calendario"]:
        tipos.append(("calendario", float(valoracion.valor_puntos)))
    if revaloriza and not puntua:
        tipos.append(("especulativa", float(perfil.delta_7d)))
    return sorted(tipos, key=lambda t: -t[1])


def _es_capitan(
    perfil: PerfilJugador, mi_plantilla: list[PerfilJugador], k: int, config: dict
) -> float | None:
    """Multiplicador si con él mi mejor once de la jornada `k` lo hace capitán."""
    once = mejor_once([*mi_plantilla, perfil], k, config)
    if once is not None and once.capitan_id == perfil.jugador_id:
        return once.multiplicador
    return None


def _factores(
    perfil: PerfilJugador,
    valoracion: Valoracion,
    precio: PrecioPunto,
    oferta: dict,
    multiplicador: float | None,
    recorte: float,
    primera: int,
    config: dict,
    extra: tuple[Factor, ...] = (),
) -> tuple[Factor, ...]:
    factores: list[Factor] = list(extra)
    marginal = valoracion.ep_marginal_h
    if round(marginal, 1) != 0:
        factores.append(
            Factor(
                f"{coma(marginal, signo=True)} pts esperados en tu once en las "
                f"próximas {config['horizonte_jornadas']} jornadas",
                valoracion.valor_puntos,
            )
        )
    if multiplicador is not None:
        extra = (multiplicador - 1) * (
            perfil.eps[primera] if primera < len(perfil.eps) else 0.0
        )
        factores.append(
            Factor(
                f"Podría ser tu capitán {mult(multiplicador)}",
                extra * precio.euros_por_punto,
            )
        )
    cambio = perfil.delta_7d / perfil.valor if perfil.valor > 0 else 0.0
    bajada = None
    if cambio >= config["mercado"]["umbral_revalorizacion"]:
        factores.append(
            Factor(
                f"Se espera que suba un {pct(cambio)} esta semana",
                perfil.delta_7d,
            )
        )
    elif cambio <= -config["mercado"]["umbral_revalorizacion"]:
        # Va aparte: recomendar comprar a uno en rojo sin decirlo despista.
        bajada = Factor(
            f"Ojo: se espera que baje un {pct(-cambio)} esta semana",
            perfil.delta_7d,
        )
    salida = oferta["precio_salida"]
    if 0 < salida < valoracion.valor_justo:
        por_debajo = 1 - salida / valoracion.valor_justo
        factores.append(
            Factor(
                f"Precio de salida un {pct(por_debajo)} por debajo de su valor para ti",
                valoracion.valor_justo - salida,
            )
        )
    if recorte:
        factores.append(
            Factor(
                "Pocos datos: puja máxima recortada un "
                f"{pct(config['mercado']['recorte_confianza'])}",
                -recorte,
            )
        )
    if bajada is None:
        return principales(factores)
    return (*principales(factores, 3), bajada)


def _factores_rivales(
    oferta: dict,
    defensa: rivals.Defensa | None,
    p50: int,
    modelo: ModeloRivales,
    config: dict,
    preparada: rivals.PujasOferta | None = None,
) -> tuple[Factor, ...]:
    """Factores de M5: sobrepago típico, rivales que probablemente pujan y defensiva."""
    factores: list[Factor] = []
    referencia = oferta["precio_salida"] or oferta.get("valor")
    sobrepago = rivals.sobrepago_tipico(oferta, modelo, config)
    if sobrepago is not None:
        if sobrepago < 0.005:
            texto = "Los rivales suelen pagar el precio de salida (o unos euros más)"
        else:
            texto = (
                f"Los rivales suelen pagar un {sobrepago * 100:+.0f} % sobre el "
                "precio de salida por jugadores así"
            )
        factores.append(Factor(texto, -sobrepago * referencia))
    n = round(rivals.rivales_esperados(oferta, modelo, config, preparada))
    if n >= 1:
        texto = (
            "Probablemente puje 1 rival"
            if n == 1
            else f"Probablemente pujen {n} rivales"
        )
        factores.append(Factor(texto, -max(0, p50 - oferta["precio_salida"])))
    if defensa is not None:
        rival = modelo.nombres.get(defensa.rival_id, f"el manager {defensa.rival_id}")
        factores.append(
            Factor(
                f"Le quitas a {rival} (a {abs(defensa.distancia_puntos)} pts de ti) "
                f"un {oferta['posicion']} que necesita",
                defensa.valor,
            )
        )
    return tuple(factores)


def evaluar_oferta(
    oferta: dict,
    perfil: PerfilJugador,
    j: FeaturesJugador,
    features: Features,
    mi_plantilla: list[PerfilJugador],
    precio: PrecioPunto,
    limite: int,
    config: dict,
    modelo: ModeloRivales | None = None,
    riesgo: PrediccionRiesgo | None = None,
) -> Compra | dict:
    """La compra evaluada o, si no hay puja posible, un dict con el porqué (para el
    contexto del informe). `limite` es el menor de saldo disponible y exposición.
    Con `modelo` (M5) la competencia sale de los datos de la liga y se suma el valor
    defensivo al valor justo. Con `riesgo` (M4) la puja máxima se multiplica por
    `1 − riesgo.lambda × riesgo.total`."""
    cfg = config["mercado"]
    cierre = oferta.get("fecha_cierre")
    cierra = cierre.isoformat() if cierre else None
    oferta = {**oferta, "posicion": j.posicion, "delta_pct_7d": j.delta_pct_7d}
    ks = jornadas_de_puja(features, cierre, config)
    primera = ks[0] if ks is not None else 0
    valoracion = valor_para_mi(perfil, mi_plantilla, precio, config, ks)
    defensa = None
    preparada = rivals.preparar(oferta, modelo, config) if modelo is not None else None
    if modelo is not None:
        defensa = rivals.valor_defensivo(
            oferta,
            ep_horizonte(perfil, config, ks),
            precio.euros_por_punto,
            modelo,
            config,
            preparada,
        )
    if defensa is not None:
        valoracion = replace(
            valoracion, valor_justo=valoracion.valor_justo + defensa.valor
        )
    sin_recorte = valoracion.valor_justo * (1 - cfg["margen_seguridad"])
    recortada = perfil.confianza < cfg["umbral_confianza"]
    maxima_confianza = (
        sin_recorte * (1 - cfg["recorte_confianza"]) if recortada else sin_recorte
    )
    recorte_riesgo = config["riesgo"]["lambda"] * riesgo.total if riesgo else 0.0
    maxima = maxima_confianza * (1 - recorte_riesgo)
    texto_riesgo = None
    if riesgo is not None and round(recorte_riesgo * 100) >= 1:
        texto_riesgo = (
            f"Riesgo alto ({', '.join(motivos(riesgo, config))}): "
            f"puja máxima −{recorte_riesgo * 100:.0f} %"
        )
    puja_maxima = int(min(maxima, limite))
    salida = oferta["precio_salida"]
    mejor = mejor_puja(
        oferta, valoracion.valor_justo, puja_maxima, config, modelo, preparada
    )
    if mejor is None:
        if salida >= valoracion.valor_justo:
            motivo = "El precio de salida supera lo que vale para ti"
        elif maxima < salida:
            # Vale más que la salida, pero no lo bastante para cubrir los márgenes.
            motivo = (
                "Vale poco más que la salida: con los márgenes de seguridad"
                f" pagarías como mucho {millones(maxima)}"
            )
        else:
            motivo = "No te llega el saldo o el límite por jugador"
        return {
            "jugador_id": perfil.jugador_id,
            "nombre": j.nombre,
            "posicion": j.posicion,
            "precio_salida": salida,
            "valor_justo": valoracion.valor_justo,
            "puja_maxima": puja_maxima,
            "maximo_valor": int(maxima),
            "cierra": cierra,
            "motivo": motivo,
        }
    puja, p, beneficio = mejor
    tipos = _tipos(perfil, valoracion, j, features, precio, config)
    if defensa is not None:
        tipos = sorted(
            [*tipos, ("defensiva", float(defensa.valor))], key=lambda t: -t[1]
        )
    p50 = p80 = None
    probable = None
    esperados = 0.0
    extra: tuple[Factor, ...] = ()
    if modelo is not None and modelo.perfiles:
        p50, p80 = rivals.pujas_rivales_esperadas(oferta, modelo, config, preparada)
        masprobable = rivals.rival_mas_probable(oferta, modelo, config, preparada)
        probable = masprobable[0] if masprobable else None
        esperados = rivals.rivales_esperados(oferta, modelo, config, preparada)
        extra = _factores_rivales(oferta, defensa, p50, modelo, config, preparada)
    recorte = int(sin_recorte - maxima_confianza) if recortada else 0
    if texto_riesgo is not None:
        extra = (
            *extra,
            Factor(texto_riesgo, -float(maxima_confianza - maxima)),
        )
    return Compra(
        jugador_id=perfil.jugador_id,
        nombre=j.nombre,
        posicion=j.posicion,
        vendedor_id=oferta.get("vendedor_id"),
        precio_salida=salida,
        valor_justo=valoracion.valor_justo,
        puja_maxima=puja_maxima,
        puja_sugerida=puja,
        p_ganar=p,
        beneficio=beneficio,
        clasificacion=clasificar(beneficio, config),
        tipos=tuple(t for t, _ in tipos) or (SIN_TIPO,),
        confianza=perfil.confianza,
        factores=_factores(
            perfil,
            valoracion,
            precio,
            oferta,
            _es_capitan(perfil, mi_plantilla, primera, config),
            recorte,
            primera,
            config,
            extra,
        ),
        rivales_p50=p50,
        rivales_p80=p80,
        rival_probable=probable,
        rivales_esperados=esperados,
        valor_defensivo=defensa.valor if defensa else 0,
        riesgo=riesgo.total if riesgo else 0.0,
        recorte_riesgo=recorte_riesgo,
        texto_riesgo=texto_riesgo,
        cambio_7d=perfil.delta_7d / perfil.valor if perfil.valor > 0 else 0.0,
        cierra=cierra,
        no_llega=primera > int(features.jornada_en_curso),
    )


def elegir_combinacion(
    compras: list[Compra], disponible: int, plazas: int, paso: int
) -> list[Compra]:
    """Subconjunto que maximiza Σ beneficio con Σ puja_sugerida ≤ `disponible` y a lo
    sumo `plazas` pujas (contando que se ganan todas). Mochila exacta por programación
    dinámica en unidades de `paso`; cada puja se redondea hacia arriba, así que lo que
    cabe en unidades cabe en euros. "Ninguna" es una solución válida."""
    if not compras or plazas <= 0 or disponible <= 0:
        return []
    pesos = [-(-c.puja_sugerida // paso) for c in compras]
    maximo = min(plazas, len(compras))
    # Con a lo sumo `maximo` pujas no se puede gastar más que las más caras juntas.
    capacidad = min(disponible // paso, sum(sorted(pesos, reverse=True)[:maximo]))
    ancho = capacidad + 1
    # mejor[k][c]: mayor beneficio con a lo sumo k pujas y c unidades de coste.
    mejor = [[0.0] * ancho for _ in range(maximo + 1)]
    toma = [bytearray((maximo + 1) * ancho) for _ in compras]
    for i, compra in enumerate(compras):
        peso = pesos[i]
        for k in range(maximo, 0, -1):
            fila, anterior = mejor[k], mejor[k - 1]
            for c in range(peso, ancho):
                con = anterior[c - peso] + compra.beneficio
                if con > fila[c]:
                    fila[c] = con
                    toma[i][k * ancho + c] = 1
    elegidas: list[Compra] = []
    k, c = maximo, capacidad
    for i in range(len(compras) - 1, -1, -1):
        if toma[i][k * ancho + c]:
            elegidas.append(compras[i])
            k -= 1
            c -= pesos[i]
    return sorted(elegidas, key=lambda x: -x.beneficio)


def _recomendacion_puja(compra: Compra, tope: int) -> Recomendacion:
    return Recomendacion(
        tipo="puja",
        accion="pujar",
        jugador_id=compra.jugador_id,
        importe=compra.puja_sugerida,
        score=compra.beneficio,
        confianza=compra.confianza,
        factores=compra.factores,
        detalle={
            "nombre": compra.nombre,
            "posicion": compra.posicion,
            "puja_maxima": compra.puja_maxima,
            "valor_justo": compra.valor_justo,
            "p_ganar": compra.p_ganar,
            "clasificacion": compra.clasificacion,
            "tipos": list(compra.tipos),
            "precio_salida": compra.precio_salida,
            "vendedor": compra.vendedor_id,
            "tope_exposicion": tope,
            "pujas_rivales_p50": compra.rivales_p50,
            "pujas_rivales_p80": compra.rivales_p80,
            "rival_probable": compra.rival_probable,
            "rivales_esperados": compra.rivales_esperados,
            "valor_defensivo": compra.valor_defensivo,
            "riesgo": compra.riesgo,
            "recorte_riesgo": compra.recorte_riesgo,
            "texto_riesgo": compra.texto_riesgo,
            "cambio_7d": compra.cambio_7d,
            "no_llega": compra.no_llega,
            "cierra": compra.cierra,
        },
    )


def _no_pujar(motivo: str, confianza: float) -> Recomendacion:
    return Recomendacion(
        tipo="mercado",
        accion="no_pujar",
        jugador_id=None,
        importe=None,
        score=0.0,
        confianza=confianza,
        factores=(Factor(motivo, 0.0),),
        detalle={"motivo": motivo},
    )


def _contexto(compra: Compra) -> dict:
    """Una compra evaluada que no se recomienda, con el porqué de verdad: o no llega
    al umbral, o llega pero no entra en el conjunto (dinero, plazas u otra mejor). Antes
    todas decían "no llega al umbral" (auditoría 2026-11-19, D-7)."""
    if compra.clasificacion == NO:
        motivo = "Su beneficio esperado no llega al umbral de interés"
    else:
        motivo = "Compensa, pero no cabe con las elegidas (dinero, plazas u otra mejor)"
    return {
        "jugador_id": compra.jugador_id,
        "nombre": compra.nombre,
        "posicion": compra.posicion,
        "precio_salida": compra.precio_salida,
        "valor_justo": compra.valor_justo,
        "puja_maxima": compra.puja_maxima,
        "beneficio": round(compra.beneficio),
        "cierra": compra.cierra,
        "motivo": motivo,
    }


def _elegir_en_conjunto(
    buenas: list[Compra],
    evaluar,
    perfiles: dict[int, PerfilJugador],
    mi_plantilla: list[PerfilJugador],
    disponible: int,
    plazas: int,
    paso: int,
) -> list[Compra]:
    """Mochila con las compras valoradas en conjunto, no una a una.

    Cada compra se valora por separado contra mi plantilla: si elijo varias, todas
    cuentan, por ejemplo, con ser mi capitán x3, y solo una puede serlo. Se revalúa
    cada elegida como si las anteriores ya fueran mías (de más a menos beneficio),
    se quitan las que dejan de merecer la pena y se repite hasta que nada cambia.
    Los valores solo bajan, así que termina.
    """
    candidatas = {c.jugador_id: c for c in buenas}
    # `evaluar` depende solo del jugador y de qué plantilla es: se repite entre rondas,
    # y con mi plantilla sin cambios ya está hecha (`buenas`).
    hechas: dict[tuple[int, frozenset[int]], Compra | dict] = {
        (c.jugador_id, frozenset(p.jugador_id for p in mi_plantilla)): c for c in buenas
    }
    elegidas: list[Compra] = []
    for _ in range(len(buenas) + 1):
        elegidas = elegir_combinacion(
            list(candidatas.values()), disponible, plazas, paso
        )
        plantilla = list(mi_plantilla)
        revaluadas: list[Compra] = []
        cambios = False
        for compra in sorted(elegidas, key=lambda c: -c.beneficio):
            clave = (compra.jugador_id, frozenset(p.jugador_id for p in plantilla))
            if clave not in hechas:
                hechas[clave] = evaluar(compra.jugador_id, plantilla)
            nueva = hechas[clave]
            if not isinstance(nueva, Compra) or nueva.clasificacion == NO:
                del candidatas[compra.jugador_id]
                cambios = True
                continue
            if nueva.beneficio < compra.beneficio - 1:
                cambios = True
            candidatas[compra.jugador_id] = nueva
            revaluadas.append(nueva)
            plantilla.append(perfiles[compra.jugador_id])
        if not cambios:
            return revaluadas
    return elegidas


@dataclass(frozen=True, slots=True)
class _Seleccion:
    compras: list[Compra]
    descartadas: list[dict]
    buenas: list[Compra]
    elegidas: list[Compra]

    @property
    def coste(self) -> int:
        return sum(c.puja_sugerida for c in self.elegidas)

    @property
    def beneficio(self) -> float:
        return sum(c.beneficio for c in self.elegidas)


# Si con un presupuesto no compensa, se prueba con lo que falta multiplicado por
# esto: pocas vueltas aunque la plantilla valga mucho.
_REDUCCION_FINANCIACION = 0.6


def _financiar(
    base: _Seleccion,
    seleccionar,
    disponible: int,
    situacion: Situacion,
    mi_plantilla: list[PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    config: dict,
) -> tuple[_Seleccion, int, dict] | None:
    """Pujas que se pagan vendiendo (`mercado.financiar`): solo con el saldo conocido
    y no negativo, si queda al menos un mercado antes de la jornada para cerrar las
    ventas y si ganan al menos `beneficio_minimo` más que las que caben en el saldo,
    ya descontado lo que se pierde al vender (`ventas.coste_plan_venta`). De las
    ventas se cuenta su precio esperado menos `margen_venta`.

    Primero busca por bisección lo máximo que cubren las ventas (cubrir es monótono:
    si se cubre una cantidad, también una menor), empezando por lo que darían las
    `venta.max_ventas_plan` ventas más caras. Con ese presupuesto elige las pujas y,
    si no compensa, prueba con menos. Se queda con la mejor que pase el umbral.
    Devuelve (elección, euros que se pagan vendiendo, inputs) o None."""
    cfg = config["mercado"]["financiar"]
    jornada = situacion.proxima_jornada
    saldo = saldo_proyectado(situacion)
    if not cfg["activo"] or saldo is None or saldo < 0:
        return None
    inicio = inicio_que_importa(situacion)
    if jornada is None or inicio is None:
        return None
    if mercados_antes_de_jornada(situacion.fecha_corte, inicio, config) < 1:
        return None
    perfiles = {p.jugador_id: p for p in mi_plantilla}
    precios = sorted(
        (precio_venta_esperado(p, precio, config) for p in mi_plantilla), reverse=True
    )
    vendible = round(
        (1 - cfg["margen_venta"]) * sum(precios[: config["venta"]["max_ventas_plan"]])
    )
    paso = config["mercado"]["paso_puja"]

    def cubre(falta: int):
        return plan_financiacion(falta, situacion, perfiles, features, precio, config)

    cubierto, sin_cubrir = 0, vendible + 1
    while sin_cubrir - cubierto > paso:
        medio = (cubierto + sin_cubrir) // 2
        if cubre(medio).suficiente:
            cubierto = medio
        else:
            sin_cubrir = medio
    falta_max = cubierto
    mejor: tuple[float, _Seleccion, int, dict] | None = None
    while falta_max >= paso:
        eleccion = seleccionar(disponible + falta_max)
        falta = eleccion.coste - disponible
        if falta <= 0:
            break  # lo mejor ya cabe en el saldo: no hace falta vender
        venta = cubre(falta)
        if venta.suficiente:
            coste_venta = coste_plan_venta(venta, perfiles, precio, config)
            ganancia = eleccion.beneficio - coste_venta - base.beneficio
            if ganancia >= cfg["beneficio_minimo"] and (
                mejor is None or ganancia > mejor[0]
            ):
                mejor = (
                    ganancia,
                    eleccion,
                    falta,
                    {
                        "financiado": falta,
                        "vender": list(venta.jugadores),
                        "ingreso_esperado": venta.ingreso,
                        "coste_venta": coste_venta,
                        "ganancia_extra": round(ganancia),
                    },
                )
        falta_max = min(falta, int(falta_max * _REDUCCION_FINANCIACION))
    if mejor is None:
        return None
    return mejor[1], mejor[2], mejor[3]


def recomendar_compras(
    situacion: Situacion,
    perfiles_mercado: dict[int, PerfilJugador],
    mi_plantilla: list[PerfilJugador],
    features: Features,
    precio: PrecioPunto,
    config: dict,
    plan: PlanDia,
    modelo: ModeloRivales | None = None,
    riesgos: dict[int, PrediccionRiesgo] | None = None,
) -> ResultadoCompras:
    """Pujas recomendadas hoy, o una única recomendación "no_pujar" con el motivo.
    `perfiles_mercado` cubre a los jugadores del mercado que están en las features.
    El dinero y las plazas libres salen del `plan`. `modelo` es el de rivales (M5);
    sin él se usa la competencia provisional. `riesgos` (M4) recorta la puja máxima de
    los jugadores arriesgados."""
    cfg = config["mercado"]
    riesgos = riesgos or {}
    disponible = plan.disponible_jornada(usa_reserva=False)
    plazas = plan.plazas_libres
    saldo = situacion.saldo or 0
    patrimonio = saldo + sum(p.valor for p in mi_plantilla)
    tope = tope_exposicion(patrimonio, config)
    mios = set(situacion.mis_jugadores)

    ofertas = [
        o
        for o in situacion.mercado
        if o["jugador_id"] in perfiles_mercado
        and o["jugador_id"] in features.jugadores
        and o["jugador_id"] not in mios
        and not (
            situacion.mi_id is not None and o.get("vendedor_id") == situacion.mi_id
        )
    ]
    por_id = {o["jugador_id"]: o for o in ofertas}

    def seleccionar(dinero: int) -> _Seleccion:
        """Valora el mercado con `dinero` como límite de cada puja y elige la mejor
        combinación que cabe en él."""
        limite = min(dinero, tope)

        def evaluar(jid: int, plantilla: list[PerfilJugador]) -> Compra | dict:
            return evaluar_oferta(
                por_id[jid],
                perfiles_mercado[jid],
                features.jugadores[jid],
                features,
                plantilla,
                precio,
                limite,
                config,
                modelo,
                riesgos.get(jid),
            )

        evaluadas = [evaluar(o["jugador_id"], mi_plantilla) for o in ofertas]
        compras = [c for c in evaluadas if isinstance(c, Compra)]
        buenas = [c for c in compras if c.clasificacion != NO]
        elegidas = _elegir_en_conjunto(
            buenas, evaluar, perfiles_mercado, mi_plantilla, dinero, plazas,
            cfg["paso_puja"],
        )  # fmt: skip
        return _Seleccion(
            compras,
            [c for c in evaluadas if not isinstance(c, Compra)],
            buenas,
            elegidas,
        )

    base = eleccion = seleccionar(disponible)
    financiacion = None
    if not plan.apartado:
        financiacion = _financiar(
            base, seleccionar, disponible, situacion, mi_plantilla, features, precio,
            config,
        )  # fmt: skip
    financiado = 0
    if financiacion is not None:
        eleccion, financiado, inputs_financiacion = financiacion
    compras, descartadas, buenas, elegidas = (
        eleccion.compras,
        eleccion.descartadas,
        eleccion.buenas,
        eleccion.elegidas,
    )
    # Las revaluadas sustituyen a las de valor individual en el contexto.
    revaluadas = {c.jugador_id: c for c in elegidas}
    compras = [revaluadas.get(c.jugador_id, c) for c in compras]
    pujas = [_recomendacion_puja(c, tope) for c in elegidas]
    alertas: list[str] = []
    problemas = validar_pujas(pujas, situacion, config, financiado)
    if problemas and financiado:
        # Lo financiado no pasa los guardarraíles: las pujas que caben en el saldo.
        eleccion, financiado = base, 0
        compras, descartadas, buenas, elegidas = (
            base.compras, base.descartadas, base.buenas, base.elegidas,
        )  # fmt: skip
        revaluadas = {c.jugador_id: c for c in elegidas}
        compras = [revaluadas.get(c.jugador_id, c) for c in compras]
        pujas = [_recomendacion_puja(c, tope) for c in elegidas]
        problemas = validar_pujas(pujas, situacion, config)
    if problemas:
        alertas += [f"Pujas descartadas por los guardarraíles: {p}" for p in problemas]
        pujas, elegidas = [], []

    ids_elegidas = {c.jugador_id for c in elegidas}
    contexto = [_contexto(c) for c in compras if c.jugador_id not in ids_elegidas]
    contexto += descartadas
    contexto.sort(key=lambda d: d["precio_salida"] - d["valor_justo"])
    # Todas, para el veredicto de la ficha y la lista de las que casi compensan.
    valoradas = [c for c in contexto if "puja_maxima" in c]
    contexto = contexto[: cfg["top_n_informe"]]

    if not pujas:
        if plazas <= 0:
            motivo = "Sin plazas libres en la plantilla"
        elif situacion.saldo is None and situacion.saldo_futuro is None:
            motivo = "No se conoce tu saldo"
        elif disponible <= 0:
            motivo = "Sin saldo disponible por encima de la reserva"
        elif not ofertas:
            motivo = "No hay nadie en el mercado"
        elif buenas:
            motivo = "Las compras interesantes no caben en tu saldo o tus plazas"
        else:
            motivo = "Nada mejora tu once y no hay revalorizaciones claras"
        confianza = sum(c.confianza for c in compras) / len(compras) if compras else 1.0
        recomendaciones = [_no_pujar(motivo, confianza)]
    else:
        recomendaciones = pujas

    inputs = {
        "disponible": disponible,
        "plazas_libres": plazas,
        "ofertas": len(ofertas),
        "pujas": [
            r.detalle | {"jugador_id": r.jugador_id, "importe": r.importe}
            for r in pujas
        ],
        "contexto": contexto,
        "valoradas": valoradas,
        "financiacion": inputs_financiacion if financiado else None,
    }
    return ResultadoCompras(
        tuple(sorted(recomendaciones, key=lambda r: -r.score)),
        tuple(sorted(pujas, key=lambda r: -r.score)),
        tuple(alertas),
        inputs,
        financiado,
        inputs_financiacion["coste_venta"] if financiado else 0.0,
    )
