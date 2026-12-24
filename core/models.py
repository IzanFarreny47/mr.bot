"""Modelos de datos que devuelve MisterClient.

Convenciones: IDs `int`, dinero en euros enteros, fechas `datetime` en UTC.
Las posiciones usan las claves de `config.yaml`: POR, DEF, MED, DEL.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

# Mister numera las posiciones 1 PT, 2 DF, 3 MC, 4 DL.
POSICIONES = {1: "POR", 2: "DEF", 3: "MED", 4: "DEL"}
ORDEN_POSICIONES = tuple(POSICIONES.values())


@dataclass(frozen=True, slots=True)
class Saldo:
    actual: int
    futuro: int  # tras resolverse las pujas y ventas pendientes
    deuda_maxima: int


@dataclass(frozen=True, slots=True)
class OfertaMercado:
    jugador_id: int
    nombre: str
    posicion: str
    precio_salida: int
    valor: int
    puntos: int
    vendedor_id: int | None  # id_uc del manager; None si lo vende Mister
    fecha_cierre: datetime


@dataclass(frozen=True, slots=True)
class JugadorPlantilla:
    jugador_id: int
    nombre: str
    posicion: str
    equipo_id: int
    valor: int
    valor_anterior: int
    puntos: int
    media: float
    estado: str | None  # p. ej. "injury"; None si está disponible
    fecha_compra: datetime
    clausula: int
    clausula_floor: int
    clausula_multiplicador: float
    escudo: bool
    origen: str | None  # cómo llegó: None (mercado), "clause" (clausulazo), ...
    en_venta: bool
    clausula_paso: int = 0  # pasos subidos (`default`): cláusula = floor × mult[paso]


@dataclass(frozen=True, slots=True)
class Alineacion:
    jornada_id: int
    formacion: str | None  # sin el portero: "4-4-2"
    titulares: tuple[int, ...]
    capitan_id: int | None


@dataclass(frozen=True, slots=True)
class Plantilla:
    manager_id: int
    jugadores: tuple[JugadorPlantilla, ...]
    valor_equipo: int
    alineacion: Alineacion | None
    saldo: Saldo | None  # solo en la plantilla propia


@dataclass(frozen=True, slots=True)
class Manager:
    manager_id: int
    nombre: str
    posicion: int
    puntos: int
    valor_equipo: int
    num_jugadores: int
    puntos_jornada: int | None  # None si no aparece en el panel de la jornada
    activo: bool  # False: dejó la liga (sin equipo), pero sigue en la general


@dataclass(frozen=True, slots=True)
class PuntosJornada:
    jornada_id: int
    numero: int
    puntos: int | None  # None si no jugó o la jornada no se ha jugado
    equipo_jugo: bool = False  # su equipo ya jugó esa jornada
    titular: bool = False
    sustituido: bool = False  # salió del campo antes del final
    eventos: tuple[str, ...] = ()  # tal cual Mister: "goal", "sub_in", "yellow"...
    rival_id: int | None = None
    lesionado: bool = False
    inicio: datetime | None = None  # `startDate` de la jornada (UTC)
    fin: datetime | None = None  # `endDate` de la jornada (UTC)

    @property
    def jugo(self) -> bool:
        return self.puntos is not None


@dataclass(frozen=True, slots=True)
class EstadisticasJornada:
    """Lo que Mister da de un jugador en una jornada en que jugó (SofaScore)."""

    jugador_id: int
    jornada_id: int
    partido_id: int
    equipo_id: int
    rival_id: int
    local: bool
    goles_favor: int | None  # None si Mister da "-" (partido aplazado o suspendido)
    goles_contra: int | None
    puntos: int | None
    valor_inicio: int | None  # valor al empezar la jornada (fija el multiplicador)
    minutos: int
    nota: float | None
    estadisticas: dict[str, float]  # `stats` tal cual: totalPass, keyPass, ...


@dataclass(frozen=True, slots=True)
class PartidoProximo:
    jornada_id: int
    local_id: int
    visitante_id: int
    fecha: datetime


@dataclass(frozen=True, slots=True)
class JugadorDetalle:
    jugador_id: int
    nombre: str
    posicion: str
    equipo_id: int
    valor: int
    valor_anterior: int
    puntos: int
    media: float
    estado: str | None
    lesion: str | None  # descripción de la lesión, si la hay
    dueno_id: int | None
    clausula: int
    historico_valor: tuple[tuple[date, int], ...]
    puntos_jornadas: tuple[PuntosJornada, ...]
    proximo_partido: PartidoProximo | None = None


@dataclass(frozen=True, slots=True)
class JugadorCatalogo:
    jugador_id: int
    nombre: str
    posicion: str
    equipo_id: int
    valor: int
    valor_anterior: int | None  # None si Mister no lo da
    puntos: int
    media: float
    estado: str | None
    dueno_id: int | None
    clausula: int | None  # None si es libre (el listado da el valor, no una cláusula)


@dataclass(frozen=True, slots=True)
class Traspaso:
    jugador_id: int
    nombre: str
    origen_id: int | None  # None = Mister
    destino_id: int | None
    precio: int
    tipo: str  # "normal", ... (tal cual lo da Mister)
    dias_cesion: int


@dataclass(frozen=True, slots=True)
class ResultadoJornada:
    manager_id: int
    posicion: int
    puntos: int
    valor_equipo: int
    saldo_negativo: bool
    cobro: int  # dinero recibido al acabar la jornada (`payment`)


@dataclass(frozen=True, slots=True)
class EventoLiga:
    evento_id: int
    categoria: str
    fecha: datetime  # creación (`created`)
    fecha_final: datetime | None  # resolución (`final_date`); None en la tarjeta fija
    jornada_id: int | None = None
    traspasos: tuple[Traspaso, ...] = ()
    resultados: tuple[ResultadoJornada, ...] = ()

    @property
    def fecha_efectiva(self) -> datetime:
        """Cuándo aparece en el feed: `final_date` (su orden) o, si no, `created`."""
        return self.fecha_final or self.fecha


@dataclass(frozen=True, slots=True)
class OfertaRecibida:
    """Oferta directa de otro manager por un jugador mío (`offers-received`)."""

    oferta_id: int  # id_bid
    jugador_id: int
    ofertante_id: int  # id_uc de quien ofrece
    importe: int
    tipo: str  # "normal", ... (tal cual lo da Mister)
    dias_cesion: int  # 0 si no es una cesión
    trueque: tuple[int, ...]  # jugadores suyos que da a cambio (`barter`)
    estado: str  # `bid_status`: "pending", ...
    publica: bool  # False: oferta directa; True: puja del mercado
    caduca: datetime | None


@dataclass(frozen=True, slots=True)
class EquipoLaLiga:
    equipo_id: int
    nombre: str
    activo: bool


@dataclass(frozen=True, slots=True)
class EstadoExterno:
    """Lesión, duda, sanción o recuperación de un jugador, tal cual la da la fuente."""

    fuente: str
    id_externo: str  # slug del jugador en la fuente
    nombre: str
    equipo_externo: str  # slug del equipo en la fuente
    estado: str  # "lesion" | "duda" | "disponible" | "sancion"
    probabilidad: float | None = None  # de jugar, entre 0 y 1
    detalle: str | None = None
    desde: str | None = None
    vuelta: str | None = None


@dataclass(frozen=True, slots=True)
class AlineacionExterna:
    """Un jugador del once o del banquillo probable de un partido."""

    fuente: str
    partido_externo: str  # "<id>-<slug>" del partido
    id_externo: str
    equipo_externo: str
    rol: str  # "titular" | "suplente"
    probabilidad: float | None = None
