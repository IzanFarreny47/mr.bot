"""Base de datos SQLite del bot (esquema versionado, escrituras idempotentes).

Fechas en UTC como texto ISO; los "días" (AAAA-MM-DD) son fechas de Madrid.
Dinero en euros enteros. Solo la librería estándar (sqlite3).
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import unicodedata
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from core.models import (
    AlineacionExterna,
    EquipoLaLiga,
    EstadisticasJornada,
    EstadoExterno,
    EventoLiga,
    JugadorCatalogo,
    JugadorDetalle,
    Manager,
    OfertaMercado,
    OfertaRecibida,
    Plantilla,
    Traspaso,
)
from core.tiempo import dia_madrid

if TYPE_CHECKING:
    from logic.evaluacion import ResultadoRecomendacion
    from logic.tipos import Recomendacion

log = logging.getLogger(__name__)

# Si el catálogo trae menos de esta fracción de los activos, se sospecha de una
# respuesta recortada y no se desactiva a nadie.
_MINIMO_CATALOGO = 0.9


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("fecha sin zona horaria")
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def _fecha_o_none(texto: str | None) -> datetime | None:
    return datetime.fromisoformat(texto) if texto else None


def _marcas(leido_en: datetime) -> tuple[str, str]:
    """(día de Madrid, instante UTC) de una lectura."""
    return dia_madrid(leido_en).isoformat(), _iso(leido_en)


# La posición en la lista + 1 es la versión del esquema. Nunca se edita una
# migración ya publicada: se añade otra al final. Las sentencias se separan por ";".
_MIGRACION_1 = """
CREATE TABLE jugadores (
    id INTEGER PRIMARY KEY,
    nombre TEXT NOT NULL,
    posicion TEXT NOT NULL,
    equipo_id INTEGER,
    activo INTEGER NOT NULL DEFAULT 1,
    puntos_ficha INTEGER,
    ficha_leida_en TEXT,
    actualizado_en TEXT NOT NULL
);
CREATE TABLE equipos_laliga (
    id INTEGER PRIMARY KEY,
    nombre TEXT,
    fuerza_ataque REAL,
    fuerza_defensa REAL
);
CREATE TABLE partidos (
    id INTEGER PRIMARY KEY,
    jornada INTEGER,
    fecha TEXT,
    local_id INTEGER,
    visitante_id INTEGER,
    goles_local INTEGER,
    goles_visitante INTEGER,
    competicion TEXT
);
CREATE TABLE valores_historicos (
    jugador_id INTEGER NOT NULL,
    fecha TEXT NOT NULL,
    valor INTEGER NOT NULL,
    fuente TEXT NOT NULL,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (jugador_id, fecha)
);
CREATE TABLE puntos_jornada (
    jugador_id INTEGER NOT NULL,
    jornada_id INTEGER NOT NULL,
    jornada INTEGER NOT NULL,
    puntos INTEGER,
    minutos INTEGER,
    titular INTEGER,
    goles INTEGER,
    asistencias INTEGER,
    tarjetas INTEGER,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (jugador_id, jornada_id)
);
CREATE TABLE estado_jugador (
    jugador_id INTEGER NOT NULL,
    fecha TEXT NOT NULL,
    estado TEXT NOT NULL,
    detalle TEXT,
    fecha_vuelta_estimada TEXT,
    PRIMARY KEY (jugador_id, fecha)
);
CREATE TABLE alineaciones_probables (
    jugador_id INTEGER NOT NULL,
    jornada INTEGER NOT NULL,
    fuente TEXT NOT NULL,
    prob_titular REAL,
    fecha_captura TEXT NOT NULL,
    PRIMARY KEY (jugador_id, jornada, fuente, fecha_captura)
);
CREATE TABLE mercado_snapshot (
    jugador_id INTEGER NOT NULL,
    fecha_cierre TEXT NOT NULL,
    fecha TEXT NOT NULL,
    precio_salida INTEGER NOT NULL,
    valor INTEGER NOT NULL,
    vendedor_id INTEGER,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (jugador_id, fecha_cierre)
);
CREATE TABLE managers (
    id INTEGER PRIMARY KEY,
    nombre TEXT NOT NULL,
    es_yo INTEGER NOT NULL,
    activo INTEGER NOT NULL,
    actualizado_en TEXT NOT NULL
);
CREATE TABLE clasificacion_snapshot (
    fecha TEXT NOT NULL,
    manager_id INTEGER NOT NULL,
    posicion INTEGER NOT NULL,
    puntos_totales INTEGER NOT NULL,
    puntos_jornada INTEGER,
    valor_equipo INTEGER NOT NULL,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (fecha, manager_id)
);
CREATE TABLE plantillas_snapshot (
    fecha TEXT NOT NULL,
    manager_id INTEGER NOT NULL,
    jugador_id INTEGER NOT NULL,
    valor INTEGER NOT NULL,
    clausula INTEGER NOT NULL,
    fecha_compra TEXT NOT NULL,
    protegido_hasta TEXT NOT NULL,
    origen TEXT,
    en_venta INTEGER NOT NULL,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (fecha, manager_id, jugador_id)
);
CREATE TABLE saldo_snapshot (
    fecha TEXT NOT NULL,
    manager_id INTEGER NOT NULL,
    saldo INTEGER NOT NULL,
    saldo_futuro INTEGER,
    es_estimado INTEGER NOT NULL,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (fecha, manager_id)
);
CREATE TABLE eventos_liga (
    evento_id INTEGER NOT NULL,
    jugador_id INTEGER NOT NULL,
    fecha TEXT NOT NULL,
    tipo TEXT NOT NULL,
    comprador_id INTEGER,
    vendedor_id INTEGER,
    precio INTEGER NOT NULL,
    dias_cesion INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (evento_id, jugador_id)
);
CREATE INDEX idx_eventos_liga_fecha ON eventos_liga (fecha);
CREATE TABLE resultados_jornada (
    jornada_id INTEGER NOT NULL,
    manager_id INTEGER NOT NULL,
    posicion INTEGER NOT NULL,
    puntos INTEGER NOT NULL,
    valor_equipo INTEGER NOT NULL,
    saldo_negativo INTEGER NOT NULL,
    cobro INTEGER NOT NULL,
    PRIMARY KEY (jornada_id, manager_id)
);
CREATE TABLE mis_pujas (
    fecha TEXT NOT NULL,
    jugador_id INTEGER NOT NULL,
    importe INTEGER NOT NULL,
    resultado TEXT,
    precio_ganador INTEGER,
    PRIMARY KEY (fecha, jugador_id)
);
CREATE TABLE recomendaciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha TEXT NOT NULL,
    tipo TEXT NOT NULL,
    jugador_id INTEGER,
    accion TEXT NOT NULL,
    importe INTEGER,
    score REAL,
    explicacion_json TEXT,
    inputs_json TEXT
);
CREATE TABLE resultado_recomendaciones (
    recomendacion_id INTEGER PRIMARY KEY REFERENCES recomendaciones(id),
    seguida INTEGER,
    delta_valor_7d INTEGER,
    puntos_obtenidos REAL
);
CREATE TABLE ejecuciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL,
    inicio TEXT NOT NULL,
    fin TEXT,
    estado TEXT NOT NULL,
    peticiones INTEGER,
    error TEXT
)
"""

# Detalle por jornada de la ficha (Fase 4, paso 0a). Las fichas se marcan como
# no leídas para que el siguiente backfill las baje otra vez y rellene el detalle.
_MIGRACION_2 = """
ALTER TABLE puntos_jornada ADD COLUMN jugo INTEGER;
ALTER TABLE puntos_jornada ADD COLUMN sustituido INTEGER;
ALTER TABLE puntos_jornada ADD COLUMN eventos TEXT;
ALTER TABLE puntos_jornada ADD COLUMN rival_id INTEGER;
ALTER TABLE puntos_jornada ADD COLUMN lesionado INTEGER;
UPDATE jugadores SET ficha_leida_en = NULL
"""

# Fuentes externas y calendario (Fase 4, paso 0b). Las dos tablas que se recrean
# estaban vacías (nunca se llenaron). Se guarda lo que da la fuente tal cual, para
# no perder histórico de jugadores que aún no se han emparejado con Mister.
_MIGRACION_3 = """
DROP TABLE estado_jugador;
DROP TABLE alineaciones_probables;
CREATE TABLE estado_jugador (
    fuente TEXT NOT NULL,
    fecha TEXT NOT NULL,
    id_externo TEXT NOT NULL,
    equipo_externo TEXT NOT NULL,
    nombre TEXT NOT NULL,
    estado TEXT NOT NULL,
    probabilidad REAL,
    detalle TEXT,
    desde TEXT,
    vuelta TEXT,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (fuente, fecha, id_externo)
);
CREATE TABLE alineaciones_probables (
    fuente TEXT NOT NULL,
    fecha TEXT NOT NULL,
    partido_externo TEXT NOT NULL,
    id_externo TEXT NOT NULL,
    equipo_externo TEXT NOT NULL,
    rol TEXT NOT NULL,
    probabilidad REAL,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (fuente, fecha, partido_externo, id_externo)
);
CREATE TABLE mapeo_equipos (
    fuente TEXT NOT NULL,
    id_externo TEXT NOT NULL,
    equipo_id INTEGER NOT NULL,
    metodo TEXT NOT NULL,
    actualizado_en TEXT NOT NULL,
    PRIMARY KEY (fuente, id_externo)
);
CREATE TABLE mapeo_jugadores (
    fuente TEXT NOT NULL,
    id_externo TEXT NOT NULL,
    jugador_id INTEGER NOT NULL,
    metodo TEXT NOT NULL,
    confianza REAL NOT NULL,
    actualizado_en TEXT NOT NULL,
    PRIMARY KEY (fuente, id_externo)
);
CREATE INDEX idx_mapeo_jugadores_jugador ON mapeo_jugadores (jugador_id);
CREATE TABLE calendario (
    jornada_id INTEGER NOT NULL,
    jornada INTEGER,
    equipo_id INTEGER NOT NULL,
    rival_id INTEGER NOT NULL,
    inicio TEXT,
    local INTEGER,
    PRIMARY KEY (jornada_id, equipo_id)
);
ALTER TABLE equipos_laliga ADD COLUMN activo INTEGER
"""

# Estadísticas por jornada (Fase 4, paso 0c). `jornadas` son globales de la
# competición. `sin_datos = 1`: Mister dijo (HTTP 400) que no jugó esa jornada,
# aunque `puntos_jornada` diga lo contrario; así no se vuelve a pedir.
_MIGRACION_4 = """
CREATE TABLE jornadas (
    jornada_id INTEGER PRIMARY KEY,
    numero INTEGER NOT NULL,
    inicio TEXT,
    fin TEXT
);
CREATE TABLE estadisticas_jornada (
    jugador_id INTEGER NOT NULL,
    jornada_id INTEGER NOT NULL,
    partido_id INTEGER,
    equipo_id INTEGER,
    rival_id INTEGER,
    local INTEGER,
    goles_favor INTEGER,
    goles_contra INTEGER,
    puntos INTEGER,
    valor_inicio INTEGER,
    minutos INTEGER,
    nota REAL,
    estadisticas TEXT,
    sin_datos INTEGER NOT NULL DEFAULT 0,
    leido_en TEXT NOT NULL,
    PRIMARY KEY (jugador_id, jornada_id)
);
CREATE INDEX idx_estadisticas_jornada_jornada ON estadisticas_jornada (jornada_id)
"""

# Ofertas directas recibidas (Fase 4, D5). `vista_en` es la primera vez que las
# vemos (Mister solo da un "hace 2 horas"); `trueque` es una lista JSON de ids.
_MIGRACION_5 = """
CREATE TABLE ofertas_recibidas (
    oferta_id INTEGER PRIMARY KEY,
    jugador_id INTEGER NOT NULL,
    ofertante_id INTEGER NOT NULL,
    importe INTEGER NOT NULL,
    tipo TEXT NOT NULL,
    dias_cesion INTEGER NOT NULL DEFAULT 0,
    trueque TEXT NOT NULL,
    estado TEXT NOT NULL,
    publica INTEGER NOT NULL,
    caduca TEXT,
    vista_en TEXT NOT NULL,
    actualizada_en TEXT NOT NULL
);
CREATE INDEX idx_ofertas_recibidas_jugador ON ofertas_recibidas (jugador_id)
"""

# Datos de cláusula de cada jugador (Fase 4, D4): `floor`, multiplicador, paso actual
# (`default` de la API) y escudo. Nulos en las filas leídas antes de esta migración.
_MIGRACION_6 = """
ALTER TABLE plantillas_snapshot ADD COLUMN clausula_floor INTEGER;
ALTER TABLE plantillas_snapshot ADD COLUMN clausula_multiplicador REAL;
ALTER TABLE plantillas_snapshot ADD COLUMN clausula_paso INTEGER;
ALTER TABLE plantillas_snapshot ADD COLUMN escudo INTEGER
"""

# Último aviso de Telegram enviado de cada clase (Fase 5): `firma` es un hash de lo que
# lo motivó, para no repetir el aviso mientras no cambie.
_MIGRACION_7 = """
CREATE TABLE avisos_enviados (
    clave TEXT PRIMARY KEY,
    firma TEXT NOT NULL,
    enviado_en TEXT NOT NULL
)
"""

# Tareas programadas ya hechas (Fase 6): el modo servicio y `pendientes` no repiten
# una tarea ni la pierden si el equipo estaba apagado. `clave` la identifica (p. ej.
# "informe:2026-10-28" o "prejornada:4052").
_MIGRACION_8 = """
CREATE TABLE tareas_hechas (
    clave TEXT PRIMARY KEY,
    tipo TEXT NOT NULL,
    momento TEXT NOT NULL,
    hecha_en TEXT NOT NULL,
    estado TEXT NOT NULL
)
"""

# Evaluación de las recomendaciones (Fase 7): el valor a 1 y 3 días además del de 7,
# si la puja recomendada habría ganado (precio del feed) y cuándo se evaluó.
_MIGRACION_9 = """
ALTER TABLE resultado_recomendaciones ADD COLUMN delta_valor_1d INTEGER;
ALTER TABLE resultado_recomendaciones ADD COLUMN delta_valor_3d INTEGER;
ALTER TABLE resultado_recomendaciones ADD COLUMN ganaria INTEGER;
ALTER TABLE resultado_recomendaciones ADD COLUMN evaluado_en TEXT
"""

# Protección de liga (Fase 7): la liga (`id_community`) de la que son los datos y mi
# `id_uc` en ella. Una sola fila; se fija la primera vez y se cambia solo a propósito
# (`python main.py liga --cambiar`).
_MIGRACION_10 = """
CREATE TABLE liga (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    id_community INTEGER NOT NULL,
    manager_id INTEGER NOT NULL,
    desde TEXT NOT NULL
)
"""

# Épocas (Fase 7): cuándo empieza cada ciclo de la liga (un reinicio que decidan los
# managers, o una temporada nueva). No se borra nada: lo que es de la liga (la
# clasificación, el patrimonio) se cuenta desde el inicio de la época. `origen`:
# "detectada" (los puntos de todos bajaron) o "manual" (`python main.py reinicio`).
_MIGRACION_11 = """
CREATE TABLE epocas (
    inicio TEXT PRIMARY KEY,
    origen TEXT NOT NULL,
    anotada_en TEXT NOT NULL
)
"""

# El detalle de cada recomendación (Fase 7): sin él no se sabe qué once se recomendó
# (solo el capitán), y no se puede evaluar la alineación.
_MIGRACION_12 = """
ALTER TABLE recomendaciones ADD COLUMN detalle_json TEXT
"""

# Datos fiables para medir y decidir (Fase 7, 2026-12-24). `jornada`: el número de la
# jornada de cada alineación probable (nulo = aún sin averiguar). `visto_en`: cuándo se
# leyó por primera vez ese resultado (`leido_en` se pisa al releer la ficha); nulo en
# las filas anteriores: no se sabe. `inferido`: 1 = no se ha leído, se deduce de que
# sus puntos no han cambiado que no jugó.
_MIGRACION_13 = """
ALTER TABLE alineaciones_probables ADD COLUMN jornada INTEGER;
ALTER TABLE puntos_jornada ADD COLUMN visto_en TEXT;
ALTER TABLE puntos_jornada ADD COLUMN inferido INTEGER NOT NULL DEFAULT 0;
ALTER TABLE estadisticas_jornada ADD COLUMN visto_en TEXT
"""

# El catálogo de Mister, solo cuando algo cambia: los puntos totales de un jugador el
# lunes menos los del viernes son los de su partido (sin esperar a releer su ficha ni a
# que acabe la jornada), y su estado es la reserva si falla la fuente de lesiones.
_MIGRACION_14 = """
CREATE TABLE catalogo_cambios (
    jugador_id INTEGER NOT NULL,
    leido_en TEXT NOT NULL,
    puntos INTEGER NOT NULL,
    estado TEXT,
    PRIMARY KEY (jugador_id, leido_en)
) WITHOUT ROWID
"""

# Jugadores que el usuario no quiere que se le vuelva a decir que venda (botón "No me lo
# repitas" del menú), hasta cuándo.
_MIGRACION_15 = """
CREATE TABLE ventas_calladas (
    jugador_id INTEGER PRIMARY KEY,
    accion TEXT NOT NULL,
    hasta TEXT NOT NULL
)
"""

# Cuándo se juega de verdad cada partido (`calendario.inicio` es el de la jornada: en la
# 23, con cuatro equipos adelantados a diciembre, dice diciembre para todos). Solo se
# sabe del próximo de cada equipo.
_MIGRACION_16 = """
ALTER TABLE calendario ADD COLUMN fecha_partido TEXT
"""

MIGRACIONES: list[str] = [
    _MIGRACION_1,
    _MIGRACION_2,
    _MIGRACION_3,
    _MIGRACION_4,
    _MIGRACION_5,
    _MIGRACION_6,
    _MIGRACION_7,
    _MIGRACION_8,
    _MIGRACION_9,
    _MIGRACION_10,
    _MIGRACION_11,
    _MIGRACION_12,
    _MIGRACION_13,
    _MIGRACION_14,
    _MIGRACION_15,
    _MIGRACION_16,
]

# De los estados del catálogo de Mister solo se ha visto "injury"; los demás son los
# nombres probables. Uno desconocido se guarda igual, pero no dice nada al motor.
_ESTADOS_MISTER = {
    "injury": "lesion",
    "suspended": "sancion",
    "suspension": "sancion",
    "doubt": "duda",
}
_ULTIMO_CATALOGO = """
SELECT c.jugador_id, c.puntos, c.estado FROM catalogo_cambios c
JOIN (SELECT jugador_id, MAX(leido_en) AS leido_en FROM catalogo_cambios
      WHERE leido_en <= ? GROUP BY jugador_id) u
