"""Calendario de tareas del bot (Fase 6). Puro: sin red, sin BD, sin reloj.

Cada tarea tiene una `clave` única (para no repetirla), el `momento` en que toca y
cuándo `caduca` (después ya no sirve). Lo que toca y no está hecho se hace, aunque el
equipo estuviera apagado a esa hora, mientras no haya caducado:

- `informe`: cada día a `horarios.informe_diario` (hora de Madrid); sirve hasta el
  del día siguiente.
- `vigilar`: a cada hora de `horarios.vigilar`; sirve hasta la siguiente vigilancia.
- `prejornada`: `horarios.prejornada_tras_mercado_min` minutos después del último
  mercado antes del primer partido de cada jornada; sirve hasta que empieza.
- `prejornada_cambios`: `horarios.prejornada_horas_antes` horas antes del primer
  partido; sirve hasta que empieza.
- `semanal`: el día `horarios.informe_semanal_dia` (0 = lunes) a
  `horarios.informe_semanal_hora`; sirve hasta el de la semana siguiente.
- `recordatorio`: si `horarios.recordatorio` tiene hora (por defecto no), cada día a
  esa hora; sirve hasta el siguiente mercado.
- `copia`: copia de seguridad de la BD cada día a `horarios.copia_diaria`; sirve
  hasta la del día siguiente.

Si hay varias del mismo tipo pendientes, solo se hace la última: dos informes
seguidos no aportan nada.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from core.tiempo import MADRID, dia_madrid

TIPOS = (
    "informe",
    "vigilar",
    "prejornada",
    "prejornada_cambios",
    "semanal",
    "recordatorio",
    "copia",
)
# Hasta dónde se mira atrás al buscar lo pendiente: lo que más dura es el semanal
# (una semana); lo caducado se descarta igual.
VENTANA_PENDIENTES = timedelta(days=8)


@dataclass(frozen=True, slots=True)
class Tarea:
    clave: str
    tipo: str
    momento: datetime  # UTC
    caduca: datetime  # UTC
    jornada_id: int | None = None


def _horas(textos: list[str]) -> list[time]:
    return sorted(time.fromisoformat(t) for t in textos)


def _en_madrid(dia: date, hora: time) -> datetime:
    return datetime.combine(dia, hora, tzinfo=MADRID).astimezone(UTC)


def _dias(desde: datetime, hasta: datetime) -> list[date]:
    """Días de Madrid que tocan el intervalo, con uno de margen a cada lado."""
    dia = dia_madrid(desde) - timedelta(days=1)
    ultimo = dia_madrid(hasta) + timedelta(days=1)
    dias = []
    while dia <= ultimo:
        dias.append(dia)
        dia += timedelta(days=1)
    return dias


def _diarias(desde: datetime, hasta: datetime, config: dict) -> list[Tarea]:
    horarios = config["horarios"]
    dias = _dias(desde, hasta)
    tareas = []
    informe = time.fromisoformat(horarios["informe_diario"])
    for dia in dias:
        momento = _en_madrid(dia, informe)
        tareas.append(
            Tarea(
                f"informe:{dia.isoformat()}",
                "informe",
                momento,
                _en_madrid(dia + timedelta(days=1), informe),
            )
        )
    copia = time.fromisoformat(horarios["copia_diaria"])
    for dia in dias:
        tareas.append(
            Tarea(
                f"copia:{dia.isoformat()}",
                "copia",
                _en_madrid(dia, copia),
                _en_madrid(dia + timedelta(days=1), copia),
            )
        )
    semanal = time.fromisoformat(horarios["informe_semanal_hora"])
    for dia in dias:
        if dia.weekday() == horarios["informe_semanal_dia"]:
            tareas.append(
                Tarea(
                    f"semanal:{dia.isoformat()}",
                    "semanal",
                    _en_madrid(dia, semanal),
                    _en_madrid(dia + timedelta(days=7), semanal),
                )
            )
    if horarios.get("recordatorio"):
        hora = time.fromisoformat(horarios["recordatorio"])
        for dia in dias:
            momento = _en_madrid(dia, hora)
            tareas.append(
                Tarea(
                    f"recordatorio:{dia.isoformat()}",
                    "recordatorio",
                    momento,
                    siguiente_mercado(momento, config),
                )
            )
    vigilar = [_en_madrid(dia, h) for dia in dias for h in _horas(horarios["vigilar"])]
    for momento, siguiente in zip(vigilar, vigilar[1:], strict=False):
        tareas.append(
            Tarea(
                f"vigilar:{momento.isoformat(timespec='minutes')}",
                "vigilar",
                momento,
                siguiente,
            )
        )
    return tareas


def siguiente_mercado(ahora: datetime, config: dict) -> datetime:
    """El primer mercado (`horarios.mercados`) después de `ahora`."""
    hoy = dia_madrid(ahora)
    return min(
        momento
        for dia in (hoy, hoy + timedelta(days=1))
        for hora in _horas(config["horarios"]["mercados"])
        if (momento := _en_madrid(dia, hora)) > ahora
    )


def ultimo_mercado_antes(inicio: datetime, config: dict) -> datetime | None:
    """El último mercado (`horarios.mercados`, hora de Madrid) antes de `inicio`."""
    horas = _horas(config["horarios"]["mercados"])
    for dia in (dia_madrid(inicio), dia_madrid(inicio) - timedelta(days=1)):
        for hora in reversed(horas):
            momento = _en_madrid(dia, hora)
            if momento < inicio:
                return momento
    return None


def _de_jornada(jornada_id: int, inicio: datetime, config: dict) -> list[Tarea]:
    horarios = config["horarios"]
    tareas = []
    mercado = ultimo_mercado_antes(inicio, config)
    if mercado is not None:
        momento = mercado + timedelta(minutes=horarios["prejornada_tras_mercado_min"])
        if momento < inicio:
            tareas.append(
                Tarea(
                    f"prejornada:{jornada_id}",
                    "prejornada",
                    momento,
                    inicio,
                    jornada_id,
                )
            )
    cambios = inicio - timedelta(hours=horarios["prejornada_horas_antes"])
    if not tareas or cambios > tareas[0].momento:
        tareas.append(
            Tarea(
                f"prejornada_cambios:{jornada_id}",
                "prejornada_cambios",
                cambios,
                inicio,
                jornada_id,
            )
        )
    return tareas


def en_prejornada(
    ahora: datetime, jornadas: list[tuple[int, datetime]], config: dict
) -> int | None:
    """La jornada que está entre su prejornada y su primer partido: un informe que sale
    en ese rato es el último antes de jugar."""
    for jornada_id, inicio in jornadas:
        if ahora < inicio and any(
            t.tipo == "prejornada" and t.momento <= ahora
            for t in _de_jornada(jornada_id, inicio, config)
        ):
            return jornada_id
    return None


def tareas_entre(
    desde: datetime,
    hasta: datetime,
    jornadas: list[tuple[int, datetime]],
    config: dict,
) -> list[Tarea]:
    """Las tareas cuyo momento cae en `[desde, hasta]`, por orden. `jornadas`: (id,
    inicio del primer partido en UTC) de las jornadas conocidas."""
    tareas = _diarias(desde, hasta, config)
    for jornada_id, inicio in jornadas:
        tareas += _de_jornada(jornada_id, inicio, config)
    return sorted(
        (t for t in tareas if desde <= t.momento <= hasta),
        key=lambda t: (t.momento, TIPOS.index(t.tipo)),
    )


def pendientes(
    ahora: datetime,
    jornadas: list[tuple[int, datetime]],
    hechas: set[str],
    config: dict,
) -> list[Tarea]:
    """Lo que toca hacer ya: momento pasado, sin caducar y sin hacer; de cada tipo,
    solo la última. Por orden de momento."""
    candidatas = [
        t
        for t in tareas_entre(ahora - VENTANA_PENDIENTES, ahora, jornadas, config)
        if t.caduca > ahora and t.clave not in hechas
    ]
    ultimas = {t.tipo: t for t in candidatas}  # están ordenadas: gana la última
    return sorted(ultimas.values(), key=lambda t: (t.momento, TIPOS.index(t.tipo)))


def siguiente(
    ahora: datetime, jornadas: list[tuple[int, datetime]], config: dict
) -> datetime | None:
    """Momento de la próxima tarea después de `ahora` (en los próximos 2 días)."""
    futuras = [
        t
        for t in tareas_entre(ahora, ahora + timedelta(days=2), jornadas, config)
        if t.momento > ahora
    ]
    return futuras[0].momento if futuras else None
