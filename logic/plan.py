"""Plan del día (plan C.4): lo que las decisiones del día llevan comprometido. Puro.

Las decisiones se encadenan (pujas → ventas → ofertas → cláusulas → saldo) y cada una
debe contar con lo que ya recomendaron las anteriores: el dinero, las plazas, los
jugadores que se van y los clausulazos del día. En vez de pasarse esos totales sueltos,
todas leen y actualizan un `PlanDia` inmutable: `plan = plan.con(recomendaciones)`.
La tabla `_EFECTOS` es el único sitio donde se dice qué hace cada recomendación.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from logic.clausulas import contexto_liga
from logic.features import Situacion
from logic.rules import plazas_libres, saldo_proyectado
from logic.tipos import Recomendacion


@dataclass(frozen=True, slots=True)
class _Efecto:
    """Qué hace una recomendación sobre el plan. `jornada` y `hoy` son el signo con el
    que su importe mueve el saldo (−1 gasta, +1 ingresa, 0 no lo toca)."""

    total: str | None = None  # campo del plan donde se suma su importe
    jornada: int = 0  # saldo al empezar la jornada
    hoy: int = 0  # saldo de hoy (lo que se paga ya)
    plaza: int = 0  # −1 ocupa una plaza, +1 la libera
    entra: bool = False  # el jugador entra en mi plantilla
    sale: bool = False  # el jugador se va de mi plantilla
    clausulazo: bool = False  # gasta uno de los clausulazos del día
    usa_reserva: bool = False  # puede dejar el saldo bajo la reserva mínima


_EFECTOS: dict[tuple[str, str], _Efecto] = {
    # Las pujas son ciegas: se cuentan como ganadas y no se pueden pagar con ese dinero.
    ("puja", "pujar"): _Efecto("pujas", jornada=-1, hoy=-1, plaza=-1, entra=True),
    ("oferta_recibida", "aceptar"): _Efecto(
        "ofertas_aceptadas", jornada=+1, plaza=+1, sale=True
    ),
    # Vender es poner en el mercado: sale seguro del plan, pero el ingreso no lo es.
    ("venta", "vender"): _Efecto(sale=True),
    # Una oferta a un rival no es dinero gastado (puede rechazarla), pero compite por
    # el mismo dinero y la misma plaza: solo cuenta al calcular lo disponible.
    ("oferta_rival", "ofrecer"): _Efecto("ofertas_rivales", plaza=-1, entra=True),
    ("clausula", "blindar"): _Efecto("blindajes", jornada=-1, hoy=-1, usa_reserva=True),
    ("clausula", "clausular"): _Efecto(
        "clausulazos", jornada=-1, hoy=-1, plaza=-1, entra=True, clausulazo=True
    ),
}
_TOTALES = (
    "pujas",
    "ofertas_aceptadas",
    "ofertas_rivales",
    "blindajes",
    "clausulazos",
)


@dataclass(frozen=True, slots=True)
class PlanDia:
    saldo_hoy: int | None  # tras lo que se paga ya; None = saldo actual desconocido
    saldo_jornada: int  # proyectado al empezar la jornada (las pujas, ya ganadas)
    reserva: int
    plazas: int  # libres tras lo comprometido (puede quedar negativo = exceso)
    clausulazos_restantes: int
    salen: frozenset[int] = frozenset()
    cobrados: frozenset[int] = frozenset()  # de ellos, los que ya suman en el saldo
    entran: frozenset[int] = frozenset()
    # Euros comprometidos por tipo de recomendación.
    pujas: int = 0
    ofertas_aceptadas: int = 0
    ofertas_rivales: int = 0
    blindajes: int = 0
    clausulazos: int = 0
    n_ofertas_rivales: int = 0
    # Euros de las pujas que se pagan vendiendo antes de la jornada (D1): D6 no lo
    # trata como saldo negativo por sorpresa, sino como ventas que hay que hacer.
    financiado: int = 0
    # Euros guardados para un clausulazo. Con dinero apartado no se pagan pujas
    # vendiendo: ese cálculo parte del saldo entero y se gastaría lo apartado.
    apartado: int = 0

    @property
    def plazas_libres(self) -> int:
        return max(0, self.plazas)

    @property
    def gasto_clausulas(self) -> int:
        return self.blindajes + self.clausulazos

    def _disponible(self, saldo: int, usa_reserva: bool) -> int:
        reserva = 0 if usa_reserva else self.reserva
        return max(0, saldo - self.ofertas_rivales - reserva)

    def apartar(self, euros: int, plazas: int) -> PlanDia:
        """El plan con ese dinero y esas plazas guardados para otra cosa."""
        return replace(
            self,
            saldo_hoy=None if self.saldo_hoy is None else self.saldo_hoy - euros,
            saldo_jornada=self.saldo_jornada - euros,
            plazas=self.plazas - plazas,
            apartado=self.apartado + euros,
        )

    def disponible_jornada(self, usa_reserva: bool) -> int:
        """Euros que se pueden comprometer sin dejar el saldo de la jornada bajo cero
        (o bajo la reserva, salvo con `usa_reserva`), descontadas las ofertas a
        rivales."""
        return self._disponible(self.saldo_jornada, usa_reserva)

    def disponible_hoy(self, usa_reserva: bool) -> int:
        """Lo mismo para lo que se paga hoy. Sin saldo actual conocido, solo manda el
        de la jornada."""
        if self.saldo_hoy is None:
            return self.disponible_jornada(usa_reserva)
        return self._disponible(self.saldo_hoy, usa_reserva)

    def presupuesto(self, tipo: str, accion: str) -> int:
        """Lo que puede gastar una cláusula de hoy: lo menor entre lo disponible hoy y
        al empezar la jornada (los ingresos futuros no pagan lo de hoy, pero sí cuentan
        para no acabar en negativo). Solo el blindaje puede tirar de la reserva."""
        usa_reserva = _EFECTOS[(tipo, accion)].usa_reserva
        return min(
            self.disponible_hoy(usa_reserva), self.disponible_jornada(usa_reserva)
        )

    def con(self, recomendaciones: Iterable[Recomendacion]) -> PlanDia:
        """El plan tras aplicar las recomendaciones (las que no tienen efecto, como
        no_pujar, rechazar o la alineación, se ignoran)."""
        saldo_hoy, saldo_jornada = self.saldo_hoy, self.saldo_jornada
        plazas, restantes = self.plazas, self.clausulazos_restantes
        n_rivales = self.n_ofertas_rivales
        salen, entran = set(self.salen), set(self.entran)
        cobrados = set(self.cobrados)
        totales = {campo: getattr(self, campo) for campo in _TOTALES}
        for r in recomendaciones:
            efecto = _EFECTOS.get((r.tipo, r.accion))
            if efecto is None:
                continue
            importe = r.importe or 0
            if efecto.total is not None:
                totales[efecto.total] += importe
            saldo_jornada += efecto.jornada * importe
            if saldo_hoy is not None:
                saldo_hoy += efecto.hoy * importe
            plazas += efecto.plaza
            restantes -= efecto.clausulazo
            n_rivales += efecto.total == "ofertas_rivales"
            if efecto.sale and r.jugador_id is not None:
                salen.add(r.jugador_id)
                if efecto.jornada > 0:
                    cobrados.add(r.jugador_id)
            if efecto.entra and r.jugador_id is not None:
                entran.add(r.jugador_id)
        return replace(
            self,
            saldo_hoy=saldo_hoy,
            saldo_jornada=saldo_jornada,
            plazas=plazas,
            clausulazos_restantes=restantes,
            n_ofertas_rivales=n_rivales,
            salen=frozenset(salen),
            cobrados=frozenset(cobrados),
            entran=frozenset(entran),
            **totales,
        )


def plan_inicial(situacion: Situacion, config: dict) -> PlanDia:
    """El plan antes de decidir nada: el saldo, las plazas y los clausulazos libres."""
    hechos = contexto_liga(situacion, config).hechos_hoy
    return PlanDia(
        saldo_hoy=situacion.saldo,
        saldo_jornada=saldo_proyectado(situacion) or 0,
        reserva=config["mercado"]["reserva_minima"],
        plazas=plazas_libres(situacion, config),
        clausulazos_restantes=max(
            0, config["liga"]["clausulazos_hechos_max_dia"] - hechos
        ),
    )