ON u.jugador_id = c.jugador_id AND u.leido_en = c.leido_en
"""

# Con un partido aplazado, Mister da como "jugado con 0 puntos" el once que se había
# anunciado (jornada 8 de 2026: 22 titulares de un partido que se jugó dos meses
# después). Una lectura de antes del fin solo se pone en duda si la jornada dura más de
# lo normal (tiene un partido suelto) y no consta que ese partido (jornada, rival) ya
# se hubiera jugado: alguien con puntos, según la ficha o las estadísticas, que no se
# pisan al releer la ficha.
_CTE_JUGADOS_PRONTO = """
WITH jugados_pronto AS (
    SELECT DISTINCT q.jornada_id, q.rival_id
    FROM puntos_jornada q JOIN jornadas k ON k.jornada_id = q.jornada_id
    WHERE COALESCE(q.visto_en, q.leido_en) < k.fin AND q.puntos <> 0
    UNION
    SELECT e.jornada_id, e.rival_id
    FROM estadisticas_jornada e JOIN jornadas k ON k.jornada_id = e.jornada_id
    WHERE e.leido_en < k.fin AND e.puntos <> 0
)
"""
_LECTURA_VALIDA = """(p.leido_en >= j.fin
    OR julianday(j.fin) - julianday(j.inicio) <= 6 OR EXISTS (
    SELECT 1 FROM jugados_pronto x
    WHERE x.jornada_id = p.jornada_id AND x.rival_id IS p.rival_id))"""
# Mister tarda en cerrar los puntos de una jornada: antes de este margen no se deduce
# de unos puntos iguales que un jugador no jugó.
_MARGEN_INFERIR = timedelta(hours=12)

# "penalty" es un gol de penalti ("missed_penalty" es el fallado).
_GOLES = {"goal", "penalty"}

# `leido_en` conserva la PRIMERA lectura de cada valor: sirve para detectar a qué
# hora actualiza Mister los valores.
_UPSERT_VALOR = """
INSERT INTO valores_historicos (jugador_id, fecha, valor, fuente, leido_en)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(jugador_id, fecha) DO UPDATE SET
    valor = excluded.valor, fuente = excluded.fuente, leido_en = excluded.leido_en
WHERE valores_historicos.valor != excluded.valor
    OR valores_historicos.fuente = 'anterior'
