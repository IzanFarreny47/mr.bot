#!/data/data/com.termux/files/usr/bin/sh
# Deja el bot y el menú de Telegram en marcha, y los vuelve a arrancar si se caen.
# Lo llama Termux:Boot al encender el móvil (ver ../README.md).
#   Arrancarlo: sh deploy/android-termux/boot/mister-bot.sh
#   Pararlo:    sh deploy/android-termux/boot/mister-bot.sh parar
PAUSA_S="${PAUSA_S:-60}"
aqui=$(cd "$(dirname "$0")" && pwd)
yo=$aqui/$(basename "$0")
PROYECTO="${PROYECTO:-$aqui/../../..}" # la raíz del repositorio

cd "$PROYECTO" || exit 1
mkdir -p data
PID=data/arranque.pid

# Tras un corte de luz queda el número de antes, que ahora puede ser de otro programa (o
# de este mismo script arrancando): se mira que sea el que se queda en marcha.
en_marcha() {
    [ -f "$PID" ] && [ "$(cat "$PID")" != $$ ] &&
        tr '\0' ' ' 2>/dev/null <"/proc/$(cat "$PID")/cmdline" |
        grep -q "mister-bot.sh quedarse"
}

if [ "$1" = parar ]; then
    if en_marcha; then
        proceso=$(cat "$PID")
        kill "$proceso"
        while kill -0 "$proceso" 2>/dev/null; do sleep 1; done
    fi
    exit 0
fi
if en_marcha; then
    echo "El bot ya está en marcha"
    exit 0
fi
if [ "$1" != quedarse ]; then
    # En segundo plano, para que Termux:Boot (o la terminal) no se quede esperando.
    # El bot ya escribe su registro en data/logs/bot.log; arranque.log recoge solo los
    # errores de antes de que empiece ese registro.
    nohup sh "$yo" quedarse >>data/arranque.log 2>&1 &
    exit 0
fi

echo $$ >"$PID"
# Evita que Android duerma el proceso.
command -v termux-wake-lock >/dev/null && termux-wake-lock

mantener() {
    hijo=
    trap '[ -n "$hijo" ] && kill "$hijo" 2>/dev/null; exit 0' TERM
    while :; do
        .venv/bin/python main.py "$1" &
        hijo=$!
        wait "$hijo"
        echo "$(date) $1 se ha parado: vuelve a arrancar en $PAUSA_S s"
        sleep "$PAUSA_S" &
        hijo=$!
        wait "$hijo"
    done
}
mantener servicio &
tareas=$!
mantener escuchar &
menu=$!
trap 'kill "$tareas" "$menu" 2>/dev/null; wait; rm -f "$PID"; exit 0' TERM INT
wait
