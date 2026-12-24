"""Evaluación de la alineación (Fase 7, hoja de ruta 4). Pura: sin BD ni red.

Para cada jornada acabada se compara, con los puntos que hizo de verdad cada jugador:

- **El once del bot:** el último que recomendó para esa jornada antes del primer
  partido. Sus titulares más el extra del capitán con el multiplicador **real** (el de
  su valor al empezar la jornada, como en Mister), no el que predijo. Las
  recomendaciones de antes de la migración 12 solo guardaban el capitán: de esas solo
  se mide el capitán.
- **El mejor posible a toro pasado:** con mi plantilla al empezar la jornada, el mejor
  once y capitán con los puntos reales. Lo calcula el mismo optimizador que usa el bot
  (`optimizer.mejores_onces`), con los puntos reales en vez de los esperados.
- **Lo que hice yo** (mis puntos de la jornada en Mister).

`mejor − bot` son los puntos que el bot ha dejado por el camino: por no prever quién
jugaba y cuánto (lo inevitable) y por elegir mal. Es la cifra a vigilar.
"""

from __future__ import annotations

from dataclasses import dataclass

from logic.optimizer import CandidatoOnce, mejores_onces, multiplicador_capitan


@dataclass(frozen=True, slots=True)
class EvaluacionOnce:
    jornada: int  # número (1-38)
    jornada_id: int
    bot: float | None  # puntos del once del bot (None: no se guardó el once)
    capitan_bot: int | None
    puntos_capitan_bot: float | None  # lo que hizo su capitán (sin multiplicar)
    mejor: float  # el mejor once posible con los puntos reales
    capitan_mejor: int
    real: int | None  # mis puntos en Mister (None si no se han leído)
    capitan_acertado: bool | None = None  # su extra iguala al del mejor (empates)


def puntos_once(
    titulares: list[int],
    capitan_id: int,
    multiplicador: float,
    puntos: dict[int, float],
) -> float:
    """Puntos reales de un once: los titulares más el extra del capitán."""
    total = sum(puntos.get(j, 0.0) for j in titulares)
    return total + (multiplicador - 1) * puntos.get(capitan_id, 0.0)


def mejor_once(
    plantilla: dict[int, str],
    puntos: dict[int, float],
    valores: dict[int, int],
    config: dict,
):
    """El mejor once y capitán de `plantilla` (jugador → posición) con los puntos
    reales; None si no se llena ninguna formación."""
    candidatos = [
        CandidatoOnce(
            jugador_id=j,
            posicion=posicion,
            ep=puntos.get(j, 0.0),
            p_juega=1.0,
            p20=puntos.get(j, 0.0),
            valor_inicio=valores.get(j, 0),
        )
        for j, posicion in plantilla.items()
    ]
    onces = mejores_onces(candidatos, config, n=1)
    return onces[0] if onces else None


def evaluar_once(
    jornada: int,
    jornada_id: int,
    recomendada: dict,
    plantilla: dict[int, str],
    puntos: dict[int, float],
    valores: dict[int, int],
    real: int | None,
    config: dict,
) -> EvaluacionOnce | None:
    """`recomendada`: la de `BaseDatos.alineaciones_recomendadas`. None si con la
    plantilla no se llena ningún once."""
    mejor = mejor_once(plantilla, puntos, valores, config)
    if mejor is None:
        return None
    detalle = recomendada.get("detalle")
    capitan = recomendada.get("capitan_id")
    multiplicador = None
    if capitan is not None:
        valor = valores.get(capitan)
        multiplicador = (
            multiplicador_capitan(valor, config)
            if valor
            else (detalle or {}).get("multiplicador")
        )
    bot = acertado = None
    if detalle and multiplicador is not None:
        bot = puntos_once(detalle["titulares"], capitan, multiplicador, puntos)
    if capitan is not None and capitan in puntos and multiplicador is not None:
        extra_bot = (multiplicador - 1) * puntos[capitan]
        extra_mejor = (mejor.multiplicador - 1) * puntos.get(mejor.capitan_id, 0.0)
        acertado = extra_bot >= extra_mejor - 1e-9
    return EvaluacionOnce(
        jornada=jornada,
        jornada_id=jornada_id,
        bot=bot,
        capitan_bot=capitan,
        puntos_capitan_bot=puntos.get(capitan) if capitan is not None else None,
        mejor=mejor.ep_total,
        capitan_mejor=mejor.capitan_id,
        real=real,
        capitan_acertado=acertado,
    )


def resumen_onces(evaluaciones: list[EvaluacionOnce]) -> dict:
    """Medias por jornada: puntos del bot, míos y del mejor posible, lo que deja el
    bot por el camino y cuántas veces acertó el capitán (empates incluidos). Las medias
    son de las mismas jornadas, las que tienen once del bot (si ninguna lo tiene, de
    todas): mezclando, el bot parecía mejor que "el mejor posible"."""
    con_bot = [e for e in evaluaciones if e.bot is not None]
    comparables = con_bot or evaluaciones
    con_real = [e for e in comparables if e.real is not None]
    con_capitan = [e for e in evaluaciones if e.capitan_acertado is not None]

    def media(valores: list[float]) -> float | None:
        return sum(valores) / len(valores) if valores else None

    return {
        "jornadas": len(comparables),
        "bot_medio": media([e.bot for e in con_bot]),
        "real_medio": media([e.real for e in con_real]),
        "mejor_medio": media([e.mejor for e in comparables]),
        "perdidos_bot": media([e.mejor - e.bot for e in con_bot]),
        "capitan_acertado": sum(bool(e.capitan_acertado) for e in con_capitan),
        "capitanes": len(con_capitan),
    }
