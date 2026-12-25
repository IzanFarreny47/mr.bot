# Mister Bot en Android (Termux)

Un móvil Android viejo puede hacer de servidor. Se usa el modo `servicio` (proceso permanente),
porque Android no tiene cron ni systemd.

## Instalación

Instala **Termux** y **Termux:Boot** desde F-Droid (las versiones de Google Play están
abandonadas) y abre Termux:Boot una vez, para que Android le dé permiso de arranque. Dentro de
Termux:

```sh
pkg update
pkg install python python-numpy python-pandas git
git clone https://github.com/IzanFarreny47/mr.bot.git ~/mister_bot && cd ~/mister_bot
python -m venv --system-site-packages .venv
.venv/bin/pip install -e .
```

- **pandas y numpy salen de los paquetes de Termux, no de pip:** compilarlos en el móvil tarda
  mucho y suele fallar. Por eso el entorno se crea con `--system-site-packages`.
- No instales las dependencias de desarrollo (`.[dev]`) en el móvil.

Después, una de las dos:

- **Empiezas de cero:** `.venv/bin/python main.py setup` y `.venv/bin/python main.py backfill`
  (una media hora). La cookie de Mister se copia en un ordenador; mándatela al móvil por un medio
  tuyo y bórrala después.
- **Ya tenías el bot en otro equipo:** ver «Traerlo de otro equipo».

## Arranque

```sh
mkdir -p ~/.termux/boot
echo 'sh ~/mister_bot/deploy/android-termux/boot/mister-bot.sh' > ~/.termux/boot/mister-bot.sh
chmod +x ~/.termux/boot/mister-bot.sh
sh ~/.termux/boot/mister-bot.sh        # arráncalo ya
```

Deja en marcha las tareas y el menú de Telegram, y si alguno se cae lo vuelve a arrancar al
minuto. Escribe `/start` a tu bot para comprobarlo. Para pararlo:
`sh deploy/android-termux/boot/mister-bot.sh parar`.

## Que Android no mate el bot

- Ajustes de Android → Aplicaciones → Termux → Batería: **sin restricciones**. Lo mismo con
  Termux:Boot.
- Deja el móvil enchufado y con Wi-Fi. El script ya pide a Android que no lo duerma
  (`termux-wake-lock`).
- Pon el [aviso de que se ha parado](../README.md#que-te-avise-si-se-para): un móvil apagado no
  puede avisar.

## Ponerlo al día

`sh deploy/android-termux/actualizar.sh`: espera a que acabe lo que esté haciendo, lo para, baja la
última versión y lo arranca. Si algo falla, vuelve a la que había.

## Traerlo de otro equipo

El histórico no se puede recuperar entero, así que hay que llevárselo. **Para antes el bot en el
equipo viejo** y no vuelvas a arrancarlo: los dos usarían el mismo bot de Telegram y recibirías
todo repetido (en Linux: `systemctl --user disable --now mister-bot.timer
mister-bot-escucha.service`).

Copia a la misma ruta dentro de `~/mister_bot` (por cable, o con `scp` tras `pkg install openssh`):

| Archivo | Qué es |
|---|---|
| `.env` | Los tokens. Bórralo de cualquier sitio intermedio |
| `config.yaml` | Tus reglas y parámetros |
| `config/mapeo_manual.yaml` | Emparejamientos de jugadores hechos a mano, si tienes |
| `data/mister.db` | Todo el histórico. Con el bot parado; si hay `mister.db-wal`, cópialo también |
| `data/ajustes.yaml` | Lo cambiado desde Telegram |

Si en el `.env` hay una línea `DATA_DIR`, quítala o ajústala. Comprueba con
`.venv/bin/python main.py recomendar` antes de arrancarlo. La copia de seguridad en la nube
(`rclone`) hay que configurarla otra vez en el móvil.

## Si algo va mal

- `data/logs/bot.log` y `data/logs/menu.log`: los registros del bot y del menú.
- `data/arranque.log`: los errores de antes de que empiece ese registro y cada vez que se ha
  vuelto a arrancar.
