#!/data/data/com.termux/files/usr/bin/sh
# Pone el bot al día en el móvil: espera a que acabe la tarea en marcha, lo para, baja la
# última versión y lo vuelve a arrancar. Si algo falla, vuelve a la que había.
#   sh deploy/android-termux/actualizar.sh
set -eu
cd "$(dirname "$0")/../.."
arranque=deploy/android-termux/boot/mister-bot.sh

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Hay archivos cambiados a mano: guárdalos antes de actualizar" >&2
    exit 1
fi
antes=$(git rev-parse HEAD)
instalar() { .venv/bin/python -m pip install --quiet -e .; }
cambian_dependencias() { ! git diff --quiet "$antes" HEAD -- pyproject.toml; }
al_salir() {
    estado=$?
    if [ "$estado" -ne 0 ] && [ "$(git rev-parse HEAD)" != "$antes" ]; then
        echo "Ha fallado: se vuelve a la versión anterior" >&2
        if cambian_dependencias; then reinstalar=si; else reinstalar=no; fi
        git reset --quiet --hard "$antes"
        if [ "$reinstalar" = si ]; then instalar || true; fi
    fi
    sh "$arranque"
}
# 75 = ocupado; cualquier otro fallo (un .venv roto) no se arregla esperando.
while :; do
    codigo=0
    .venv/bin/python -c 'import sys
from dotenv import load_dotenv; load_dotenv(".env")
from core.candado import candado
from core.paths import data_dir
with candado(data_dir() / "tareas.lock") as mio: sys.exit(0 if mio else 75)' || codigo=$?
    [ "$codigo" -eq 75 ] || break
    echo "Esperando a que acabe la tarea en marcha..."
    sleep 5
done
[ "$codigo" -eq 0 ] || { echo "No se puede mirar el candado: ¿está bien el .venv?" >&2; exit 1; }

trap al_salir EXIT
trap 'exit 1' INT TERM # si no, Ctrl+C lo dejaría parado
sh "$arranque" parar
git pull --quiet --ff-only
if cambian_dependencias; then instalar; fi
.venv/bin/python -c "import main" # que al menos cargue antes de arrancar
git --no-pager log --oneline --no-merges "$antes..HEAD"
echo "Bot en la versión $(git rev-parse --short HEAD)"
