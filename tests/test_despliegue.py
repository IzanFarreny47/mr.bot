"""Los archivos de `deploy/`: que se puedan leer en su sistema y que el arranque de
Android levante lo que se cae."""

import os
import plistlib
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from core.paths import RAIZ

DEPLOY = RAIZ / "deploy"
ANDROID = DEPLOY / "android-termux" / "boot" / "mister-bot.sh"


@pytest.mark.parametrize(
    ("nombre", "orden"), [("pendientes", "pendientes"), ("escucha", "escuchar")]
)
def test_los_plist_de_macos_lanzan_su_orden(nombre, orden):
    datos = plistlib.loads(
        (DEPLOY / "macos" / f"com.misterbot.{nombre}.plist").read_bytes()
    )
    assert datos["Label"] == f"com.misterbot.{nombre}"
    assert datos["ProgramArguments"][1:] == ["main.py", orden]


@pytest.mark.skipif(shutil.which("powershell") is None, reason="solo en Windows")
@pytest.mark.parametrize("nombre", ["instalar_tarea", "desinstalar_tarea"])
def test_los_scripts_de_windows_no_tienen_errores_de_sintaxis(nombre):
    ruta = DEPLOY / "windows" / f"{nombre}.ps1"
    orden = (
        "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
        f"'{ruta}', [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.Message }}; "
        "exit $e.Count"
    )
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command", orden], capture_output=True, text=True
    )
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(os.name == "nt", reason="scripts de sh")
def test_los_scripts_de_sh_no_tienen_errores_de_sintaxis():
    for ruta in DEPLOY.rglob("*.sh"):
        subprocess.run(["sh", "-n", str(ruta)], check=True)


def _esperar(condicion, segundos=10.0):
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="necesita /proc")
def test_android_levanta_lo_que_se_cae_y_no_arranca_dos_veces(tmp_path):
    # Un "python" que apunta cada arranque; `escuchar` se cae enseguida.
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(
        '#!/bin/sh\necho "$2 $$" >> arranques.txt\n'
        '[ "$2" = escuchar ] && exit 1\nexec sleep 60\n',
        encoding="utf-8",
    )
    python.chmod(0o755)
    entorno = {**os.environ, "PROYECTO": str(tmp_path), "PAUSA_S": "0.1"}

    def lanzar(*argumentos):
        subprocess.run(
            ["sh", str(ANDROID), *argumentos], env=entorno, check=True, timeout=20
        )

    def arranques(orden):
        registro = tmp_path / "arranques.txt"
        lineas = registro.read_text(encoding="utf-8") if registro.exists() else ""
        return [x.split()[1] for x in lineas.splitlines() if x.startswith(orden)]

    try:
        lanzar()
        assert _esperar(lambda: len(arranques("escuchar")) >= 3)
        lanzar()  # ya está en marcha: no hace nada
        assert _esperar(lambda: len(arranques("escuchar")) >= 6)
        assert len(arranques("servicio")) == 1
    finally:
        lanzar("parar")
    (servicio,) = arranques("servicio")
    assert not Path(f"/proc/{servicio}").exists()
    assert not (tmp_path / "data" / "arranque.pid").exists()
    parados = len(arranques("escuchar"))
    time.sleep(0.4)
    assert len(arranques("escuchar")) == parados
