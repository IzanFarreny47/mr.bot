# Mister Bot en Android (Termux)

Un móvil Android viejo puede hacer de servidor. Se usa el modo `servicio`
(proceso permanente), porque Android no tiene cron ni systemd.

## Instalación

Instala Termux y Termux:Boot desde F-Droid (las versiones de Google Play están
abandonadas). Dentro de Termux:

```sh
pkg update
pkg install python python-numpy python-pandas git
git clone <url-del-repo> mister_bot && cd mister_bot
python -m venv --system-site-packages .venv
.venv/bin/pip install -e .
.venv/bin/python main.py setup
```

- **pandas y numpy salen de los paquetes de Termux, no de pip**: compilarlos en el
  móvil tarda mucho y suele fallar. Por eso el entorno virtual se crea con
  `--system-site-packages` (así ve los paquetes de `pkg`).
- No instales las dependencias de desarrollo (`.[dev]`) en el móvil.

## Arranque automático

1. Abre Termux:Boot una vez para que Android le dé permiso de arranque.
2. Copia el script:
   `mkdir -p ~/.termux/boot && cp deploy/android-termux/boot/mister-bot.sh ~/.termux/boot/ && chmod +x ~/.termux/boot/mister-bot.sh`
3. Reinicia el móvil o ejecuta el script a mano para probarlo.

## Que Android no mate el bot

- Ajustes de Android, Aplicaciones, Termux, Batería: **sin optimizar / sin restricciones**.
- El script ya ejecuta `termux-wake-lock` (también puedes lanzarlo a mano).
- Deja el móvil enchufado y con Wi-Fi.
- El registro del bot está en `data/logs/bot.log`.