"""


_TIPOS = {"clause": "clausulazo", "loan": "cesion", "loan_back": "vuelta_cesion"}


def tipo_traspaso(t: Traspaso) -> str:
    if t.tipo == "normal":
        if t.origen_id is None:
            return "compra"
        if t.destino_id is None:
            return "venta"
        return "traspaso"
    return _TIPOS.get(t.tipo, t.tipo)


def _clausula_de(f: sqlite3.Row) -> dict:
    """Valor, cláusula y protección de una fila de `plantillas_snapshot`. `escudo` es
    None (y no False) si la fila es anterior a la migración 6."""
    return {
        "valor": f["valor"],
        "clausula": f["clausula"],
        "clausula_floor": f["clausula_floor"],
        "clausula_multiplicador": f["clausula_multiplicador"],
        "clausula_paso": f["clausula_paso"],
        "escudo": None if f["escudo"] is None else bool(f["escudo"]),
        "protegido_hasta": datetime.fromisoformat(f["protegido_hasta"]),
    }


# Una oferta se resuelve en el mercado siguiente a su cierre o antes (dura hasta dos
# mercados): la compra empareja con la oferta del jugador que cerraba hasta 27 h
# después o 3 h antes (como en `core/backtest_rivales.py`).
_EMPAREJAR_ANTES = timedelta(hours=27)
_EMPAREJAR_DESPUES = timedelta(hours=3)


def _salida_de(ofertas, fecha: datetime) -> int | None:
    """El precio de salida de la oferta vista con que empareja una compra."""
    candidatas = [
        (cierre, salida)
        for cierre, salida in ofertas
        if fecha - _EMPAREJAR_DESPUES <= cierre <= fecha + _EMPAREJAR_ANTES
    ]
    return min(candidatas)[1] if candidatas else None


def _normalizar(texto: str) -> str:
    """Sin tildes ni mayúsculas, para buscar nombres."""
    sin_tildes = unicodedata.normalize("NFKD", texto)
    limpio = "".join(c for c in sin_tildes if not unicodedata.combining(c))
    return limpio.lower().strip()


class BaseDatos:
    def __init__(self, ruta: Path | str) -> None:
        self._ruta = ruta
        self._con = sqlite3.connect(ruta)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA foreign_keys = ON")
        self._migrar()

    def __enter__(self) -> BaseDatos:
        return self

    def __exit__(self, *_exc) -> None:
        self.cerrar()

    def cerrar(self) -> None:
        self._con.close()

    def copiar_a(self, destino: Path) -> None:
        """Copia completa de la BD en `destino` con la copia en caliente de SQLite:
        vale aunque otro proceso esté escribiendo a la vez."""
        copia = sqlite3.connect(destino)
        try:
            self._con.backup(copia)
        finally:
            copia.close()

    @property
    def version(self) -> int:
        return self._con.execute("PRAGMA user_version").fetchone()[0]

    # --- Migraciones ------------------------------------------------------------

    def _migrar(self) -> None:
        actual = self.version
        if actual >= len(MIGRACIONES):
            return
        if actual >= 1:
            self._copia_seguridad(actual)
        for numero in range(actual + 1, len(MIGRACIONES) + 1):
            self._aplicar(numero, MIGRACIONES[numero - 1])

    def _copia_seguridad(self, version: int) -> None:
        if str(self._ruta) == ":memory:":
            return
        ruta = Path(self._ruta)
        if ruta.is_file():
            copia = ruta.with_name(f"{ruta.name}.v{version}.bak")
            shutil.copy2(ruta, copia)
            log.info("copia de seguridad previa a migrar: %s", copia.name)

    def _aplicar(self, numero: int, sql: str) -> None:
        """Una migración y su número de versión van en la misma transacción."""
        sentencias = [s.strip() for s in sql.split(";") if s.strip()]
        try:
            self._con.execute("BEGIN")
            for sentencia in sentencias:
                self._con.execute(sentencia)
            self._con.execute(f"PRAGMA user_version = {int(numero)}")
            self._con.commit()
        except sqlite3.Error:
            self._con.rollback()
            raise

    # --- Escrituras -------------------------------------------------------------

    def guardar_jugadores(
        self, catalogo: Iterable[JugadorCatalogo], leido_en: datetime
    ) -> None:
        catalogo = list(catalogo)
        ts = _iso(leido_en)
        with self._con:
            activos = self._con.execute(
                "SELECT COUNT(*) FROM jugadores WHERE activo = 1"
            ).fetchone()[0]
            self._con.executemany(
                """
                INSERT INTO jugadores
                    (id, nombre, posicion, equipo_id, activo, actualizado_en)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(id) DO UPDATE SET
                    nombre = excluded.nombre, posicion = excluded.posicion,
                    equipo_id = excluded.equipo_id, activo = 1,
                    actualizado_en = excluded.actualizado_en
                """,
                [
                    (j.jugador_id, j.nombre, j.posicion, j.equipo_id, ts)
                    for j in catalogo
                ],
            )
            # La lista es el catálogo completo: los que faltan ya no existen en Mister.
            vigentes = {j.jugador_id for j in catalogo}
            if len(vigentes) < _MINIMO_CATALOGO * activos:
                log.warning(
                    "catálogo con %d jugadores (había %d activos): no se desactiva",
                    len(vigentes),
                    activos,
                )
                return
            todos = {f[0] for f in self._con.execute("SELECT id FROM jugadores")}
            self._con.executemany(
                "UPDATE jugadores SET activo = 0 WHERE id = ?",
                [(i,) for i in todos - vigentes],
            )

    def guardar_cambios_catalogo(
        self, catalogo: Iterable[JugadorCatalogo], leido_en: datetime
    ) -> int:
        """Los puntos totales y el estado (lesión, sanción) de cada jugador, solo si
        han cambiado desde la última vez. Devuelve cuántos."""
        ultimos = {
            f["jugador_id"]: (f["puntos"], f["estado"])
            for f in self._con.execute(_ULTIMO_CATALOGO, ("9999",))
        }
        ts = _iso(leido_en)
        nuevas = [
            (j.jugador_id, ts, j.puntos, j.estado)
            for j in catalogo
            if ultimos.get(j.jugador_id) != (j.puntos, j.estado)
        ]
        with self._con:
            self._con.executemany(
                "INSERT OR REPLACE INTO catalogo_cambios VALUES (?, ?, ?, ?)", nuevas
            )
        return len(nuevas)

    def estados_catalogo_en(self, fecha_corte: datetime) -> list[dict]:
        """Los que Mister daba por lesionados, sancionados o en duda, con la forma de
        `estados_externos_en`: la reserva cuando falla la fuente de lesiones."""
        dia = dia_madrid(fecha_corte)
        return [
            {
                "jugador_id": f["jugador_id"],
                "fuente": "mister",
                "fecha": dia,
                "estado": _ESTADOS_MISTER[f["estado"]],
                "probabilidad": None,
                "vuelta": None,
            }
            for f in self._con.execute(_ULTIMO_CATALOGO, (_iso(fecha_corte),))
            if f["estado"] in _ESTADOS_MISTER
        ]

    def guardar_valores_catalogo(
        self, catalogo: Iterable[JugadorCatalogo], leido_en: datetime
    ) -> None:
        dia, ts = _marcas(leido_en)
        with self._con:
            self._con.executemany(
                _UPSERT_VALOR,
                [(j.jugador_id, dia, j.valor, "catalogo", ts) for j in catalogo],
            )
            # Con el equipo apagado un día faltaba el valor de ayer, y la tendencia es
            # sobre todo lo que se movió ayer. Va marcado: cualquier otra lectura vale
            # más (antes de la actualización de Mister, "ayer" aún es anteayer).
            ayer = (date.fromisoformat(dia) - timedelta(days=1)).isoformat()
            self._con.executemany(
                "INSERT INTO valores_historicos "
                "(jugador_id, fecha, valor, fuente, leido_en) "
                "VALUES (?, ?, ?, 'anterior', ?) ON CONFLICT(jugador_id, fecha) "
                "DO UPDATE SET valor = excluded.valor, leido_en = excluded.leido_en "
                "WHERE valores_historicos.fuente = 'anterior' "
                "AND valores_historicos.valor != excluded.valor",
                [
                    (j.jugador_id, ayer, j.valor_anterior, ts)
                    for j in catalogo
                    if j.valor_anterior is not None
                ],
            )

    def guardar_ficha(self, detalle: JugadorDetalle, leido_en: datetime) -> None:
        ts = _iso(leido_en)
        # La primera lectura de una ficha trae la temporada entera: de lo ya acabado no
        # se sabe cuándo se habría visto (sin esto, tras un backfill el backtesting
        # mediría a los modelos sin ningún historial).
        antes = self._con.execute(
            "SELECT ficha_leida_en FROM jugadores WHERE id = ?", (detalle.jugador_id,)
        ).fetchone()
        primera = antes is None or antes["ficha_leida_en"] is None
        with self._con:
            self._con.execute(
                """
                INSERT INTO jugadores
                    (id, nombre, posicion, equipo_id, activo, puntos_ficha,
                     ficha_leida_en, actualizado_en)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    nombre = excluded.nombre, posicion = excluded.posicion,
                    equipo_id = excluded.equipo_id,
                    puntos_ficha = excluded.puntos_ficha,
                    ficha_leida_en = excluded.ficha_leida_en,
                    actualizado_en = excluded.actualizado_en
                """,
                (
                    detalle.jugador_id,
                    detalle.nombre,
                    detalle.posicion,
                    detalle.equipo_id,
                    detalle.puntos,
                    ts,
                    ts,
                ),
            )
            self._con.executemany(
                _UPSERT_VALOR,
                [
                    (detalle.jugador_id, fecha.isoformat(), valor, "ficha", ts)
                    for fecha, valor in detalle.historico_valor
                ],
            )
            self._con.executemany(
                """
                INSERT INTO puntos_jornada
                    (jugador_id, jornada_id, jornada, puntos, jugo, titular,
                     sustituido, goles, asistencias, tarjetas, eventos, rival_id,
                     lesionado, leido_en, visto_en)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(jugador_id, jornada_id) DO UPDATE SET
                    visto_en = CASE WHEN puntos IS excluded.puntos
                        AND jugo IS excluded.jugo THEN visto_en
                        ELSE excluded.visto_en END,
                    inferido = 0,
                    jornada = excluded.jornada, puntos = excluded.puntos,
                    jugo = excluded.jugo, titular = excluded.titular,
                    sustituido = excluded.sustituido, goles = excluded.goles,
                    asistencias = excluded.asistencias, tarjetas = excluded.tarjetas,
                    eventos = excluded.eventos, rival_id = excluded.rival_id,
                    lesionado = excluded.lesionado, leido_en = excluded.leido_en
                """,
                # Las jornadas en que su equipo jugó y él no también cuentan (rol).
                [
                    (
                        detalle.jugador_id,
                        p.jornada_id,
                        p.numero,
                        p.puntos,
                        int(p.jugo),
                        int(p.titular),
                        int(p.sustituido),
                        sum(e in _GOLES for e in p.eventos),
                        p.eventos.count("assist"),
                        sum(e.startswith(("yellow", "red")) for e in p.eventos),
                        ",".join(p.eventos),
                        p.rival_id,
                        int(p.lesionado),
                        ts,
                        None if primera and p.fin and _iso(p.fin) <= ts else ts,
                    )
                    for p in detalle.puntos_jornadas
                    if p.equipo_jugo or p.jugo
                ],
            )
            self._con.executemany(
                """
                INSERT INTO jornadas (jornada_id, numero, inicio, fin)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(jornada_id) DO UPDATE SET
                    numero = excluded.numero, inicio = excluded.inicio,
                    fin = excluded.fin
                """,
                [
                    (
                        p.jornada_id,
                        p.numero,
                        _iso(p.inicio) if p.inicio else None,
                        _iso(p.fin) if p.fin else None,
                    )
                    for p in detalle.puntos_jornadas
                ],
            )
            self._guardar_calendario(detalle)

    def guardar_estadisticas(
        self, est: EstadisticasJornada, leido_en: datetime
    ) -> None:
        with self._con:
            self._con.execute(
                """
                INSERT INTO estadisticas_jornada
                    (jugador_id, jornada_id, partido_id, equipo_id, rival_id, local,
                     goles_favor, goles_contra, puntos, valor_inicio, minutos, nota,
                     estadisticas, sin_datos, leido_en, visto_en)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?,
                    -- Si no se sabe cuándo se vieron sus puntos, tampoco esto.
                    CASE WHEN EXISTS (SELECT 1 FROM puntos_jornada
                        WHERE jugador_id = ? AND jornada_id = ? AND visto_en IS NULL)
                    THEN NULL ELSE ? END)
                ON CONFLICT(jugador_id, jornada_id) DO UPDATE SET
                    visto_en = CASE WHEN sin_datos = 0 AND puntos IS excluded.puntos
                        THEN visto_en ELSE excluded.visto_en END,
                    partido_id = excluded.partido_id, equipo_id = excluded.equipo_id,
                    rival_id = excluded.rival_id, local = excluded.local,
                    goles_favor = excluded.goles_favor,
                    goles_contra = excluded.goles_contra, puntos = excluded.puntos,
                    valor_inicio = excluded.valor_inicio, minutos = excluded.minutos,
                    nota = excluded.nota, estadisticas = excluded.estadisticas,
                    sin_datos = 0, leido_en = excluded.leido_en
                """,
                (
                    est.jugador_id, est.jornada_id, est.partido_id, est.equipo_id,
                    est.rival_id, int(est.local), est.goles_favor, est.goles_contra,
                    est.puntos, est.valor_inicio, est.minutos, est.nota,
                    json.dumps(est.estadisticas, sort_keys=True), _iso(leido_en),
                    est.jugador_id, est.jornada_id, _iso(leido_en),
                ),
            )  # fmt: skip

    def marcar_sin_estadisticas(
        self, jugador_id: int, jornada_id: int, leido_en: datetime
    ) -> None:
        with self._con:
            self._con.execute(
                """
                INSERT INTO estadisticas_jornada
                    (jugador_id, jornada_id, minutos, sin_datos, leido_en)
                VALUES (?, ?, 0, 1, ?)
                ON CONFLICT(jugador_id, jornada_id) DO UPDATE SET
                    minutos = 0, sin_datos = 1, leido_en = excluded.leido_en
                """,
                (jugador_id, jornada_id, _iso(leido_en)),
            )

    def _guardar_calendario(self, detalle: JugadorDetalle) -> None:
        """Partidos del equipo del jugador (también los futuros) y, si la ficha
        trae el próximo partido, quién juega en casa. Va dentro de la transacción
        de `guardar_ficha`."""
        self._con.executemany(
            """
            INSERT INTO calendario (jornada_id, jornada, equipo_id, rival_id, inicio)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(jornada_id, equipo_id) DO UPDATE SET
                jornada = excluded.jornada, rival_id = excluded.rival_id,
                inicio = excluded.inicio
            """,
            [
                (
                    p.jornada_id,
                    p.numero,
                    detalle.equipo_id,
                    p.rival_id,
                    _iso(p.inicio) if p.inicio else None,
                )
                for p in detalle.puntos_jornadas
                if p.rival_id is not None
            ],
        )
        partido = detalle.proximo_partido
        if partido is None:
            return
        # El rival puede no tener aún su fila: se crea con lo que se sabe.
        conocida = next(
            (p for p in detalle.puntos_jornadas if p.jornada_id == partido.jornada_id),
            None,
        )
        numero = conocida.numero if conocida else None
        inicio = _iso(conocida.inicio) if conocida and conocida.inicio else None
        self._con.executemany(
            """
            INSERT INTO calendario
                (jornada_id, jornada, equipo_id, rival_id, inicio, local,
                 fecha_partido)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(jornada_id, equipo_id) DO UPDATE SET
                rival_id = excluded.rival_id, local = excluded.local,
                fecha_partido = excluded.fecha_partido
            """,
            [
                (partido.jornada_id, numero, partido.local_id, partido.visitante_id,
                 inicio, 1, _iso(partido.fecha)),
                (partido.jornada_id, numero, partido.visitante_id, partido.local_id,
                 inicio, 0, _iso(partido.fecha)),
            ],
        )  # fmt: skip

    def guardar_equipos(
        self, equipos: Iterable[EquipoLaLiga], leido_en: datetime
    ) -> None:
        """`leido_en` solo por coherencia con los demás `guardar_*`: la tabla no
        guarda cuándo se leyó."""
        with self._con:
            self._con.executemany(
                """
                INSERT INTO equipos_laliga (id, nombre, activo) VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    nombre = excluded.nombre, activo = excluded.activo
                """,
                [(e.equipo_id, e.nombre, int(e.activo)) for e in equipos],
            )

    def guardar_estados_externos(
        self, estados: Iterable[EstadoExterno], leido_en: datetime
    ) -> None:
        """Foto del día de una fuente: se rehace entera, porque quien se recupera
        desaparece de la lista y su fila anterior sería falsa."""
        estados = list(estados)
        dia, ts = _marcas(leido_en)
        fuentes = {e.fuente for e in estados}
        with self._con:
            for fuente in fuentes:
                self._con.execute(
                    "DELETE FROM estado_jugador WHERE fuente = ? AND fecha = ?",
                    (fuente, dia),
                )
            self._con.executemany(
                """
                INSERT INTO estado_jugador
                    (fuente, fecha, id_externo, equipo_externo, nombre, estado,
                     probabilidad, detalle, desde, vuelta, leido_en)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(fuente, fecha, id_externo) DO UPDATE SET
                    equipo_externo = excluded.equipo_externo,
                    nombre = excluded.nombre, estado = excluded.estado,
                    probabilidad = excluded.probabilidad, detalle = excluded.detalle,
                    desde = excluded.desde, vuelta = excluded.vuelta,
                    leido_en = excluded.leido_en
                """,
                [
                    (
                        e.fuente, dia, e.id_externo, e.equipo_externo, e.nombre,
                        e.estado, e.probabilidad, e.detalle, e.desde, e.vuelta, ts,
                    )
                    for e in estados
                ],
            )  # fmt: skip

    def guardar_alineaciones_externas(
        self, alineaciones: Iterable[AlineacionExterna], leido_en: datetime
    ) -> None:
        """Se rehace cada partido del día que viene en la lectura."""
        alineaciones = list(alineaciones)
        dia, ts = _marcas(leido_en)
        partidos = {(a.fuente, a.partido_externo) for a in alineaciones}
        with self._con:
            self._con.executemany(
                "DELETE FROM alineaciones_probables "
                "WHERE fuente = ? AND fecha = ? AND partido_externo = ?",
                [(fuente, dia, partido) for fuente, partido in partidos],
            )
            self._con.executemany(
                """
                INSERT INTO alineaciones_probables
                    (fuente, fecha, partido_externo, id_externo, equipo_externo,
                     rol, probabilidad, leido_en)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(fuente, fecha, partido_externo, id_externo) DO UPDATE SET
                    equipo_externo = excluded.equipo_externo, rol = excluded.rol,
                    probabilidad = excluded.probabilidad, leido_en = excluded.leido_en
                """,
                [
                    (
                        a.fuente, dia, a.partido_externo, a.id_externo,
                        a.equipo_externo, a.rol, a.probabilidad, ts,
                    )
                    for a in alineaciones
                ],
            )  # fmt: skip

    def guardar_mapeo_equipos(
        self,
        fuente: str,
        emparejados: dict[str, tuple[int, str]],
        leido_en: datetime,
    ) -> None:
        """`emparejados`: id_externo → (equipo_id, método)."""
        ts = _iso(leido_en)
        with self._con:
            self._con.executemany(
                """
                INSERT INTO mapeo_equipos
                    (fuente, id_externo, equipo_id, metodo, actualizado_en)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(fuente, id_externo) DO UPDATE SET
                    equipo_id = excluded.equipo_id, metodo = excluded.metodo,
                    actualizado_en = excluded.actualizado_en
                """,
                [
                    (fuente, externo, equipo, metodo, ts)
                    for externo, (equipo, metodo) in emparejados.items()
                ],
            )

    def guardar_mapeo_jugadores(
        self,
        fuente: str,
        emparejados: dict[str, tuple[int, str, float]],
        leido_en: datetime,
    ) -> None:
        """`emparejados`: id_externo → (jugador_id, método, confianza)."""
        ts = _iso(leido_en)
        with self._con:
            self._con.executemany(
                """
                INSERT INTO mapeo_jugadores
                    (fuente, id_externo, jugador_id, metodo, confianza, actualizado_en)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(fuente, id_externo) DO UPDATE SET
                    jugador_id = excluded.jugador_id, metodo = excluded.metodo,
                    confianza = excluded.confianza,
                    actualizado_en = excluded.actualizado_en
                """,
                [
                    (fuente, externo, jugador, metodo, confianza, ts)
                    for externo, (jugador, metodo, confianza) in emparejados.items()
                ],
            )

    def guardar_mercado(
        self, ofertas: Iterable[OfertaMercado], leido_en: datetime
    ) -> None:
        dia, ts = _marcas(leido_en)
        with self._con:
            self._con.executemany(
                """
                INSERT INTO mercado_snapshot
                    (jugador_id, fecha_cierre, fecha, precio_salida, valor,
                     vendedor_id, leido_en)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(jugador_id, fecha_cierre) DO UPDATE SET
                    fecha = excluded.fecha, precio_salida = excluded.precio_salida,
                    valor = excluded.valor, vendedor_id = excluded.vendedor_id,
                    leido_en = excluded.leido_en
                """,
                [
                    (
                        o.jugador_id,
                        _iso(o.fecha_cierre),
                        dia,
                        o.precio_salida,
                        o.valor,
                        o.vendedor_id,
                        ts,
                    )
                    for o in ofertas
                ],
            )

    def guardar_ofertas_recibidas(
        self, ofertas: Iterable[OfertaRecibida], leido_en: datetime
    ) -> None:
        """Foto de las ofertas recibidas. Conserva `vista_en` (la primera lectura en
        que apareció). Las que estaban pendientes y ya no salen pasan a
        "desaparecida": aceptada, rechazada o retirada, no lo sabemos."""
        ofertas = list(ofertas)
        ts = _iso(leido_en)
        with self._con:
            self._con.executemany(
                """
                INSERT INTO ofertas_recibidas
                    (oferta_id, jugador_id, ofertante_id, importe, tipo, dias_cesion,
                     trueque, estado, publica, caduca, vista_en, actualizada_en)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(oferta_id) DO UPDATE SET
                    jugador_id = excluded.jugador_id,
                    ofertante_id = excluded.ofertante_id,
                    importe = excluded.importe, tipo = excluded.tipo,
                    dias_cesion = excluded.dias_cesion, trueque = excluded.trueque,
                    estado = excluded.estado, publica = excluded.publica,
                    caduca = excluded.caduca,
                    actualizada_en = excluded.actualizada_en
                """,
                [
                    (
                        o.oferta_id, o.jugador_id, o.ofertante_id, o.importe, o.tipo,
                        o.dias_cesion, json.dumps(list(o.trueque)), o.estado,
                        int(o.publica), _iso(o.caduca) if o.caduca else None, ts, ts,
                    )
                    for o in ofertas
                ],
            )  # fmt: skip
            vigentes = {o.oferta_id for o in ofertas}
            pendientes = {
                f["oferta_id"]
                for f in self._con.execute(
                    "SELECT oferta_id FROM ofertas_recibidas WHERE estado = 'pending'"
                )
            }
            self._con.executemany(
                "UPDATE ofertas_recibidas SET estado = 'desaparecida', "
                "actualizada_en = ? WHERE oferta_id = ?",
                [(ts, i) for i in pendientes - vigentes],
            )

    def guardar_clasificacion(
        self, managers: Iterable[Manager], mi_id: int, leido_en: datetime
    ) -> None:
        managers = list(managers)
        dia, ts = _marcas(leido_en)
        with self._con:
            self._con.executemany(
                """
                INSERT INTO managers (id, nombre, es_yo, activo, actualizado_en)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    nombre = excluded.nombre, es_yo = excluded.es_yo,
                    activo = excluded.activo, actualizado_en = excluded.actualizado_en
                """,
                [
                    (
                        m.manager_id,
                        m.nombre,
                        int(m.manager_id == mi_id),
                        int(m.activo),
                        ts,
                    )
                    for m in managers
                ],
            )
            self._con.executemany(
                """
                INSERT INTO clasificacion_snapshot
                    (fecha, manager_id, posicion, puntos_totales, puntos_jornada,
                     valor_equipo, leido_en)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(fecha, manager_id) DO UPDATE SET
                    posicion = excluded.posicion,
                    puntos_totales = excluded.puntos_totales,
                    puntos_jornada = excluded.puntos_jornada,
                    valor_equipo = excluded.valor_equipo, leido_en = excluded.leido_en
                """,
                [
                    (
                        dia,
                        m.manager_id,
                        m.posicion,
                        m.puntos,
                        m.puntos_jornada,
                        m.valor_equipo,
                        ts,
                    )
                    for m in managers
                ],
            )

    def guardar_plantilla(
        self, plantilla: Plantilla, leido_en: datetime, proteccion_dias: int
    ) -> None:
        dia, ts = _marcas(leido_en)
        proteccion = timedelta(days=proteccion_dias)
        with self._con:
            # Se rehace entera: un jugador vendido entre dos lecturas desaparece.
            self._con.execute(
                "DELETE FROM plantillas_snapshot WHERE fecha = ? AND manager_id = ?",
                (dia, plantilla.manager_id),
            )
            self._con.executemany(
                """
                INSERT INTO plantillas_snapshot
                    (fecha, manager_id, jugador_id, valor, clausula, fecha_compra,
                     protegido_hasta, origen, en_venta, leido_en, clausula_floor,
                     clausula_multiplicador, clausula_paso, escudo)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        dia,
                        plantilla.manager_id,
                        j.jugador_id,
                        j.valor,
                        j.clausula,
                        _iso(j.fecha_compra),
                        _iso(j.fecha_compra + proteccion),
                        j.origen,
                        int(j.en_venta),
                        ts,
                        j.clausula_floor,
                        j.clausula_multiplicador,
                        j.clausula_paso,
                        int(j.escudo),
                    )
                    for j in plantilla.jugadores
                ],
            )
            if plantilla.saldo is not None:
                self._con.execute(
                    """
                    INSERT INTO saldo_snapshot
                        (fecha, manager_id, saldo, saldo_futuro, es_estimado, leido_en)
                    VALUES (?, ?, ?, ?, 0, ?)
                    ON CONFLICT(fecha, manager_id) DO UPDATE SET
                        saldo = excluded.saldo, saldo_futuro = excluded.saldo_futuro,
                        es_estimado = 0, leido_en = excluded.leido_en
                    """,
                    (
                        dia,
                        plantilla.manager_id,
                        plantilla.saldo.actual,
                        plantilla.saldo.futuro,
                        ts,
                    ),
                )

    def guardar_eventos(self, eventos: Iterable[EventoLiga]) -> None:
        eventos = list(eventos)
        traspasos = [
            (
                e.evento_id,
                t.jugador_id,
                _iso(e.fecha_efectiva),
                tipo_traspaso(t),
                t.destino_id,
                t.origen_id,
                t.precio,
                t.dias_cesion,
            )
            for e in eventos
            for t in e.traspasos
        ]
        resultados = [
            (
                e.jornada_id,
                r.manager_id,
                r.posicion,
                r.puntos,
                r.valor_equipo,
                int(r.saldo_negativo),
                r.cobro,
            )
            for e in eventos
            if e.jornada_id is not None
            for r in e.resultados
        ]
        with self._con:
            self._con.executemany(
                """
                INSERT INTO eventos_liga
                    (evento_id, jugador_id, fecha, tipo, comprador_id,
                     vendedor_id, precio, dias_cesion)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evento_id, jugador_id) DO UPDATE SET
                    fecha = excluded.fecha, tipo = excluded.tipo,
                    comprador_id = excluded.comprador_id,
                    vendedor_id = excluded.vendedor_id,
                    precio = excluded.precio,
                    dias_cesion = excluded.dias_cesion
                """,
                traspasos,
            )
            self._con.executemany(
                """
                INSERT INTO resultados_jornada
                    (jornada_id, manager_id, posicion, puntos, valor_equipo,
                     saldo_negativo, cobro)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(jornada_id, manager_id) DO UPDATE SET
                    posicion = excluded.posicion, puntos = excluded.puntos,
                    valor_equipo = excluded.valor_equipo,
                    saldo_negativo = excluded.saldo_negativo,
                    cobro = excluded.cobro
                """,
                resultados,
            )

    def iniciar_ejecucion(self, tipo: str, inicio: datetime) -> int:
        with self._con:
            cursor = self._con.execute(
                "INSERT INTO ejecuciones (tipo, inicio, estado) "
                "VALUES (?, ?, 'en_curso')",
                (tipo, _iso(inicio)),
            )
        return int(cursor.lastrowid)

    def terminar_ejecucion(
        self,
        ejecucion_id: int,
        fin: datetime,
        estado: str,
        peticiones: int | None,
        error: str | None = None,
    ) -> None:
        with self._con:
            self._con.execute(
                "UPDATE ejecuciones SET fin = ?, estado = ?, peticiones = ?, error = ? "
                "WHERE id = ?",
                (_iso(fin), estado, peticiones, error, ejecucion_id),
            )

    # --- Lecturas ---------------------------------------------------------------

    def historico_valor(
        self, jugador_id: int, dias: int | None = None, hoy: date | None = None
    ) -> list[tuple[date, int]]:
        sql = "SELECT fecha, valor FROM valores_historicos WHERE jugador_id = ?"
        params: list = [jugador_id]
        if dias is not None:
            hoy = hoy or dia_madrid(datetime.now(UTC))
            sql += " AND fecha > ?"
            params.append((hoy - timedelta(days=dias)).isoformat())
        filas = self._con.execute(sql + " ORDER BY fecha", params).fetchall()
        return [(date.fromisoformat(f["fecha"]), f["valor"]) for f in filas]

    def puntos_ultimas(
        self, jugador_id: int, n: int, ahora: datetime | None = None
    ) -> list[tuple[int, int | str | None]]:
        """(jornada, puntos) de las `n` últimas por fecha: None si no jugó y, de las ya
        acabadas (con `ahora`), «?» si han acabado después de leer su ficha. Solo con
        las que jugó, cinco suplencias seguidas no se veían."""
        filas = self._con.execute(
            "SELECT j.numero, p.puntos, p.leido_en, j.inicio "
            "FROM jornadas j CROSS JOIN jugadores g LEFT JOIN puntos_jornada p "
            "ON p.jornada_id = j.jornada_id AND p.jugador_id = g.id "
            "WHERE g.id = ? AND (p.puntos IS NOT NULL OR (j.fin <= ? AND "
            "(p.leido_en IS NOT NULL OR j.fin > COALESCE(g.ficha_leida_en, '')))) "
            "ORDER BY j.inicio IS NULL, j.inicio DESC, j.jornada_id DESC LIMIT ?",
            (jugador_id, _iso(ahora) if ahora else "", n),
        ).fetchall()
        return [
            (f["numero"], f["puntos"] if f["leido_en"] else "?")
            for f in reversed(filas)
        ]

    def ultima_fecha_evento(self) -> datetime | None:
        maxima = self._con.execute("SELECT MAX(fecha) FROM eventos_liga").fetchone()[0]
        return datetime.fromisoformat(maxima) if maxima else None

    def fichas_pendientes(
        self,
        catalogo: Iterable[JugadorCatalogo],
        relevantes: Iterable[Iterable[int]] = (),
        jornada_acabada: datetime | None = None,
    ) -> list[int]:
        """Ids del catálogo cuya ficha falta (nunca leída) o está desfasada (su total
        de puntos ha cambiado), y los `relevantes` (grupos por orden de importancia: los
        míos, los del mercado y los de los rivales) leídos antes del fin de la última
        jornada acabada (`jornada_acabada`): quien no juega no cambia de puntos y su
        ficha no se relee, así que no quedaría que su equipo jugó y él no.

        Orden: las nunca leídas, después las de los relevantes (desfasadas o tras la
        jornada), grupo a grupo, y al final las demás desfasadas; dentro de cada grupo,
        las más antiguas primero. Con los tres grupos juntos, a una semana de la jornada
        17 aún faltaban 8 de mis 18. Antes los relevantes iban al final y, con 40 fichas
        por recogida, a un día de la jornada a 85 de 125 les faltaba la anterior
        (auditoría 2026-11-19, M1-2)."""
        guardadas = {
            f["id"]: (f["puntos_ficha"], f["ficha_leida_en"])
            for f in self._con.execute(
                "SELECT id, puntos_ficha, ficha_leida_en FROM jugadores"
            )
        }
        grupo_de: dict[int, int] = {}
        for n, grupo in enumerate(relevantes):
            for jid in grupo:
                grupo_de.setdefault(jid, n)
        limite = _iso(jornada_acabada) if jornada_acabada is not None else None
        nunca, de_relevantes, desfasadas = [], [], []
        for j in catalogo:
            puntos, leida = guardadas.get(j.jugador_id, (None, None))
            if leida is None:
                nunca.append(j.jugador_id)
            elif j.jugador_id in grupo_de and (
                puntos != j.puntos or (limite is not None and leida < limite)
            ):
                de_relevantes.append((grupo_de[j.jugador_id], leida, j.jugador_id))
            elif puntos != j.puntos:
                desfasadas.append((leida, j.jugador_id))
        return (
            nunca
            + [i for *_, i in sorted(de_relevantes)]
            + [i for _, i in sorted(desfasadas)]
        )

    def estadisticas_pendientes(
        self, limite: int | None = None
    ) -> list[tuple[int, int]]:
        """Pares (jugador_id, jornada_id) en que jugó según `puntos_jornada` y de los
        que aún no hay estadísticas (ni marca de "sin datos"). Primero los más
        recientes: son los que más pesan en el motor. Una marca de "sin datos" puesta
        antes de que acabara la jornada (partido aplazado) se vuelve a pedir una vez,
        cuando su ficha ya se ha leído después."""
        sql = (
            "SELECT p.jugador_id, p.jornada_id FROM puntos_jornada p "
            "LEFT JOIN estadisticas_jornada e "
            "ON e.jugador_id = p.jugador_id AND e.jornada_id = p.jornada_id "
            "LEFT JOIN jornadas j ON j.jornada_id = p.jornada_id "
            "WHERE p.jugo = 1 AND (e.jugador_id IS NULL OR (e.sin_datos = 1 "
            "AND e.leido_en < j.fin AND p.leido_en >= j.fin)) "
            "ORDER BY p.jornada_id DESC, p.jugador_id"
        )
        params: tuple = ()
        if limite is not None:
            sql += " LIMIT ?"
            params = (limite,)
        return [
            (f["jugador_id"], f["jornada_id"]) for f in self._con.execute(sql, params)
        ]

    def faltan_jornadas(self) -> bool:
        return self._con.execute("SELECT 1 FROM jornadas LIMIT 1").fetchone() is None

    def jugador_activo(self) -> int | None:
        """Un jugador activo cualquiera (el de menor id), para bajar su ficha."""
        fila = self._con.execute(
            "SELECT MIN(id) FROM jugadores WHERE activo = 1"
        ).fetchone()
        return fila[0]

    def estadisticas_de(self, jugador_id: int) -> list[EstadisticasJornada]:
        filas = self._con.execute(
            "SELECT * FROM estadisticas_jornada "
            "WHERE jugador_id = ? AND sin_datos = 0 ORDER BY jornada_id",
            (jugador_id,),
        )
        return [
            EstadisticasJornada(
                jugador_id=f["jugador_id"],
                jornada_id=f["jornada_id"],
                partido_id=f["partido_id"],
                equipo_id=f["equipo_id"],
                rival_id=f["rival_id"],
                local=bool(f["local"]),
                goles_favor=f["goles_favor"],
                goles_contra=f["goles_contra"],
                puntos=f["puntos"],
                valor_inicio=f["valor_inicio"],
                minutos=f["minutos"],
                nota=f["nota"],
                estadisticas=json.loads(f["estadisticas"]),
            )
            for f in filas
        ]

    def equipos(self) -> list[EquipoLaLiga]:
        filas = self._con.execute(
            "SELECT id, nombre, activo FROM equipos_laliga ORDER BY id"
        ).fetchall()
        return [EquipoLaLiga(f["id"], f["nombre"], bool(f["activo"])) for f in filas]

    def mapeo_equipos(self, fuente: str) -> dict[str, int]:
        filas = self._con.execute(
            "SELECT id_externo, equipo_id FROM mapeo_equipos WHERE fuente = ?",
            (fuente,),
        )
        return {f["id_externo"]: f["equipo_id"] for f in filas}

    def mapeo_jugadores(self, fuente: str) -> dict[str, int]:
        filas = self._con.execute(
            "SELECT id_externo, jugador_id FROM mapeo_jugadores WHERE fuente = ?",
            (fuente,),
        )
        return {f["id_externo"]: f["jugador_id"] for f in filas}

    def jugadores_por_equipo(self) -> dict[int, list[tuple[int, str]]]:
        """Jugadores activos de cada equipo: (id, nombre)."""
        por_equipo: dict[int, list[tuple[int, str]]] = {}
        filas = self._con.execute(
            "SELECT id, nombre, equipo_id FROM jugadores "
            "WHERE activo = 1 AND equipo_id IS NOT NULL ORDER BY id"
        )
        for f in filas:
            por_equipo.setdefault(f["equipo_id"], []).append((f["id"], f["nombre"]))
        return por_equipo

    def equipos_sin_calendario(self, desde_jornada_id: int) -> list[int]:
        """Equipos activos a los que les falta alguna jornada desde la dada.

        No basta con una fila: la ficha del rival solo aporta el próximo partido.
        Sin la tabla `jornadas` rellena, basta con que tenga alguna.
        """
        total = self._con.execute(
            "SELECT COUNT(*) FROM jornadas WHERE jornada_id >= ?", (desde_jornada_id,)
        ).fetchone()[0]
        filas = self._con.execute(
            "SELECT e.id FROM equipos_laliga e LEFT JOIN calendario c "
            "ON c.equipo_id = e.id AND c.jornada_id >= ? WHERE e.activo = 1 "
            "GROUP BY e.id HAVING COUNT(c.jornada_id) < ? ORDER BY e.id",
            (desde_jornada_id, max(total, 1)),
        )
        return [f["id"] for f in filas]

    def ultima_jornada_jugada(self) -> int | None:
        """Mayor `jornada_id` con datos en `puntos_jornada` (según las fichas)."""
        maxima = self._con.execute("SELECT MAX(jornada_id) FROM puntos_jornada")
        return maxima.fetchone()[0]

    def inferir_no_jugaron(
        self, catalogo: Iterable[JugadorCatalogo], ahora: datetime
    ) -> int:
        """Anota como "no jugó" las jornadas acabadas que le faltan a quien tiene los
        mismos puntos que cuando se leyó su ficha, si su equipo jugó (algún compañero
        tiene puntos). Su ficha no se relee (sus puntos no cambian) y sin la fila el
        motor creería que sigue jugando como antes, y las jornadas quedarían a medias
        para medir a M1 y M2. Un 3-5 % serían "jugó y sacó 0"; al leer la ficha, la
        fila de verdad la sustituye. Devuelve cuántas anota."""
        puntos = {j.jugador_id: j.puntos for j in catalogo}
        limite, ts = _iso(ahora - _MARGEN_INFERIR), _iso(ahora)
        filas = self._con.execute(
            _CTE_JUGADOS_PRONTO
            + f"""
            , partidos_jugados AS (
                SELECT DISTINCT p.jornada_id, p.rival_id
                FROM puntos_jornada p JOIN jornadas j ON j.jornada_id = p.jornada_id
                WHERE p.puntos <> 0
            )
            SELECT a.id, a.puntos_ficha, j.jornada_id, j.numero, c.rival_id
            FROM jugadores a
            JOIN calendario c ON c.equipo_id = a.equipo_id
            JOIN jornadas j ON j.jornada_id = c.jornada_id
            JOIN partidos_jugados pj
                ON pj.jornada_id = c.jornada_id AND pj.rival_id = c.rival_id
            LEFT JOIN puntos_jornada p
                ON p.jugador_id = a.id AND p.jornada_id = j.jornada_id
            WHERE a.activo = 1 AND j.fin <= ? AND a.ficha_leida_en < j.fin
                AND (p.jugador_id IS NULL OR NOT {_LECTURA_VALIDA})
            """,
            (limite,),
        ).fetchall()
        nuevas = [
            (f["id"], f["jornada_id"], f["numero"], f["rival_id"], ts, ts)
            for f in filas
            if f["puntos_ficha"] is not None
            and puntos.get(f["id"]) == f["puntos_ficha"]
        ]
        with self._con:
            self._con.executemany(
                """
                INSERT INTO puntos_jornada
                    (jugador_id, jornada_id, jornada, puntos, jugo, titular,
                     sustituido, goles, asistencias, tarjetas, eventos, rival_id,
                     lesionado, leido_en, visto_en, inferido)
                VALUES (?, ?, ?, NULL, 0, 0, 0, 0, 0, 0, '', ?, 0, ?, ?, 1)
                ON CONFLICT(jugador_id, jornada_id) DO UPDATE SET
                    puntos = NULL, jugo = 0, titular = 0, sustituido = 0,
                    eventos = '', lesionado = 0, leido_en = excluded.leido_en,
                    visto_en = excluded.visto_en, inferido = 1
                """,
                nuevas,
            )
        return len(nuevas)

    def completar_jornada_alineaciones(self) -> int:
        """Pone la jornada a las alineaciones probables que no la tienen: la del
        calendario en que se enfrentan esos dos equipos (de las dos de la temporada,
        la más cercana al día de la lectura). No depende del texto de la web. Un
        partido con un equipo sin emparejar se queda sin jornada hasta que lo esté.
        Devuelve cuántos partidos completa."""
        partidos: dict[tuple[str, str], tuple[str, set[int]]] = {}
        for f in self._con.execute(
            "SELECT a.fuente, a.partido_externo, MAX(a.fecha) AS fecha, m.equipo_id "
            "FROM alineaciones_probables a JOIN mapeo_equipos m "
            "ON m.fuente = a.fuente AND m.id_externo = a.equipo_externo "
            "WHERE a.jornada IS NULL "
            "GROUP BY a.fuente, a.partido_externo, m.equipo_id"
        ):
            clave = (f["fuente"], f["partido_externo"])
            fecha, equipos = partidos.get(clave, (f["fecha"], set()))
            partidos[clave] = (max(fecha, f["fecha"]), equipos | {f["equipo_id"]})
        completados = []
        for (fuente, partido), (fecha, equipos) in partidos.items():
            if len(equipos) != 2:
                continue
            uno, otro = equipos
            jornada = self._con.execute(
                "SELECT j.numero FROM calendario c "
                "JOIN jornadas j ON j.jornada_id = c.jornada_id "
                "WHERE c.equipo_id = ? AND c.rival_id = ? AND j.inicio IS NOT NULL "
                "ORDER BY MIN(ABS(julianday(j.inicio) - julianday(?)), "
                "ABS(julianday(COALESCE(j.fin, j.inicio)) - julianday(?))) LIMIT 1",
                (uno, otro, fecha, fecha),
            ).fetchone()
            if jornada is not None:
                completados.append((jornada["numero"], fuente, partido))
        with self._con:
            self._con.executemany(
                "UPDATE alineaciones_probables SET jornada = ? "
                "WHERE fuente = ? AND partido_externo = ? AND jornada IS NULL",
                completados,
            )
        return len(completados)

    # --- Lecturas para el motor (logic/features.py) -------------------------------
    # Todas devuelven solo lo conocido a `fecha_corte` (nada posterior).

    def puntos_hasta(self, fecha_corte: datetime) -> list[dict]:
        """`puntos_jornada` de las jornadas terminadas (`fin` <= corte), con lo que ya
        se había leído entonces y sin las lecturas de un partido sin jugar."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            _CTE_JUGADOS_PRONTO
            + "SELECT p.jugador_id, p.jornada_id, p.jornada, p.puntos, "
            "COALESCE(p.jugo, p.puntos IS NOT NULL) AS jugo, p.titular, "
            "p.lesionado, p.rival_id "
            "FROM puntos_jornada p JOIN jornadas j ON j.jornada_id = p.jornada_id "
            "WHERE j.fin IS NOT NULL AND j.fin <= ? "
            "AND (p.visto_en IS NULL OR p.visto_en <= ?) "
            f"AND {_LECTURA_VALIDA} "
            "ORDER BY p.jornada_id, p.jugador_id",
            (ts, ts),
        )
        return [
            {
                "jugador_id": f["jugador_id"],
                "jornada_id": f["jornada_id"],
                "numero": f["jornada"],
                "puntos": f["puntos"],
                "jugo": bool(f["jugo"]),
                "titular": bool(f["titular"]),
                "lesionado": bool(f["lesionado"]),
                "rival_id": f["rival_id"],
            }
            for f in filas
        ]

    def partidos_jugados_antes(
        self, fecha_corte: datetime
    ) -> dict[tuple[int, int], datetime]:
        """(jornada_id, equipo_id) → cuándo se supo que había jugado su partido, de las
        jornadas sin acabar a `fecha_corte`: alguien de uno de los dos equipos ya tiene
        puntos en ella."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            "SELECT c.jornada_id, c.equipo_id, c.rival_id, "
            # `leido_en` se pisa al releer la ficha; `visto_en` no, pero es posterior.
            "MIN(MIN(p.leido_en, COALESCE(p.visto_en, p.leido_en))) AS visto "
            "FROM calendario c "
            "JOIN jornadas j ON j.jornada_id = c.jornada_id "
            "JOIN puntos_jornada p ON p.jornada_id = c.jornada_id "
            "AND p.rival_id = c.rival_id "
            "WHERE j.fin > ? AND p.puntos <> 0 AND p.leido_en >= j.inicio "
            "AND COALESCE(p.visto_en, p.leido_en) <= ? "
            "GROUP BY c.jornada_id, c.equipo_id, c.rival_id",
            (ts, ts),
        )
        jugados: dict[tuple[int, int], datetime] = {}
        for f in filas:
            visto = datetime.fromisoformat(f["visto"])
            for equipo in (f["equipo_id"], f["rival_id"]):
                clave = (f["jornada_id"], equipo)
                jugados[clave] = min(visto, jugados.get(clave, visto))
        return jugados

    def estadisticas_hasta(self, fecha_corte: datetime) -> list[dict]:
        """`estadisticas_jornada` de las jornadas terminadas, sin las marcadas como
        "sin datos" ni las leídas después. El JSON viene decodificado."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            "SELECT e.jugador_id, e.jornada_id, e.rival_id, e.local, e.puntos, "
            "e.valor_inicio, e.minutos, e.nota, e.estadisticas "
            "FROM estadisticas_jornada e "
            "JOIN jornadas j ON j.jornada_id = e.jornada_id "
            "WHERE e.sin_datos = 0 AND j.fin IS NOT NULL AND j.fin <= ? "
            "AND (e.visto_en IS NULL OR e.visto_en <= ?) "
            "ORDER BY e.jornada_id, e.jugador_id",
            (ts, ts),
        )
        return [
            {
                "jugador_id": f["jugador_id"],
                "jornada_id": f["jornada_id"],
                "rival_id": f["rival_id"],
                "local": None if f["local"] is None else bool(f["local"]),
                "puntos": f["puntos"],
                "valor_inicio": f["valor_inicio"],
                "minutos": f["minutos"],
                "nota": f["nota"],
                "estadisticas": json.loads(f["estadisticas"] or "{}"),
            }
            for f in filas
        ]

    def valores_hasta(self, dia: date, dias: int) -> list[dict]:
        """Valores de los últimos `dias` días hasta `dia` (incluido)."""
        filas = self._con.execute(
            "SELECT jugador_id, fecha, valor FROM valores_historicos "
            "WHERE fecha <= ? AND fecha > ? ORDER BY jugador_id, fecha",
            (dia.isoformat(), (dia - timedelta(days=dias)).isoformat()),
        )
        return [
            {
                "jugador_id": f["jugador_id"],
                "fecha": date.fromisoformat(f["fecha"]),
                "valor": f["valor"],
            }
            for f in filas
        ]

    def estados_externos_en(self, fecha_corte: datetime) -> list[dict]:
        """Estado de los jugadores en el último día con datos de cada fuente leído
        hasta el corte, ya emparejados con Mister (los no emparejados se descartan)."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            # El último día de cada fuente, una vez: como subconsulta de cada fila,
            # se recalculaba miles de veces.
            "WITH u AS MATERIALIZED (SELECT fuente, MAX(fecha) AS fecha "
            "FROM estado_jugador WHERE leido_en <= ? GROUP BY fuente) "
            "SELECT m.jugador_id, e.fuente, e.fecha, e.estado, e.probabilidad, "
            "e.vuelta, e.desde, e.detalle, e.id_externo "
            "FROM u CROSS JOIN estado_jugador e "
            "ON e.fuente = u.fuente AND e.fecha = u.fecha "
            "JOIN mapeo_jugadores m "
            "ON m.fuente = e.fuente AND m.id_externo = e.id_externo "
            "WHERE e.leido_en <= ? "
            "ORDER BY e.fuente, m.jugador_id",
            (ts, ts),
        )
        return [
            {
                "jugador_id": f["jugador_id"],
                "fuente": f["fuente"],
                "fecha": date.fromisoformat(f["fecha"]),
                "estado": f["estado"],
                "probabilidad": f["probabilidad"],
                "vuelta": f["vuelta"],
                "desde": f["desde"],
                "detalle": f["detalle"],
            }
            | (self._sancion_vista(f) if f["estado"] == "sancion" else {})
            for f in filas.fetchall()
        ]

    def _sancion_vista(self, f: sqlite3.Row) -> dict:
        """`visto_desde`: el primer día en que salió esa sanción; `sin_ella`: el último
        en que se leyó la fuente antes de eso. Dicen si es para la jornada que se está
        jugando o para la siguiente."""
        visto = self._con.execute(
            "SELECT MIN(fecha) FROM estado_jugador WHERE fuente = ? "
            "AND fecha BETWEEN date(?, '-15 day') AND ? AND id_externo = ? "
            "AND estado = 'sancion' AND detalle IS ?",
            (f["fuente"], f["fecha"], f["fecha"], f["id_externo"], f["detalle"]),
        ).fetchone()[0]
        antes = self._con.execute(
            "SELECT MAX(fecha) FROM estado_jugador WHERE fuente = ? AND fecha < ?",
            (f["fuente"], visto),
        ).fetchone()[0]
        return {
            "visto_desde": date.fromisoformat(visto),
            "sin_ella": date.fromisoformat(antes) if antes else None,
        }

    def alineaciones_externas_en(
        self, fecha_corte: datetime, jornada: int | None = None
    ) -> list[dict]:
        """Igual que `estados_externos_en`, para las alineaciones probables de la
        `jornada` (número): en cuanto empieza una, la fuente ya da las de la siguiente,
        y tras unos días apagado las últimas guardadas son de una anterior. Las que no
        tienen jornada averiguada cuentan como si fueran de la pedida, pero no deciden
        el día si hay alguna que sí lo es."""
        ts = _iso(fecha_corte)
        # El día se busca una vez por fuente: con una subconsulta por fila tardaba
        # segundos con dos meses de alineaciones.
        filas = self._con.execute(
            "WITH ultima AS (SELECT fuente, COALESCE("
            "MAX(CASE WHEN :jornada IS NULL OR jornada = :jornada THEN fecha END), "
            "MAX(CASE WHEN jornada IS NULL THEN fecha END)) AS fecha "
            "FROM alineaciones_probables WHERE leido_en <= :ts GROUP BY fuente) "
            "SELECT m.jugador_id, a.fuente, a.fecha, a.rol, a.probabilidad "
            "FROM ultima u JOIN alineaciones_probables a "
            "ON a.fuente = u.fuente AND a.fecha = u.fecha "
            "JOIN mapeo_jugadores m "
            "ON m.fuente = a.fuente AND m.id_externo = a.id_externo "
            "WHERE a.leido_en <= :ts "
            "AND (:jornada IS NULL OR a.jornada IS NULL OR a.jornada = :jornada) "
            "ORDER BY a.fuente, m.jugador_id",
            {"ts": ts, "jornada": jornada},
        )
        return [
            {
                "jugador_id": f["jugador_id"],
                "fuente": f["fuente"],
                "fecha": date.fromisoformat(f["fecha"]),
                "rol": f["rol"],
                "probabilidad": f["probabilidad"],
            }
            for f in filas
        ]

    def jornadas_todas(self) -> list[dict]:
        filas = self._con.execute(
            "SELECT jornada_id, numero, inicio, fin FROM jornadas ORDER BY jornada_id"
        )
        partidos: dict[int, list[datetime]] = {}
        for c in self._con.execute(
            "SELECT DISTINCT jornada_id, fecha_partido FROM calendario "
            "WHERE fecha_partido IS NOT NULL ORDER BY fecha_partido"
        ):
            fecha = datetime.fromisoformat(c["fecha_partido"])
            partidos.setdefault(c["jornada_id"], []).append(fecha)
        return [
            {
                "jornada_id": f["jornada_id"],
                "numero": f["numero"],
                "inicio": _fecha_o_none(f["inicio"]),
                "fin": _fecha_o_none(f["fin"]),
                "partidos": partidos.get(f["jornada_id"], []),
            }
            for f in filas
        ]

    def calendario_todo(self) -> list[dict]:
        filas = self._con.execute(
            "SELECT jornada_id, equipo_id, rival_id, inicio, local FROM calendario "
            "ORDER BY jornada_id, equipo_id"
        )
        return [
            {
                "jornada_id": f["jornada_id"],
                "equipo_id": f["equipo_id"],
                "rival_id": f["rival_id"],
                "inicio": _fecha_o_none(f["inicio"]),
                "local": None if f["local"] is None else bool(f["local"]),
            }
            for f in filas
        ]

    def jugadores_activos(self) -> list[dict]:
        filas = self._con.execute(
            "SELECT id, nombre, posicion, equipo_id FROM jugadores "
            "WHERE activo = 1 ORDER BY id"
        )
        return [
            {
                "jugador_id": f["id"],
                "nombre": f["nombre"],
                "posicion": f["posicion"],
                "equipo_id": f["equipo_id"],
            }
            for f in filas
        ]

    # --- Lecturas de mi situación (logic/features.py: cargar_situacion) -----------

    def mi_id(self) -> int | None:
        """ID del manager marcado como yo (`es_yo`; el último leído si hubiera más de
        uno); None si aún no se ha leído."""
        fila = self._con.execute(
            "SELECT id FROM managers WHERE es_yo = 1 "
            "ORDER BY actualizado_en DESC LIMIT 1"
        ).fetchone()
        return fila["id"] if fila else None

    def plantilla_hasta(self, manager_id: int, fecha_corte: datetime) -> dict | None:
        """Última plantilla leída del manager hasta el corte: `jugadores` (IDs),
        `detalle` (por jugador: valor, cláusula y sus datos, protegido_hasta) y
        `leido_en`. None si no hay ninguna."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            "SELECT jugador_id, valor, clausula, clausula_floor, "
            "clausula_multiplicador, clausula_paso, escudo, protegido_hasta, "
            "leido_en FROM plantillas_snapshot "
            "WHERE manager_id = ? AND leido_en <= ? AND fecha = (SELECT MAX(fecha) "
            "FROM plantillas_snapshot WHERE manager_id = ? AND leido_en <= ?) "
            "ORDER BY jugador_id",
            (manager_id, ts, manager_id, ts),
        ).fetchall()
        if not filas:
            return None
        return {
            "jugadores": [f["jugador_id"] for f in filas],
            "detalle": [
                {"jugador_id": f["jugador_id"], **_clausula_de(f)} for f in filas
            ],
            "leido_en": datetime.fromisoformat(filas[0]["leido_en"]),
        }

    def saldo_hasta(self, manager_id: int, fecha_corte: datetime) -> dict | None:
        """Último saldo leído del manager hasta el corte: `saldo` y `saldo_futuro`
        (este puede ser None)."""
        ts = _iso(fecha_corte)
        fila = self._con.execute(
            "SELECT saldo, saldo_futuro FROM saldo_snapshot "
            "WHERE manager_id = ? AND leido_en <= ? ORDER BY fecha DESC LIMIT 1",
            (manager_id, ts),
        ).fetchone()
        return None if fila is None else dict(fila)

    def mercado_hasta(self, fecha_corte: datetime) -> list[dict]:
        """Ofertas de la última lectura del mercado hasta el corte que siguen
        abiertas (`fecha_cierre` > corte). Incluye `leido_en`."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            "SELECT jugador_id, precio_salida, valor, vendedor_id, fecha_cierre, "
            "leido_en FROM mercado_snapshot WHERE fecha_cierre > ? AND leido_en = "
            "(SELECT MAX(leido_en) FROM mercado_snapshot WHERE leido_en <= ?) "
            "ORDER BY fecha_cierre, jugador_id",
            (ts, ts),
        )
        return [
            {
                "jugador_id": f["jugador_id"],
                "precio_salida": f["precio_salida"],
                "valor": f["valor"],
                "vendedor_id": f["vendedor_id"],
                "fecha_cierre": datetime.fromisoformat(f["fecha_cierre"]),
                "leido_en": datetime.fromisoformat(f["leido_en"]),
            }
            for f in filas
        ]

    def ofertas_pendientes_hasta(self, fecha_corte: datetime) -> list[dict]:
        """Ofertas recibidas que estaban pendientes en la última lectura hasta el
        corte: vistas por primera vez hasta el corte y que seguían pendientes (o
        desaparecieron en una lectura posterior). Solo se guarda el último estado, así
        que una oferta que cambió a otro estado distinto de "desaparecida" no se
        reconstruye para cortes anteriores."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            "SELECT * FROM ofertas_recibidas WHERE vista_en <= ? AND (estado = "
            "'pending' OR (estado = 'desaparecida' AND actualizada_en > ?)) "
            "ORDER BY oferta_id",
            (ts, ts),
        )
        return [
            {
                "oferta_id": f["oferta_id"],
                "jugador_id": f["jugador_id"],
                "ofertante_id": f["ofertante_id"],
                "importe": f["importe"],
                "tipo": f["tipo"],
                "dias_cesion": f["dias_cesion"],
                "trueque": tuple(json.loads(f["trueque"])),
                "publica": bool(f["publica"]),
                "caduca": _fecha_o_none(f["caduca"]),
                "vista_en": datetime.fromisoformat(f["vista_en"]),
            }
            for f in filas
        ]

    def clasificacion_hasta(self, fecha_corte: datetime) -> list[dict]:
        """Última clasificación leída hasta el corte: manager_id, puntos_totales,
        es_yo y activo."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            "SELECT c.manager_id, c.puntos_totales, m.es_yo, m.activo "
            "FROM clasificacion_snapshot c JOIN managers m ON m.id = c.manager_id "
            "WHERE c.leido_en <= ? AND c.fecha = (SELECT MAX(fecha) "
            "FROM clasificacion_snapshot WHERE leido_en <= ?) ORDER BY c.manager_id",
            (ts, ts),
        )
        return [
            {
                "manager_id": f["manager_id"],
                "puntos_totales": f["puntos_totales"],
                "es_yo": bool(f["es_yo"]),
                "activo": bool(f["activo"]),
            }
            for f in filas
        ]

    def foto_liga(self, momento: datetime) -> dict | None:
        """Cómo iba yo en la última lectura hasta `momento` (informe semanal):
        posición, puntos, puntos del líder, valor del equipo y saldo. None sin
        clasificación leída."""
        # Por día (Madrid): `leido_en` se sobrescribe con cada lectura del día.
        dia = dia_madrid(momento).isoformat()
        fecha = self._con.execute(
            "SELECT MAX(fecha) AS f FROM clasificacion_snapshot WHERE fecha <= ?",
            (dia,),
        ).fetchone()["f"]
        if fecha is None:
            return None
        filas = self._con.execute(
            "SELECT c.posicion, c.puntos_totales, c.valor_equipo, m.es_yo "
            "FROM clasificacion_snapshot c JOIN managers m ON m.id = c.manager_id "
            "WHERE c.fecha = ? AND m.activo = 1",
            (fecha,),
        ).fetchall()
        yo = next((f for f in filas if f["es_yo"]), None)
        if yo is None:
            return None
        saldo = self._con.execute(
            "SELECT s.saldo FROM saldo_snapshot s "
            "JOIN managers m ON m.id = s.manager_id "
            "WHERE m.es_yo = 1 AND s.fecha <= ? "
            "ORDER BY s.fecha DESC LIMIT 1",
            (dia,),
        ).fetchone()
        return {
            "fecha": date.fromisoformat(fecha),
            "posicion": yo["posicion"],
            "puntos": yo["puntos_totales"],
            "lider": max(f["puntos_totales"] for f in filas),
            "valor_equipo": yo["valor_equipo"],
            "saldo": saldo["saldo"] if saldo else None,
        }

    # --- Lecturas de la liga y los rivales (M5, logic/rivals.py) ------------------

    def managers_activos(self) -> list[dict]:
        """Managers que siguen en la liga (yo incluido): id, nombre y es_yo."""
        filas = self._con.execute(
            "SELECT id, nombre, es_yo FROM managers WHERE activo = 1 ORDER BY id"
        )
        return [
            {"id": f["id"], "nombre": f["nombre"], "es_yo": bool(f["es_yo"])}
            for f in filas
        ]

    def eventos_hasta(self, fecha_corte: datetime) -> list[dict]:
        """Traspasos del feed resueltos hasta el corte (`fecha` <= corte), de más
        antiguo a más reciente."""
        filas = self._con.execute(
            "SELECT evento_id, jugador_id, fecha, tipo, comprador_id, vendedor_id, "
            "precio FROM eventos_liga WHERE fecha <= ? "
            "ORDER BY fecha, evento_id, jugador_id",
            (_iso(fecha_corte),),
        )
        salidas: dict[int, list[tuple[datetime, int]]] = {}
        for m in self._con.execute(
            "SELECT DISTINCT jugador_id, fecha_cierre, precio_salida "
            "FROM mercado_snapshot"
        ):
            salidas.setdefault(m["jugador_id"], []).append(
                (datetime.fromisoformat(m["fecha_cierre"]), m["precio_salida"])
            )
        eventos = []
        for f in filas:
            fecha = datetime.fromisoformat(f["fecha"])
            eventos.append(
                {
                    "evento_id": f["evento_id"],
                    "jugador_id": f["jugador_id"],
                    "fecha": fecha,
                    "tipo": f["tipo"],
                    "comprador_id": f["comprador_id"],
                    "vendedor_id": f["vendedor_id"],
                    "precio": f["precio"],
                    "precio_salida": _salida_de(
                        salidas.get(f["jugador_id"], ()), fecha
                    ),
                }
            )
        return eventos

    def ultima_recogida_buena(
        self, tipos: tuple[str, ...] | None = None
    ) -> datetime | None:
        """Cuándo acabó la última recogida que fue bien (leyó el feed entero), de uno de
        esos `tipos` si se dicen. El `backfill` no cuenta: solo baja jugadores."""
        if tipos:
            de_tipo = f"AND tipo IN ({', '.join('?' * len(tipos))})"
        else:
            de_tipo = "AND tipo <> 'backfill'"
        f = self._con.execute(
            "SELECT MAX(fin) AS fin FROM ejecuciones "
            f"WHERE estado IN ('ok', 'incompleta') {de_tipo}",
            tipos or (),
        ).fetchone()
        return datetime.fromisoformat(f["fin"]) if f["fin"] else None

    def resultados_jornada_hasta(self, fecha_corte: datetime) -> list[dict]:
        """Resultado de cada manager en las jornadas terminadas (`fin` <= corte):
        `cobro` es el dinero que recibió al acabar la jornada. Una jornada con un
        partido suelto se paga cuando se juega su primera parte, no semanas después:
        cuenta desde unos días tras su inicio (los cobros de la 23, jugada
        a medias en diciembre, no existían hasta febrero)."""
        fin = (
            "CASE WHEN julianday(j.fin) - julianday(j.inicio) > 6 "
            "THEN strftime('%Y-%m-%dT%H:%M:%S+00:00', j.inicio, '+4 days') "
            "ELSE j.fin END"
        )
        filas = self._con.execute(
            f"SELECT r.jornada_id, r.manager_id, r.puntos, r.cobro, {fin} AS fin "
            "FROM resultados_jornada r "
            "JOIN jornadas j ON j.jornada_id = r.jornada_id "
            f"WHERE j.fin IS NOT NULL AND {fin} <= ? "
            "ORDER BY r.jornada_id, r.manager_id",
            (_iso(fecha_corte),),
        )
        return [
            {
                "jornada_id": f["jornada_id"],
                "manager_id": f["manager_id"],
                "puntos": f["puntos"],
                "cobro": f["cobro"],
                "fin": datetime.fromisoformat(f["fin"]),
            }
            for f in filas
        ]

    def plantillas_rivales_hasta(self, fecha_corte: datetime) -> dict[int, list[dict]]:
        """Última plantilla leída hasta el corte de cada manager activo que no soy yo:
        `manager_id` → [{jugador_id, posicion, protegido_hasta, valor, clausula,
        clausula_floor, clausula_multiplicador, clausula_paso, escudo}] (los datos
        de cláusula son None en lecturas anteriores a la migración 6). Sin plantilla
        leída, no hay clave."""
        ts = _iso(fecha_corte)
        filas = self._con.execute(
            "SELECT p.manager_id, p.jugador_id, j.posicion, p.protegido_hasta, "
            "p.valor, p.clausula, p.clausula_floor, p.clausula_multiplicador, "
            "p.clausula_paso, p.escudo "
            "FROM (SELECT x.manager_id AS mid, MAX(x.fecha) AS fecha "
            "FROM plantillas_snapshot x JOIN managers m "
            "ON m.id = x.manager_id AND m.activo = 1 AND m.es_yo = 0 "
            "WHERE x.leido_en <= ? GROUP BY x.manager_id) u "
            "CROSS JOIN plantillas_snapshot p "
            "ON p.fecha = u.fecha AND p.manager_id = u.mid "
            "LEFT JOIN jugadores j ON j.id = p.jugador_id "
            "WHERE p.leido_en <= ? ORDER BY p.manager_id, p.jugador_id",
            (ts, ts),
        )
        plantillas: dict[int, list[dict]] = {}
        for f in filas:
            plantillas.setdefault(f["manager_id"], []).append(
                {
                    "jugador_id": f["jugador_id"],
                    "posicion": f["posicion"],
                    **_clausula_de(f),
                }
            )
        return plantillas

    # --- Avisos de Telegram -----------------------------------------------------

    def firma_aviso(self, clave: str) -> str | None:
        fila = self._con.execute(
            "SELECT firma FROM avisos_enviados WHERE clave = ?", (clave,)
        ).fetchone()
        return fila["firma"] if fila else None

    def aviso_desde(self, clave: str) -> datetime | None:
        """Cuándo se anotó el aviso de esa clave."""
        fila = self._con.execute(
            "SELECT enviado_en FROM avisos_enviados WHERE clave = ?", (clave,)
        ).fetchone()
        return datetime.fromisoformat(fila["enviado_en"]) if fila else None

    def guardar_aviso(self, clave: str, firma: str, enviado_en: datetime) -> None:
        with self._con:
            self._con.execute(
                "INSERT INTO avisos_enviados (clave, firma, enviado_en) "
                "VALUES (?, ?, ?) ON CONFLICT (clave) DO UPDATE SET "
                "firma = excluded.firma, enviado_en = excluded.enviado_en",
                (clave, firma, _iso(enviado_en)),
            )

    def borrar_aviso(self, clave: str) -> None:
        """Ya no se da lo que motivó el aviso: si vuelve, se avisa otra vez."""
        with self._con:
            self._con.execute("DELETE FROM avisos_enviados WHERE clave = ?", (clave,))

    # --- Liga (protección de liga, core/liga.py) ---------------------------------

    def liga(self) -> dict | None:
        """La liga de la que son los datos (`id_community`, `manager_id`, `desde`), o
        None si aún no se ha fijado."""
        f = self._con.execute(
            "SELECT id_community, manager_id, desde FROM liga WHERE id = 1"
        ).fetchone()
        if f is None:
            return None
        return {
            "id_community": f["id_community"],
            "manager_id": f["manager_id"],
            "desde": datetime.fromisoformat(f["desde"]),
        }

    def fijar_liga(self, id_community: int, manager_id: int, desde: datetime) -> None:
        with self._con:
            self._con.execute(
                """
                INSERT INTO liga (id, id_community, manager_id, desde)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    id_community = excluded.id_community,
                    manager_id = excluded.manager_id, desde = excluded.desde
                """,
                (id_community, manager_id, _iso(desde)),
            )
            # Los managers de otra liga dejan de ser "yo" (si no, `mi_id` podría
            # dar el de la liga anterior).
            self._con.execute(
                "UPDATE managers SET es_yo = 0 WHERE es_yo = 1 AND id != ?",
                (manager_id,),
            )

    # --- Épocas (core/epocas.py) ---------------------------------------------------

    def puntos_clasificacion(self) -> dict[int, int]:
        """Puntos totales de cada manager activo en la última clasificación leída."""
        filas = self._con.execute(
            "SELECT c.manager_id, c.puntos_totales FROM clasificacion_snapshot c "
            "JOIN managers m ON m.id = c.manager_id "
            "WHERE m.activo = 1 AND c.fecha = "
            "(SELECT MAX(fecha) FROM clasificacion_snapshot)"
        ).fetchall()
        return {f["manager_id"]: f["puntos_totales"] for f in filas}

    def anotar_epoca(self, inicio: datetime, origen: str, anotada_en: datetime) -> None:
        with self._con:
            self._con.execute(
                "INSERT OR IGNORE INTO epocas (inicio, origen, anotada_en) "
                "VALUES (?, ?, ?)",
                (_iso(inicio), origen, _iso(anotada_en)),
            )

    def borrar_ultima_epoca(self) -> datetime | None:
        """Quita la última época anotada (un reinicio que no lo era); la devuelve."""
        ultima = self.inicio_epoca()
        if ultima is not None:
            with self._con:
                self._con.execute(
                    "DELETE FROM epocas WHERE inicio = ?", (_iso(ultima),)
                )
        return ultima

    def ultima_epoca(self) -> dict | None:
        """La última época (`inicio`, `origen`, `anotada_en`); None si no hay."""
        f = self._con.execute(
            "SELECT inicio, origen, anotada_en FROM epocas ORDER BY inicio DESC LIMIT 1"
        ).fetchone()
        if f is None:
            return None
        return {
            "inicio": datetime.fromisoformat(f["inicio"]),
            "origen": f["origen"],
            "anotada_en": datetime.fromisoformat(f["anotada_en"]),
        }

    def inicio_epoca(self, hasta: datetime | None = None) -> datetime | None:
        """Inicio de la época en curso en `hasta` (la última si es None); None si no
        se ha anotado ninguna (todo es de la misma época)."""
        consulta = "SELECT MAX(inicio) AS i FROM epocas"
        params: tuple = ()
        if hasta is not None:
            consulta += " WHERE inicio <= ?"
            params = (_iso(hasta),)
        inicio = self._con.execute(consulta, params).fetchone()["i"]
        return None if inicio is None else datetime.fromisoformat(inicio)

    # --- Menú de Telegram (core/menu.py) ------------------------------------------

    def ventas_repetidas(self, ahora: datetime, dias: int) -> set[tuple[int, str]]:
        """(jugador, acción) de las ventas ya recomendadas en `dias` días distintos de
        la última semana (sin contar hoy): decirlas otra vez arriba no aporta."""
        hoy = dia_madrid(ahora)
        filas = self._con.execute(
            "SELECT jugador_id, accion FROM recomendaciones WHERE tipo = 'venta' "
            "AND fecha >= ? AND fecha < ? GROUP BY jugador_id, accion "
            "HAVING COUNT(DISTINCT fecha) >= ?",
            ((hoy - timedelta(days=7)).isoformat(), hoy.isoformat(), dias),
        )
        return {(f["jugador_id"], f["accion"]) for f in filas}

    def callar_venta(
        self, jugador_id: int, accion: str, hasta: datetime | None
    ) -> None:
        """No recomendar su venta en el informe hasta entonces (None: se quita)."""
        with self._con:
            if hasta is None:
                self._con.execute(
                    "DELETE FROM ventas_calladas WHERE jugador_id = ?", (jugador_id,)
                )
            else:
                self._con.execute(
                    "INSERT OR REPLACE INTO ventas_calladas VALUES (?, ?, ?)",
                    (jugador_id, accion, _iso(hasta)),
                )

    def ventas_calladas(self, ahora: datetime) -> set[tuple[int, str]]:
        filas = self._con.execute(
            "SELECT jugador_id, accion FROM ventas_calladas WHERE hasta > ?",
            (_iso(ahora),),
        )
        return {(f["jugador_id"], f["accion"]) for f in filas}

    def buscar_jugadores(self, texto: str, limite: int = 8) -> list[dict]:
        """Jugadores activos cuyo nombre contiene `texto` (sin tildes ni mayúsculas),
        primero los que empiezan por él; `id`, `nombre`, `posicion`, `equipo`."""
        buscado = _normalizar(texto)
        if not buscado:
            return []
        filas = self._con.execute(
            "SELECT j.id, j.nombre, j.posicion, e.nombre AS equipo FROM jugadores j "
            "LEFT JOIN equipos_laliga e ON e.id = j.equipo_id WHERE j.activo = 1"
        ).fetchall()
        encontrados = []
        for f in filas:
            nombre = _normalizar(f["nombre"])
            if buscado in nombre:
                palabras = nombre.split()
                orden = 0 if any(p.startswith(buscado) for p in palabras) else 1
                encontrados.append((orden, f["nombre"], dict(f)))
        encontrados.sort(key=lambda x: (x[0], x[1]))
        return [d for _, _, d in encontrados[:limite]]

    def ficha_jugador(self, jugador_id: int, ahora: datetime) -> dict | None:
        """Lo que se sabe de un jugador para enseñarlo: datos, valores de las dos
        últimas semanas, puntos de las últimas jornadas, de quién es (y su cláusula) y
        si está en el mercado."""
        f = self._con.execute(
            "SELECT j.id, j.nombre, j.posicion, e.nombre AS equipo FROM jugadores j "
            "LEFT JOIN equipos_laliga e ON e.id = j.equipo_id WHERE j.id = ?",
            (jugador_id,),
        ).fetchone()
        if f is None:
            return None
        # La última plantilla leída de cada manager (una recogida a medias deja hoy
        # solo las de algunos): el jugador es de quien lo tenía en la suya.
        d = self._con.execute(
            "SELECT m.nombre, m.es_yo, p.clausula, p.protegido_hasta "
            "FROM plantillas_snapshot p JOIN managers m ON m.id = p.manager_id "
            "WHERE p.jugador_id = ? AND m.activo = 1 AND p.fecha = "
            "(SELECT MAX(fecha) FROM plantillas_snapshot q "
            "WHERE q.manager_id = p.manager_id) "
            "ORDER BY p.fecha DESC LIMIT 1",
            (jugador_id,),
        ).fetchone()
        dueno = None
        if d is not None:
            dueno = {
                "nombre": d["nombre"],
                "es_yo": bool(d["es_yo"]),
                "clausula": d["clausula"],
                "protegido_hasta": datetime.fromisoformat(d["protegido_hasta"]),
            }
        mercado = next(
            (o for o in self.mercado_hasta(ahora) if o["jugador_id"] == jugador_id),
            None,
        )
        return {
            "id": f["id"],
            "nombre": f["nombre"],
            "posicion": f["posicion"],
            "equipo": f["equipo"],
            "valores": self.historico_valor(jugador_id, 15, dia_madrid(ahora)),
            "puntos": self.puntos_ultimas(jugador_id, 5, ahora),
            "dueno": dueno,
            "mercado": mercado,
        }

    def ultima_ejecucion(self) -> dict | None:
        """La última ejecución terminada (`tipo`, `fin`, `estado`, `error`)."""
        f = self._con.execute(
            "SELECT tipo, fin, estado, error FROM ejecuciones WHERE fin IS NOT NULL "
            "ORDER BY fin DESC LIMIT 1"
        ).fetchone()
        if f is None:
            return None
        return {
            "tipo": f["tipo"],
            "fin": datetime.fromisoformat(f["fin"]),
            "estado": f["estado"],
            "error": f["error"],
        }

    def liga_bien_segun_recogidas(self) -> bool | None:
        """Si la última recogida que llegó a mirar la liga la encontró bien: True si
        hay una buena después del último `LigaDistinta`, False si no, None si no hay
        ninguna de las dos (un error antes de mirar la liga no dice nada)."""
        f = self._con.execute(
            "SELECT "
            "(SELECT MAX(fin) FROM ejecuciones WHERE estado IN ('ok', 'incompleta')) "
            "AS buena, "
            "(SELECT MAX(fin) FROM ejecuciones WHERE error LIKE 'LigaDistinta%') "
            "AS otra"
        ).fetchone()
        if f["buena"] is None and f["otra"] is None:
            return None
        if f["otra"] is None:
            return True
        return f["buena"] is not None and f["buena"] > f["otra"]

    # --- Tareas programadas -----------------------------------------------------

    def tareas_hechas(self, desde: datetime) -> set[str]:
        """Claves de las tareas programadas para `desde` o después ya hechas."""
        filas = self._con.execute(
            "SELECT clave FROM tareas_hechas WHERE momento >= ?", (_iso(desde),)
        )
        return {f["clave"] for f in filas}

    def marcar_tarea(
        self,
        clave: str,
        tipo: str,
        momento: datetime,
        hecha_en: datetime,
        estado: str,
    ) -> None:
        with self._con:
            self._con.execute(
                "INSERT INTO tareas_hechas (clave, tipo, momento, hecha_en, estado) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (clave) DO UPDATE SET "
                "hecha_en = excluded.hecha_en, estado = excluded.estado",
                (clave, tipo, _iso(momento), _iso(hecha_en), estado),
            )

    def valores_cambiados(self, dia: date) -> int:
        """Jugadores cuyo valor de `dia` difiere del de la última lectura del catálogo
        anterior (normalmente ayer; si el equipo estuvo apagado, la de antes): 0 si
        Mister aún no ha hecho la actualización diaria o no hay con qué comparar."""
        fila = self._con.execute(
            "SELECT COUNT(*) AS n FROM valores_historicos hoy "
            "JOIN valores_historicos antes ON antes.jugador_id = hoy.jugador_id "
            "AND antes.fuente = 'catalogo' "
            "AND antes.fecha = (SELECT MAX(fecha) FROM valores_historicos "
            "WHERE fuente = 'catalogo' AND fecha < ?) "
            "WHERE hoy.fuente = 'catalogo' AND hoy.fecha = ? "
            "AND hoy.valor != antes.valor",
            (dia.isoformat(), dia.isoformat()),
        ).fetchone()
        return fila["n"]

    # --- Evaluación de las recomendaciones (Fase 7) -----------------------------

    def ofertas_cerradas(self, hasta: datetime) -> list[dict]:
        """Las ofertas del mercado vistas que caducaban antes de `hasta`, con la
        posición del jugador y su cambio de valor en los 7 días anteriores a la
        víspera del cierre, `delta_pct_7d` (para calibrar M5)."""
        filas = self._con.execute(
            "SELECT m.jugador_id, m.fecha_cierre, m.precio_salida, m.valor, "
            "m.vendedor_id, j.posicion FROM mercado_snapshot m "
            "JOIN jugadores j ON j.id = m.jugador_id WHERE m.fecha_cierre < ? "
            "ORDER BY m.fecha_cierre",
            (_iso(hasta),),
        ).fetchall()
        valores: dict[int, dict[date, int]] = {}
        for f in self._con.execute(
            "SELECT jugador_id, fecha, valor FROM valores_historicos WHERE "
            "jugador_id IN (SELECT jugador_id FROM mercado_snapshot)"
        ):
            serie = valores.setdefault(f["jugador_id"], {})
            serie[date.fromisoformat(f["fecha"])] = f["valor"]
        ofertas = []
        for f in filas:
            cierre = datetime.fromisoformat(f["fecha_cierre"])
            vispera = dia_madrid(cierre) - timedelta(days=1)
            serie = valores.get(f["jugador_id"], {})
            # La víspera o, si falta ese día (equipo apagado), hasta 3 días antes.
            delta = None
            for atras in range(4):
                dia = vispera - timedelta(days=atras)
                ahora, antes = serie.get(dia), serie.get(dia - timedelta(days=7))
                if ahora and antes:
                    delta = ahora / antes - 1
                    break
            ofertas.append({**dict(f), "fecha_cierre": cierre, "delta_pct_7d": delta})
        return ofertas

    def filas_por_jornada(self) -> dict[int, int]:
        """`jornada_id` → de cuántos jugadores se sabe qué hicieron."""
        filas = self._con.execute(
            "SELECT jornada_id, COUNT(*) AS n FROM puntos_jornada GROUP BY jornada_id"
        )
        return {f["jornada_id"]: f["n"] for f in filas}

    def lecturas_mercado(self, desde: datetime, hasta: datetime) -> list[datetime]:
        """Los momentos en que se leyó el mercado: con cada uno como corte se ve lo
        que había entonces (`core/simulacion.py`)."""
        filas = self._con.execute(
            "SELECT DISTINCT leido_en FROM mercado_snapshot "
            "WHERE leido_en BETWEEN ? AND ? ORDER BY leido_en",
            (_iso(desde), _iso(hasta)),
        )
        return [datetime.fromisoformat(f["leido_en"]) for f in filas]

    def valores_todos(self) -> list[tuple[int, date, int]]:
        """Todo el histórico de valores (jugador, día, valor), para calibrar M3."""
        filas = self._con.execute(
            "SELECT jugador_id, fecha, valor FROM valores_historicos"
        )
        return [
            (f["jugador_id"], date.fromisoformat(f["fecha"]), f["valor"]) for f in filas
        ]

    def recomendaciones_desde(self, desde: date) -> list[dict]:
        """Recomendaciones del día `desde` en adelante, con su `fecha_corte` (la
        guardan sus inputs)."""
        filas = self._con.execute(
            "SELECT id, fecha, tipo, accion, jugador_id, importe, "
            "json_extract(inputs_json, '$.fecha_corte') AS corte "
            "FROM recomendaciones WHERE fecha >= ? ORDER BY id",
            (desde.isoformat(),),
        )
        return [
            {
                "id": f["id"],
                "fecha": date.fromisoformat(f["fecha"]),
                "tipo": f["tipo"],
                "accion": f["accion"],
                "jugador_id": f["jugador_id"],
                "importe": f["importe"],
                "fecha_corte": _fecha_o_none(f["corte"]),
            }
            for f in filas
        ]

    def valores_entre(
        self, jugadores: Iterable[int], desde: date, hasta: date
    ) -> dict[tuple[int, date], int]:
        """Valor de cada jugador por día de Madrid entre `desde` y `hasta`."""
        ids = sorted(set(jugadores))
        if not ids:
            return {}
        marcas = ",".join("?" * len(ids))
        filas = self._con.execute(
            f"SELECT jugador_id, fecha, valor FROM valores_historicos "
            f"WHERE jugador_id IN ({marcas}) AND fecha BETWEEN ? AND ?",
            (*ids, desde.isoformat(), hasta.isoformat()),
        )
        return {
            (f["jugador_id"], date.fromisoformat(f["fecha"])): f["valor"] for f in filas
        }

    def puntos_en_jornadas(
        self, jugadores: Iterable[int]
    ) -> dict[tuple[int, int], float]:
        """Puntos de cada jugador por `jornada_id` (0 si su equipo jugó y él no)."""
        ids = sorted(set(jugadores))
        if not ids:
            return {}
        marcas = ",".join("?" * len(ids))
        filas = self._con.execute(
            f"SELECT jugador_id, jornada_id, puntos, jugo FROM puntos_jornada "
            f"WHERE jugador_id IN ({marcas})",
            ids,
        )
        return {
            (f["jugador_id"], f["jornada_id"]): (f["puntos"] or 0) if f["jugo"] else 0
            for f in filas
        }

    def mi_plantilla_por_dia(self, desde: date) -> dict[date, dict[int, dict]]:
        """Mi plantilla de cada día desde `desde`: jugador → cláusula, pasos subidos
        (`clausula_paso`, nulo en lecturas antiguas) y si estaba a la venta."""
        filas = self._con.execute(
            "SELECT p.fecha, p.jugador_id, p.clausula, p.clausula_paso, p.en_venta "
            "FROM plantillas_snapshot p JOIN managers m ON m.id = p.manager_id "
            "WHERE m.es_yo = 1 AND p.fecha >= ?",
            (desde.isoformat(),),
        )
        dias: dict[date, dict[int, dict]] = {}
        for f in filas:
            dias.setdefault(date.fromisoformat(f["fecha"]), {})[f["jugador_id"]] = {
                "clausula": f["clausula"],
                "paso": f["clausula_paso"],
                "en_venta": bool(f["en_venta"]),
            }
        return dias

    def alineaciones_recomendadas(self, desde: date) -> list[dict]:
        """Los onces recomendados desde `desde`, por orden: `fecha_corte`, `jornada`
        (el número para el que se recomendó), `capitan_id` y `detalle` (formación,
        titulares, multiplicador...; None si es de antes de la migración 12, que solo
        dejaba el capitán)."""
        filas = self._con.execute(
            "SELECT id, jugador_id, detalle_json, "
            "json_extract(inputs_json, '$.fecha_corte') AS corte, "
            "json_extract(inputs_json, '$.jornada') AS jornada "
            "FROM recomendaciones WHERE tipo = 'alineacion' AND fecha >= ? "
            "ORDER BY id",
            (desde.isoformat(),),
        )
        return [
            {
                "id": f["id"],
                "fecha_corte": _fecha_o_none(f["corte"]),
                "capitan_id": f["jugador_id"],
                "jornada": f["jornada"],
                "detalle": json.loads(f["detalle_json"]) if f["detalle_json"] else None,
            }
            for f in filas
        ]

    def posiciones(self, jugadores: Iterable[int]) -> dict[int, str]:
        ids = sorted(set(jugadores))
        if not ids:
            return {}
        marcas = ",".join("?" * len(ids))
        filas = self._con.execute(
            f"SELECT id, posicion FROM jugadores WHERE id IN ({marcas})", ids
        )
        return {f["id"]: f["posicion"] for f in filas}

    def mis_puntos_jornada(self) -> dict[int, int]:
        """Mis puntos de verdad en cada jornada (`jornada_id`), con capitán y todo."""
        filas = self._con.execute(
            "SELECT r.jornada_id, r.puntos FROM resultados_jornada r "
            "JOIN managers m ON m.id = r.manager_id WHERE m.es_yo = 1"
        )
        return {f["jornada_id"]: f["puntos"] for f in filas}

    def compras_desde(self, desde: datetime) -> list[dict]:
        """Compras del mercado del feed (con su precio ganador) desde `desde`."""
        filas = self._con.execute(
            "SELECT jugador_id, fecha, comprador_id, precio FROM eventos_liga "
            "WHERE tipo = 'compra' AND fecha >= ? ORDER BY fecha",
            (_iso(desde),),
        )
        return [
            {
                "jugador_id": f["jugador_id"],
                "fecha": datetime.fromisoformat(f["fecha"]),
                "comprador_id": f["comprador_id"],
                "precio": f["precio"],
            }
            for f in filas
        ]

    def guardar_resultados(
        self, resultados: Iterable[ResultadoRecomendacion], evaluado_en: datetime
    ) -> None:
        """Rehace el resultado de cada recomendación (se completa con los días)."""
        ts = _iso(evaluado_en)
        with self._con:
            self._con.executemany(
                """
                INSERT INTO resultado_recomendaciones
                    (recomendacion_id, seguida, delta_valor_1d, delta_valor_3d,
                     delta_valor_7d, puntos_obtenidos, ganaria, evaluado_en)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(recomendacion_id) DO UPDATE SET
                    seguida = excluded.seguida,
                    delta_valor_1d = excluded.delta_valor_1d,
                    delta_valor_3d = excluded.delta_valor_3d,
                    delta_valor_7d = excluded.delta_valor_7d,
                    puntos_obtenidos = excluded.puntos_obtenidos,
                    ganaria = excluded.ganaria,
                    evaluado_en = excluded.evaluado_en
                """,
                [
                    (
                        r.recomendacion_id,
                        None if r.seguida is None else int(r.seguida),
                        r.delta_valor_1d,
                        r.delta_valor_3d,
                        r.delta_valor_7d,
                        r.puntos,
                        None if r.ganaria is None else int(r.ganaria),
                        ts,
                    )
                    for r in resultados
                ],
            )

    def resultados_desde(self, desde: date) -> list[dict]:
        """Las recomendaciones desde `desde` con su resultado (nulos si aún no hay)."""
        filas = self._con.execute(
            "SELECT r.id, r.fecha, r.tipo, r.accion, r.jugador_id, r.importe, "
            "x.seguida, x.delta_valor_1d, x.delta_valor_3d, x.delta_valor_7d, "
            "x.puntos_obtenidos, x.ganaria "
            "FROM recomendaciones r "
            "LEFT JOIN resultado_recomendaciones x ON x.recomendacion_id = r.id "
            "WHERE r.fecha >= ? ORDER BY r.id",
            (desde.isoformat(),),
        )
        return [
            {
                **dict(f),
                "fecha": date.fromisoformat(f["fecha"]),
                "seguida": None if f["seguida"] is None else bool(f["seguida"]),
                "ganaria": None if f["ganaria"] is None else bool(f["ganaria"]),
            }
            for f in filas
        ]

    # --- Recomendaciones --------------------------------------------------------

    def guardar_recomendaciones(
        self,
        recomendaciones: Iterable[Recomendacion],
        fecha_corte: datetime,
        inputs: dict,
    ) -> None:
        """Guarda las recomendaciones del día (`fecha` = día de Madrid del corte).
        Idempotente: repetir el día rehace las de cada tipo que se guarda, salvo las
        que ya tienen resultado evaluado."""
        recomendaciones = list(recomendaciones)
        dia = dia_madrid(fecha_corte).isoformat()
        # Todo lo usado para decidir va una vez por tanda, en la primera; las demás,
        # solo lo que se consulta (repetirlo entero era la cuarta parte de la BD).
        completos = json.dumps(inputs, ensure_ascii=False)
        basicos = json.dumps(
            {k: inputs[k] for k in ("fecha_corte", "jornada", "estilo") if k in inputs}
        )
        with self._con:
            for tipo in {r.tipo for r in recomendaciones}:
                self._con.execute(
                    "DELETE FROM recomendaciones WHERE fecha = ? AND tipo = ? "
                    "AND id NOT IN (SELECT recomendacion_id "
                    "FROM resultado_recomendaciones)",
                    (dia, tipo),
                )
            self._con.executemany(
                "INSERT INTO recomendaciones (fecha, tipo, jugador_id, accion, "
                "importe, score, explicacion_json, inputs_json, detalle_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        dia,
                        r.tipo,
                        r.jugador_id,
                        r.accion,
                        r.importe,
                        r.score,
                        json.dumps(
                            [
                                {"descripcion": f.descripcion, "aporte": f.aporte}
                                for f in r.factores
                            ],
                            ensure_ascii=False,
                        ),
                        basicos if i else completos,
                        # Solo el once: es lo único que se evalúa con su detalle.
                        json.dumps(r.detalle, ensure_ascii=False)
                        if r.tipo == "alineacion" and r.detalle
                        else None,
                    )
                    for i, r in enumerate(recomendaciones)
                ],
            )
