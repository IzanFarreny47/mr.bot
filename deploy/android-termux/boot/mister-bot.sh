#!/data/data/com.termux/files/usr/bin/sh
# Script de arranque para Termux:Boot. Cópialo a ~/.termux/boot/ y hazlo ejecutable:
#   mkdir -p ~/.termux/boot
#   cp mister-bot.sh ~/.termux/boot/ && chmod +x ~/.termux/boot/mister-bot.sh
# Cambia PROYECTO si el bot está en otra carpeta.
PROYECTO="$HOME/mister_bot"

# Evita que Android duerma el proceso.
termux-wake-lock

cd "$PROYECTO" || exit 1
mkdir -p data
# El bot ya escribe su propio registro en data/logs/bot.log; esto recoge solo
# los errores que ocurran antes de que arranque el registro.
nohup .venv/bin/python main.py servicio >> data/arranque.log 2>&1 &
# El menú de Telegram (/menu y botones), en otro proceso.
nohup .venv/bin/python main.py escuchar >> data/arranque.log 2>&1 &
