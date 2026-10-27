"""D5: ofertas directas (plan C.4). Pura.

Recibidas: cada oferta pendiente por un jugador mío se compara con lo que vale para mí
(`valor_para_mi` con mi plantilla sin él). Se recomienda aceptar si el margen llega al
umbral y la venta no rompe el once ni los mínimos, o si hace falta el dinero para no
empezar la jornada en negativo (D6); si no, rechazar, con el porqué. Propuestas: los
jugadores de los rivales que valen para mí bastante más que lo que habría que ofrecer.
El bot solo recomienda: aceptar, rechazar y ofrecer las hace el usuario.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from itertools import combinations

from logic.features import Features, Situacion
from logic.optimizer import mejores_onces
from logic.rivals import ModeloRivales
from logic.rules import (
    disponible_pujas,
    plazas_libres,
    tope_exposicion,
    validar_ventas,
)
from logic.saldo import saldo_proyectado_jornada
from logic.tipos import Factor, Recomendacion
from logic.valuation import (
    PerfilJugador,
    PrecioPunto,
    candidatos_jornada,
    millones,
    valor_para_mi,
)

ACEPTAR = "aceptar"
RECHAZAR = "rechazar"
NECESITAS_SALDO = "La necesitas para no empezar la jornada en negativo"
OTRA_MEJOR = "Hay otra oferta mejor por el mismo jugador"

_DIAS_JORNADA = 7  # una jornada a la semana: sitúa las que caen durante una cesión


@dataclass(frozen=True, slots=True)
class ResultadoOfertas:
    recomendaciones: tuple[Recomendacion, ...]  # tipos oferta_recibida y oferta_rival
    inputs: dict


@dataclass(frozen=True, slots=True)
class _Evaluada:
    """Una oferta recibida con su valoración, antes de decidir."""

    oferta: dict
    nombre: str
    recibido: int  # lo que vale lo que ofrecen (dinero + trueque), ya con valor_dinero
    valor_justo: int
    margen_bruto: int
    coste_rival: int  # extra por reforzar a un rival directo
    directo: bool
    factores: tuple[Factor, ...]

    @property
    def margen(self) -> int:
        return self.margen_bruto - self.coste_rival


def _coma(x: float, decimales: int = 1) -> str:
    return f"{x:.{decimales}f}".replace(".", ",")


def _jornadas_cesion(situacion: Situacion, dias: int, config: dict) -> list[int]:
    """Índices (0 = la próxima) de las jornadas del horizonte que empiezan mientras
    dura la cesión. Sin el inicio de la próxima, se supone una por semana."""
    horizonte = config["horizonte_jornadas"]
    jornada = situacion.proxima_jornada
    if jornada is None or jornada.inicio is None:
        return list(range(min(horizonte, math.ceil(dias / _DIAS_JORNADA))))
    fin = situacion.fecha_corte + timedelta(days=dias)
    return [
        k
        for k in range(horizonte)
        if jornada.inicio + timedelta(days=_DIAS_JORNADA * k) <= fin
    ]


def _mejor_ep(plantilla: list[PerfilJugador], k: int, config: dict) -> float:
    onces = mejores_onces(candidatos_jornada(plantilla, k), config, n=1)
    return onces[0].ep_total if onces else 0.0


def _perdida_ep(
    jugador: PerfilJugador, plantilla: list[PerfilJugador], ks: list[int], config: dict
) -> float:
    """Puntos que mi mejor once pierde sin él en las jornadas `ks` (Σ γ^k)."""
    sin = [p for p in plantilla if p.jugador_id != jugador.jugador_id]
    gamma = config["descuento_jornadas"]
    return sum(
        gamma**k * (_mejor_ep(plantilla, k, config) - _mejor_ep(sin, k, config))
        for k in ks
    )


def _ep_horizonte(perfil: PerfilJugador, ks: list[int], config: dict) -> float:
    gamma = config["descuento_jornadas"]
    return sum(gamma**k * perfil.eps[k] for k in ks if k < len(perfil.eps))


def _evaluar(
    oferta: dict,
    perfil: PerfilJugador,
    mi_plantilla: list[PerfilJugador],
    situacion: Situacion,
    features: Features,
    precio: PrecioPunto,
    modelo: ModeloRivales,
    config: dict,
) -> _Evaluada:
    cfg = config["ofertas"]
    dias = oferta["dias_cesion"]
    es_cesion = dias > 0
    if es_cesion:
        ks = _jornadas_cesion(situacion, dias, config)
        perdida = _perdida_ep(perfil, mi_plantilla, ks, config)
        valor_justo = round(perdida * precio.euros_por_punto)
    else:
        ks = list(range(config["horizonte_jornadas"]))
        valor_justo = valor_para_mi(perfil, mi_plantilla, precio, config).valor_justo

    # Un jugador a cambio no es dinero líquido: vale algo menos que su valor.
    trueque = sum(
        features.jugadores[j].valor or 0
        for j in oferta["trueque"]
        if j in features.jugadores
    )
    recibido = round(
        (oferta["importe"] + cfg["factor_trueque"] * trueque) * precio.valor_dinero
    )
    bruto = recibido - valor_justo

    rival = modelo.perfiles.get(oferta["ofertante_id"])
    distancia = rival.distancia_puntos if rival else None
    directo = (
        distancia is not None
        and abs(distancia) <= config["rivales"]["distancia_rival_directo"]
    )
    coste = 0
    if directo:
        ep_h = max(0.0, _ep_horizonte(perfil, ks, config))
        coste = round(cfg["factor_rival_directo"] * ep_h * precio.euros_por_punto)

    diferencia = f"{millones(bruto)} {'más' if bruto >= 0 else 'menos'}"
    if es_cesion:
        texto = (
            f"Cesión de {dias} días: te ofrecen {millones(recibido)} y los puntos que "
            f"dejas de sumar en ese tiempo valen {millones(valor_justo)}: {diferencia}"
        )
    else:
        texto = (
            f"Te ofrecen {millones(recibido)} y para ti vale "
            f"{millones(valor_justo)}: {diferencia}"
        )
    factores = [Factor(texto, float(bruto))]
    if oferta["trueque"]:
        n = len(oferta["trueque"])
        factores.append(
            Factor(
                f"Incluye {n} jugador{'es' if n != 1 else ''} a cambio, valorado"
                f"{'s' if n != 1 else ''} al {cfg['factor_trueque'] * 100:.0f} % de su "
                "valor",
                round(cfg["factor_trueque"] * trueque * precio.valor_dinero),
            )
        )
    if directo:
        factores.append(
            Factor(
                f"Se lo llevaría un rival directo (a {abs(distancia)} pts)",
                float(-coste),
            )
        )
    return _Evaluada(
        oferta=oferta,
        nombre=features.jugadores[perfil.jugador_id].nombre,
        recibido=recibido,
        valor_justo=valor_justo,
        margen_bruto=bruto,
        coste_rival=coste,
        directo=directo,
        factores=tuple(factores),
    )


def _cubrir(
    candidatas: list[_Evaluada],
    falta: int,
    vendidos: list[int],
    mi_plantilla: list[PerfilJugador],
    config: dict,
) -> list[_Evaluada]:
    """Las ofertas (de distintos jugadores) que juntas ingresan al menos `falta` con la
    menor pérdida (la mayor suma de márgenes) y dejan un once válido. Exacto: son pocas.
    Vacío si ninguna combinación llega."""
    mejor: tuple[int, list[_Evaluada]] | None = None
    for tamano in range(1, len(candidatas) + 1):
        for combo in combinations(candidatas, tamano):
            if sum(e.oferta["importe"] for e in combo) < falta:
                continue
            perdida = -sum(e.margen for e in combo)
            if mejor is not None and perdida >= mejor[0]:
                continue
            ids = [*vendidos, *(e.oferta["jugador_id"] for e in combo)]
            if validar_ventas(ids, mi_plantilla, config):
                continue
            mejor = (perdida, list(combo))
    return mejor[1] if mejor else []


def _decidir(
    evaluadas: list[_Evaluada],
    saldo_base: int,
    mi_plantilla: list[PerfilJugador],
    config: dict,
) -> dict[int, tuple[str, tuple[Factor, ...]]]:
    """oferta_id → (acción, factores que se añaden a los de la valoración)."""
    umbral = config["ofertas"]["umbral_aceptar"]
    decisiones: dict[int, tuple[str, tuple[Factor, ...]]] = {}
    vendidos: list[int] = []
    ordenadas = sorted(evaluadas, key=lambda e: (-e.margen, e.oferta["oferta_id"]))
    for e in ordenadas:
        oid, jid = e.oferta["oferta_id"], e.oferta["jugador_id"]
        extra: tuple[Factor, ...] = ()
        if e.margen >= umbral:
            if jid in vendidos:
                extra = (Factor(OTRA_MEJOR, 0.0),)
            else:
                problemas = validar_ventas([*vendidos, jid], mi_plantilla, config)
                if not problemas:
                    decisiones[oid] = (ACEPTAR, ())
                    vendidos.append(jid)
                    continue
                extra = (
                    Factor(
                        "Venderlo dejaría tu plantilla sin once válido o bajo los "
                        f"mínimos por posición ({problemas[0]})",
                        0.0,
                    ),
                )
        decisiones[oid] = (RECHAZAR, extra)

    ingreso = sum(
        e.oferta["importe"]
        for e in ordenadas
        if decisiones[e.oferta["oferta_id"]][0] == ACEPTAR
    )
    falta = -(saldo_base + ingreso)
    if falta > 0:
        # De cada jugador, solo su mejor oferta (no se puede vender dos veces).
        mejores: dict[int, _Evaluada] = {}
        for e in ordenadas:
            jid = e.oferta["jugador_id"]
            if jid not in vendidos and jid not in mejores:
                mejores[jid] = e
        elegidas = _cubrir(
            list(mejores.values()), falta, vendidos, mi_plantilla, config
        )
        for e in elegidas:
            decisiones[e.oferta["oferta_id"]] = (
                ACEPTAR,
                (Factor(NECESITAS_SALDO, float(e.oferta["importe"])),),
            )
    return decisiones


def _recomendacion_recibida(
    e: _Evaluada, accion: str, extra: tuple[Factor, ...], confianza: float
) -> Recomendacion:
    o = e.oferta
    # La necesidad de saldo explica la aceptación antes que el margen.
    factores = (*extra, *e.factores) if accion == ACEPTAR else (*e.factores, *extra)
    return Recomendacion(
        tipo="oferta_recibida",
        accion=accion,
        jugador_id=o["jugador_id"],
        importe=o["importe"],
        score=float(e.margen),
        confianza=confianza,
        factores=factores,
        detalle={
            "oferta_id": o["oferta_id"],
            "nombre": e.nombre,
            "ofertante_id": o["ofertante_id"],
            "tipo": o["tipo"],
            "dias_cesion": o["dias_cesion"],
            "trueque": list(o["trueque"]),
            "valor_recibido": e.recibido,
            "valor_justo": e.valor_justo,
            "margen_bruto": e.margen_bruto,
            "coste_rival_directo": e.coste_rival,
            "rival_directo": e.directo,
            "motivo": factores[0].descripcion,
        },
    )


def _redondear_arriba(x: int, paso: int) -> int:
    return -(-x // paso) * paso


def _sugerir(
    situacion: Situacion,
    mi_plantilla: list[PerfilJugador],
    perfiles_rivales: dict[int, PerfilJugador],
    confianzas_rivales: dict[int, float],
    features: Features,
    precio: PrecioPunto,
    disponible: int,
    plazas: int,
    config: dict,
) -> list[Recomendacion]:
    cfg = config["ofertas"]
    if disponible <= 0 or plazas <= 0:
        return []
    activos = {m["id"] for m in situacion.liga.managers if not m["es_yo"]}
    patrimonio = (situacion.saldo or 0) + sum(p.valor for p in mi_plantilla)
    limite = min(disponible, tope_exposicion(patrimonio, config))
    paso = config["mercado"]["paso_puja"]

    candidatas = []
    for manager_id, jugadores in situacion.liga.jugadores_rivales.items():
        if manager_id not in activos:
            continue
        for j in jugadores:
            jid = j["jugador_id"]
            perfil = perfiles_rivales.get(jid)
            if perfil is None or perfil.valor <= 0 or jid not in features.jugadores:
                continue
            if j["protegido_hasta"] > situacion.fecha_corte:
                continue
            minimo = perfil.valor * (1 + cfg["prima_minima"])
            valoracion = valor_para_mi(perfil, mi_plantilla, precio, config)
            if valoracion.valor_justo - minimo < cfg["umbral_sugerir"]:
                continue
            importe = _redondear_arriba(round(minimo), paso)
            if importe > limite:
                continue
            candidatas.append((valoracion.valor_justo - importe, jid, manager_id,
                               importe, valoracion))  # fmt: skip

    recomendaciones: list[Recomendacion] = []
    comprometido = 0
    for beneficio, jid, manager_id, importe, val in sorted(
        candidatas, key=lambda c: (-c[0], c[1])
    ):
        if (
            len(recomendaciones) >= cfg["max_sugerencias"]
            or len(recomendaciones) >= plazas
        ):
            break
        if comprometido + importe > disponible:
            continue
        comprometido += importe
        perfil, j = perfiles_rivales[jid], features.jugadores[jid]
        prima = importe / perfil.valor - 1
        recomendaciones.append(
            Recomendacion(
                tipo="oferta_rival",
                accion="ofrecer",
                jugador_id=jid,
                importe=importe,
                score=float(beneficio),
                confianza=confianzas_rivales.get(jid, 0.0),
                factores=(
                    Factor(
                        f"Para ti vale {millones(val.valor_justo)}; ofrécele "
                        f"{millones(importe)} (un {prima * 100:+.0f} % sobre su valor)",
                        float(beneficio),
                    ),
                    Factor(
                        f"{val.ep_marginal_h:+.1f} pts esperados sobre tu once en "
                        f"{config['horizonte_jornadas']} jornadas".replace(".", ","),
                        float(val.valor_puntos),
                    ),
                ),
                detalle={
                    "nombre": j.nombre,
                    "posicion": perfil.posicion,
                    "dueno_id": manager_id,
                    "valor": perfil.valor,
                    "valor_justo": val.valor_justo,
                    "prima": prima,
                    "ep_marginal_h": val.ep_marginal_h,
                },
            )
        )
    return recomendaciones


def evaluar_ofertas(
    situacion: Situacion,
    perfiles: dict[int, PerfilJugador],
    confianzas: dict[int, float],
    perfiles_rivales: dict[int, PerfilJugador],
    confianzas_rivales: dict[int, float],
    features: Features,
    precio: PrecioPunto,
    modelo: ModeloRivales,
    pujas_recomendadas: Iterable[Recomendacion],
    config: dict,
) -> ResultadoOfertas:
    """Ofertas recibidas (aceptar o rechazar) y ofertas que podría hacer a los rivales.

    `perfiles` y `confianzas` son los de mis jugadores; `perfiles_rivales` y
    `confianzas_rivales`, los de los jugadores de las plantillas de los rivales.
    `pujas_recomendadas` (D1) se descuentan del saldo: son dinero ya comprometido, y
    de ahí sale la necesidad de aceptar ofertas para no acabar en negativo (D6)."""
    pujas = [r for r in pujas_recomendadas if r.tipo == "puja"]
    saldo_base = saldo_proyectado_jornada(situacion, pujas, config)
    mi_plantilla = list(perfiles.values())

    evaluadas = [
        _evaluar(o, perfiles[o["jugador_id"]], mi_plantilla, situacion, features,
                 precio, modelo, config)
        for o in situacion.ofertas_recibidas
        if o["jugador_id"] in perfiles
    ]  # fmt: skip
    decisiones = _decidir(evaluadas, saldo_base, mi_plantilla, config)
    recibidas = [
        _recomendacion_recibida(
            e, *decisiones[e.oferta["oferta_id"]], confianzas[e.oferta["jugador_id"]]
        )
        for e in evaluadas
    ]
    recibidas.sort(
        key=lambda r: (r.accion != ACEPTAR, -r.score, r.detalle["oferta_id"])
    )

    disponible = max(
        0, disponible_pujas(situacion, config) - sum(r.importe or 0 for r in pujas)
    )
    plazas = plazas_libres(situacion, config) - len(pujas)
    sugerencias = _sugerir(
        situacion, mi_plantilla, perfiles_rivales, confianzas_rivales, features,
        precio, disponible, plazas, config,
    )  # fmt: skip

    inputs = {
        "saldo_base": saldo_base,
        "ingreso_aceptado": sum(
            r.importe for r in recibidas if r.accion == ACEPTAR and r.importe
        ),
        "disponible_ofertas": disponible,
        "recibidas": [
            {
                "oferta_id": r.detalle["oferta_id"],
                "jugador_id": r.jugador_id,
                "accion": r.accion,
                "importe": r.importe,
                "valor_recibido": r.detalle["valor_recibido"],
                "valor_justo": r.detalle["valor_justo"],
                "margen": r.score,
                "rival_directo": r.detalle["rival_directo"],
                "motivo": r.detalle["motivo"],
            }
            for r in recibidas
        ],
        "sugerencias": [
            {
                "jugador_id": r.jugador_id,
                "dueno_id": r.detalle["dueno_id"],
                "importe": r.importe,
                "valor_justo": r.detalle["valor_justo"],
                "beneficio": r.score,
            }
            for r in sugerencias
        ],
    }
    return ResultadoOfertas((*recibidas, *sugerencias), inputs)
