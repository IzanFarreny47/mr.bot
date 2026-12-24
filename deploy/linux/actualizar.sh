#!/bin/sh
# Pone la copia de producción al día con `main` (ver deploy/README.md).
#   sh deploy/linux/actualizar.sh
# Lánzalo dentro de la copia de producción. Para el timer y el menú, baja `main`,
# reinstala las dependencias si han cambiado y vuelve a arrancarlos. Si algo falla, los
# arranca con la versión que había.
set -eu
cd "$(dirname "$0")/../.."

if [ "$(git branch --show-current)" != "main" ]; then
    echo "Esto no es una copia de producción: está en otra rama que no es main" >&2
    exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Hay cambios sin guardar en la copia de producción: no se toca" >&2
    exit 1
fi

activos=""
for unidad in mister-bot.timer mister-bot-escucha.service mister-bot-servicio.service; do
    if systemctl --user is-active --quiet "$unidad"; then activos="$activos $unidad"; fi
done
arrancar() { if [ -n "$activos" ]; then systemctl --user start $activos; fi; }
trap arrancar EXIT
if [ -n "$activos" ]; then systemctl --user stop $activos; fi
# Una vuelta de tareas en marcha termina antes de cambiarle el código.
while [ "$(systemctl --user is-active mister-bot.service || true)" = "activating" ]; do
    sleep 2
done

antes=$(git rev-parse HEAD)
git pull --quiet --ff-only
if ! git diff --quiet "$antes" HEAD -- pyproject.toml; then
    .venv/bin/python -m pip install --quiet -e .
fi
.venv/bin/python -c "import main"  # que al menos cargue antes de arrancar
git --no-pager log --oneline --no-merges "$antes..HEAD"
echo "Producción en $(git rev-parse --short HEAD)"
