"""Los capitanes ×3 que me faltan. Pura.

Quien vale menos de 5M al empezar la jornada multiplica por 3 sus puntos si es el
capitán, así que un buen jugador barato suma más que una estrella ×1,5. Es la mejora más
barata del once y no salía en ningún sitio: las pujas solo miran el mercado de hoy."""

from __future__ import annotations

from collections.abc import Callable

from logic.features import Features, Situacion
from logic.optimizer import multiplicador_capitan
from logic.valuation import PerfilJugador, ep_marginal, jornadas_de_puja, mejor_once


def _extra(p: PerfilJugador, k: int, config: dict) -> float:
    """Puntos que suma de más por ser el capitán de la jornada `k`."""
    if k >= len(p.eps):
        return 0.0
    return (multiplicador_capitan(p.valor_en(k), config) - 1) * p.eps[k]


def _donde(
    jid: int, situacion: Situacion
) -> tuple[int | None, dict]:  # (id del dueño o None, cómo se consigue)
    for manager_id, jugadores in situacion.liga.jugadores_rivales.items():
        for j in jugadores:
            if j["jugador_id"] == jid:
                protegido = bool(j.get("escudo")) or (
                    j["protegido_hasta"] > situacion.fecha_corte
                )
                como = {"clausula": j.get("clausula") or None, "protegido": protegido}
                return manager_id, como
    for o in situacion.mercado:
        if o["jugador_id"] == jid:
            cierre = o.get("fecha_cierre")
            return None, {
                "precio_salida": o["precio_salida"],
                "cierra": cierre.isoformat() if cierre else None,
            }
    return None, {}


def capitanes_que_faltan(
    situacion: Situacion,
    mios: list[PerfilJugador],
    features: Features,
    perfil: Callable[[int], PerfilJugador | None],
    config: dict,
) -> list[dict]:
    """Los de más multiplicador que mejorarían a mi capitán, con su dueño y cómo se
    consiguen: lo que sumarían a mi once por jornada (`capitanes.mejora_minima`), de más
    a menos, como mucho `capitanes.maximo`."""
    cfg = config.get("capitanes")
    if not cfg:
        return []
    # Con la jornada empezada, un fichaje ya no puntúa en ella; y uno del mercado, solo
    # si su oferta se resuelve antes.
    horizonte = jornadas_de_puja(features, None, config)
    k = horizonte[0]
    cierres = {o["jugador_id"]: o.get("fecha_cierre") for o in situacion.mercado}
    once = mejor_once(mios, k, config)
    if once is None or once.capitan_id is None:
        return []
    por_id = {p.jugador_id: p for p in mios}
    actual = _extra(por_id[once.capitan_id], k, config)
    maximo = max(multiplicador_capitan(v, config) for v in (1, 10**9))
    minimo_p = config["disponibilidad"]["umbral_alinear"]
    candidatos = []
    for jid in features.jugadores:
        if jid in por_id:
            continue
        p = perfil(jid)
        if (
            p is None
            or not p.valor
            or not p.eps
            or p.p_en(k) < minimo_p
            or multiplicador_capitan(p.valor_en(k), config) < maximo
            or jornadas_de_puja(features, cierres.get(jid), config) != horizonte
        ):
            continue
        extra = _extra(p, k, config)
        if extra > actual:
            candidatos.append((extra, p))
    candidatos.sort(key=lambda c: (-c[0], c[1].jugador_id))
    pesos = sum(config["descuento_jornadas"] ** i for i in horizonte)
    salida = []
    for _, p in candidatos[: 3 * cfg["maximo"]]:
        mejora = ep_marginal(p, mios, config, horizonte) / pesos
        if mejora < cfg["mejora_minima"]:
            continue
        dueno, como = _donde(p.jugador_id, situacion)
        salida.append(
            {
                "jugador_id": p.jugador_id,
                "nombre": features.jugadores[p.jugador_id].nombre,
                "posicion": p.posicion,
                "valor": p.valor,
                # Hoy aún no es x3: lo será si su valor sigue cayendo hasta la jornada.
                "bajara": multiplicador_capitan(p.valor, config) < maximo,
                "mejora": round(mejora, 1),
                "dueno_id": dueno,
                **como,
            }
        )
    salida.sort(key=lambda c: -c["mejora"])
    return salida[: cfg["maximo"]]
