import gzip
import sqlite3
from datetime import date, timedelta

import pytest

from core import copias
from core.database import BaseDatos

HOY = date(2026, 11, 6)  # viernes
CONFIG = {"copias": {"carpeta": "copias", "diarias": 7, "semanales": 4}}


def _descomprimir(ruta, destino):
    with gzip.open(ruta, "rb") as g:
        destino.write_bytes(g.read())
    return destino


def test_la_copia_es_una_bd_completa_sana_y_comprimida(tmp_path):
    with BaseDatos(tmp_path / "mister.db") as bd:
        bd._con.execute("INSERT INTO managers VALUES (1, 'Yo', 1, 1, '2026-11-06')")
        bd._con.commit()
        ruta = copias.hacer_copia(bd, tmp_path / "copias", HOY)
    assert ruta.name == "mister-2026-11-06.db.gz"
    assert ruta.stat().st_size < (tmp_path / "mister.db").stat().st_size
    con = sqlite3.connect(_descomprimir(ruta, tmp_path / "recuperada.db"))
    assert con.execute("SELECT nombre FROM managers").fetchone() == ("Yo",)
    assert con.execute("PRAGMA quick_check").fetchone() == ("ok",)
    con.close()


def test_las_copias_sin_comprimir_de_antes_se_reconocen_y_se_sustituyen(tmp_path):
    carpeta = tmp_path / "copias"
    carpeta.mkdir()
    (carpeta / "mister-2026-11-01.db").write_bytes(b"x")  # de otro día: la rotará
    (carpeta / "mister-2026-11-06.db").write_bytes(b"x")  # de hoy: la sustituye
    with BaseDatos(tmp_path / "mister.db") as bd:
        copias.hacer_copia(bd, carpeta, HOY)
    assert {r.name for r in copias.copias(carpeta).values()} == {
        "mister-2026-11-01.db",
        "mister-2026-11-06.db.gz",
    }
    assert not (carpeta / "mister-2026-11-06.db").exists()


def test_una_copia_defectuosa_no_sustituye_a_la_buena(tmp_path, monkeypatch):
    carpeta = tmp_path / "copias"
    with BaseDatos(tmp_path / "mister.db") as bd:
        buena = copias.hacer_copia(bd, carpeta, HOY)
        contenido = buena.read_bytes()

        def rota(destino):
            destino.write_bytes(b"esto no es una base de datos")

        monkeypatch.setattr(bd, "copiar_a", rota)
        with pytest.raises(copias.CopiaDefectuosa):
            copias.hacer_copia(bd, carpeta, HOY)
    assert buena.read_bytes() == contenido
    assert [p.name for p in carpeta.iterdir()] == [buena.name]  # sin temporales


def test_se_guardan_7_diarias_y_la_ultima_de_4_semanas_anteriores():
    dias = [HOY - timedelta(days=k) for k in range(60)]
    conservar = copias.a_conservar(dias, 7, 4)
    recientes = {HOY - timedelta(days=k) for k in range(7)}
    assert recientes <= conservar
    semanales = sorted(conservar - recientes, reverse=True)
    assert len(semanales) == 4
    # Una por semana, la más reciente de cada una (domingos: la semana ISO acaba en
    # domingo), y de semanas distintas a las de las diarias.
    semanas = {d.isocalendar()[:2] for d in semanales}
    assert len(semanas) == 4
    assert not semanas & {d.isocalendar()[:2] for d in recientes}
    assert all(d.weekday() == 6 for d in semanales)


def test_rotar_borra_solo_las_copias_que_sobran(tmp_path):
    carpeta = tmp_path / "copias"
    carpeta.mkdir()
    for k in range(20):
        (carpeta / copias.nombre(HOY - timedelta(days=k))).write_bytes(b"x")
    otro = carpeta / "notas.txt"  # lo que no es una copia no se toca
    otro.write_text("hola", encoding="utf-8")
    borradas = copias.rotar(carpeta, 7, 4)
    quedan = copias.copias(carpeta)
    assert len(quedan) + len(borradas) == 20
    assert set(quedan) == copias.a_conservar(
        [HOY - timedelta(days=k) for k in range(20)], 7, 4
    )
    assert otro.exists()


def test_copia_del_dia_hace_y_rota(tmp_path):
    carpeta = tmp_path / "copias"
    with BaseDatos(tmp_path / "mister.db") as bd:
        for k in range(10, 0, -1):
            copias.copia_del_dia(bd, carpeta, HOY - timedelta(days=k), CONFIG)
        copias.copia_del_dia(bd, carpeta, HOY, CONFIG)
    dias = set(copias.copias(carpeta))
    assert HOY in dias
    assert len(dias) <= 7 + 4


def test_una_copia_mucho_mas_pequena_no_sustituye_ni_borra(tmp_path):
    carpeta = tmp_path / "copias"
    carpeta.mkdir()
    grande = carpeta / copias.nombre(date(2026, 11, 1))
    grande.write_bytes(b"x" * 1_000_000)
    with BaseDatos(":memory:") as bd, pytest.raises(copias.CopiaDefectuosa):
        copias.hacer_copia(bd, carpeta, date(2026, 11, 2))
    assert [r.name for r in carpeta.iterdir()] == [grande.name]
