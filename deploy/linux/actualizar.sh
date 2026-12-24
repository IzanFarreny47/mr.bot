#!/bin/sh
# Pone la copia de producción al día con `main` (ver deploy/README.md).
#   sh deploy/linux/actualizar.sh
# Lánzalo dentro de la copia de producción. Espera a que acabe la tarea en marcha, para
# el bot, baja `main`, reinstala las dependencias si han cambiado y lo vuelve a arrancar.
# Si algo falla, vuelve a la versión que había y la arranca.
set -eu
cd "$(dirname "$0")/../.."
python=.venv/bin/python

if [ "$(git branch --show-current)" != "main" ]; then
    echo "Esto no es una copia de producción: la rama abierta no es main" >&2
    exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Hay cambios sin guardar en la copia de producción: no se toca" >&2
    exit 1
fi

antes=$(git rev-parse HEAD)
activos=""
for unidad in mister-bot.timer mister-bot-escucha.service mister-bot-servicio.service; do
    if systemctl --user is-active --quiet "$unidad"; then activos="$activos $unidad"; fi
done

instalar() { $python -m pip install --quiet -e .; }
cambian_dependencias() { ! git diff --quiet "$antes" HEAD -- pyproject.toml; }
al_salir() {
    estado=$?
    if [ "$estado" -ne 0 ] && [ "$(git rev-parse HEAD)" != "$antes" ]; then
        echo "Ha fallado: se vuelve a la versión anterior" >&2
        if cambian_dependencias; then reinstalar=si; else reinstalar=no; fi
        git reset --quiet --hard "$antes"
        if [ "$reinstalar" = si ]; then instalar || true; fi
    fi
    if [ -n "$activos" ]; then systemctl --user start $activos; fi
}
trap al_salir EXIT
trap 'exit 1' INT TERM

# Primero el timer, para que no empiece otra tarea. El candado lo tiene quien esté
# haciendo una (el timer, el servicio o el menú): cortarla repetiría un informe.
case "$activos" in *mister-bot.timer*) systemctl --user stop mister-bot.timer ;; esac
libre() {
    $python -c 'import sys
from dotenv import load_dotenv; load_dotenv(".env")
from core.candado import candado
from core.paths import data_dir
with candado(data_dir() / "tareas.lock") as mio: sys.exit(0 if mio else 75)'
}
# 75 = ocupado; cualquier otro fallo (un .venv roto) no se arregla esperando.
ocupado() {
    codigo=0
    libre || codigo=$?
    case "$codigo" in
        0) return 1 ;;
        75) return 0 ;;
        *) echo "No se puede mirar el candado: ¿está bien el .venv?" >&2; exit 1 ;;
    esac
}
while [ "$(systemctl --user is-active mister-bot.service || true)" = activating ] ||
    ocupado; do
    echo "Esperando a que acabe la tarea en marcha..."
    sleep 5
done
if [ -n "$activos" ]; then systemctl --user stop $activos; fi

git pull --quiet --ff-only
if cambian_dependencias; then instalar; fi
$python -c "import main" # que al menos cargue antes de arrancar
git --no-pager log --oneline --no-merges "$antes..HEAD"
echo "Producción en $(git rev-parse --short HEAD)"
