from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import copias
from core.copias import SubidaFallida, nombre, subir

HOY = date(2026, 12, 24)
CONFIG = {"copias": {"remoto": "nube:mister", "diarias": 2, "semanales": 1}}


class RcloneFalso:
    def __init__(self, tipo="crypt", archivos=(), se_pierde=False):
        self.tipo, self.archivos = tipo, set(archivos)
        self.se_pierde = se_pierde
        self.ordenes = []

    def __call__(self, orden, *resto):
        self.ordenes.append((orden, *resto))
        if orden == "listremotes":
            return f"otro: drive\nnube:   {self.tipo}\n"
        if orden == "copyto" and not self.se_pierde:
            self.archivos.add(resto[1].rsplit("/", 1)[-1])
        if orden == "lsf":
            return "\n".join(sorted(self.archivos))
        if orden == "deletefile":
            self.archivos.discard(resto[0].rsplit("/", 1)[-1])
        return ""


def test_sin_remoto_no_hace_nada():
    falso = RcloneFalso()
    config = {"copias": {**CONFIG["copias"], "remoto": None}}
    assert subir(Path(nombre(HOY)), config, falso) is None and falso.ordenes == []


def test_sube_y_rota_sin_tocar_lo_que_no_es_una_copia():
    viejas = [nombre(HOY - timedelta(days=d)) for d in (1, 2, 40)]
    falso = RcloneFalso(archivos=[*viejas, "mis-fotos.zip"])
    destino = subir(Path("/x") / nombre(HOY), CONFIG, falso)
    assert destino == f"nube:mister/{nombre(HOY)}"
    assert nombre(HOY) in falso.archivos and "mis-fotos.zip" in falso.archivos
    assert len(falso.archivos) == 4  # dos diarias, una semanal y lo que no es suyo
    assert not any(o[0] in ("sync", "purge", "delete") for o in falso.ordenes)


@pytest.mark.parametrize("falso", [RcloneFalso("drive"), RcloneFalso(se_pierde=True)])
def test_sin_cifrar_o_si_no_llega_es_un_fallo_y_no_borra(falso):
    falso.archivos = {nombre(HOY - timedelta(days=d)) for d in range(20, 30)}
    with pytest.raises(SubidaFallida):
        subir(Path(nombre(HOY)), CONFIG, falso)
    assert len(falso.archivos) == 10
    if falso.tipo != "crypt":
        assert [o[0] for o in falso.ordenes] == ["listremotes"]  # ni la sube


def test_sin_dos_puntos_es_una_carpeta_de_aqui_y_no_se_sube():
    config = {"copias": {**CONFIG["copias"], "remoto": "nube"}}
    falso = RcloneFalso()
    with pytest.raises(SubidaFallida, match="nube:"):
        subir(Path(nombre(HOY)), config, falso)
    assert falso.ordenes == []


def test_rclone_de_verdad_limite_y_clase_estable(monkeypatch):
    esperas = []

    def run(orden, *, timeout, **_):
        esperas.append(timeout)
        error = f"2026/12/25 03:00:0{len(esperas)} Failed: sin permiso\n"
        return SimpleNamespace(returncode=1, stdout="", stderr=error)

    monkeypatch.setattr(copias.subprocess, "run", run)
    fallos = []
    for _ in range(2):
        with pytest.raises(SubidaFallida) as e:
            subir(Path(nombre(HOY)), CONFIG)
        fallos.append(e.value)
    assert str(fallos[0]) != str(fallos[1]) and fallos[0].clase == fallos[1].clase
    assert all(0 < s <= copias._LIMITE_SUBIDA_S for s in esperas)
    with pytest.raises(SubidaFallida, match="demasiado"):
        copias._rclone("lsf", espera_s=0)  # ya no queda tiempo: ni se lanza
    assert len(esperas) == 2


def test_un_remoto_que_no_existe():
    config = {"copias": {**CONFIG["copias"], "remoto": "nada:"}}
    with pytest.raises(SubidaFallida, match="nada:"):
        subir(Path(nombre(HOY)), config, RcloneFalso())
