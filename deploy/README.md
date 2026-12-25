# Despliegue: cómo dejar el bot funcionando solo

Antes de nada, `python main.py setup` y `python main.py backfill` (ver el
[README](../README.md)). Después hacen falta **dos** programas en marcha: el que hace las tareas
(`pendientes` o `servicio`, elige **uno**) y el menú de Telegram (`escuchar`, **siempre**):

| Modo | Qué hace | Cuándo elegirlo |
|---|---|---|
| `python main.py pendientes` | Ejecuta lo que toque ahora mismo y termina. Se llama cada 15 min desde el planificador del sistema. Es seguro lanzarlo a la vez (usa un archivo de bloqueo). | **Recomendado** en Windows, Linux, macOS y Raspberry Pi: el sistema lo reinicia y recupera lo perdido tras apagados. |
| `python main.py servicio` | Proceso permanente que duerme y ejecuta cada tarea a su hora; al arrancar recupera las perdidas. | Cuando no hay planificador (Android/Termux) o prefieres un solo proceso. |
| `python main.py escuchar` | Proceso permanente: el menú de Telegram (`/menu` y botones). Enseña lo que ya ha recogido el bot; solo 🔄 Recoger ahora pide datos a Mister. | Siempre, junto al timer o al servicio. |

## Paso a paso

**Linux o Raspberry Pi** (systemd), con el proyecto en `~/mister_bot` (si no, cambia la ruta en
los archivos copiados):

```sh
mkdir -p ~/.config/systemd/user
cp deploy/linux/mister-bot.service deploy/linux/mister-bot.timer \
   deploy/linux/mister-bot-escucha.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now mister-bot.timer mister-bot-escucha.service
loginctl enable-linger $USER   # para que funcione sin la sesión abierta
```

**Windows** (PowerShell, dentro de la carpeta del proyecto; no hace falta ser administrador):

```powershell
powershell -ExecutionPolicy Bypass -File deploy\windows\instalar_tarea.ps1
```

**macOS**, dentro de la carpeta del proyecto:

```sh
mkdir -p ~/Library/LaunchAgents
for f in pendientes escucha; do
  sed "s|/Users/usuario/mister_bot|$PWD|" deploy/macos/com.misterbot.$f.plist \
    > ~/Library/LaunchAgents/com.misterbot.$f.plist
  launchctl load ~/Library/LaunchAgents/com.misterbot.$f.plist
done
```

**Android:** [`android-termux/README.md`](android-termux/README.md).

**Comprueba que va:** escribe `/start` a tu bot. Si no contesta, mira `data/logs/menu.log`.

## Qué archivo usar

| Sistema | Archivos |
|---|---|
| Windows | `windows/instalar_tarea.ps1` (las tareas y el menú; para quitarlos, `desinstalar_tarea.ps1`) |
| Linux / Raspberry Pi | `linux/mister-bot.service` + `linux/mister-bot.timer` (systemd), o `linux/crontab.txt` (cron). Alternativa permanente: `linux/mister-bot-servicio.service`. Menú de Telegram: `linux/mister-bot-escucha.service` |
| macOS | `macos/com.misterbot.pendientes.plist` y, para el menú, `macos/com.misterbot.escucha.plist` (launchd) |
| Android | `android-termux/` (ver su README) |

Todos son ejemplos: ajusta las rutas a donde tengas el proyecto.

## Ponerlo al día

- **Linux o Raspberry Pi:** `sh deploy/linux/actualizar.sh`.
- **Android:** `sh deploy/android-termux/actualizar.sh`.
- **Windows y macOS:** `git pull` y, si ha cambiado `pyproject.toml`, otra vez
  `pip install -e .`. Las tareas usan la versión nueva en la siguiente vuelta; el menú, al
  reiniciar el equipo.

## Dos copias: producción y desarrollo

Si programas en el mismo equipo en que corre el bot, ten dos carpetas. El planificador
ejecuta los archivos tal como estén: con una sola, una rama a medias estaría en producción
en 15 minutos.

- **Producción** (p. ej. `mister_bot-prod`): un clon aparte, siempre en `main`, con su
  `.venv`, su `.env`, su `config.yaml` y los **datos de verdad** (`data/`). Los servicios
  apuntan aquí. Se pone al día con `sh deploy/linux/actualizar.sh`.
- **Desarrollo:** el clon donde programas, con una **copia** de la BD (`DATA_DIR=data/dev` en
  su `.env`). Así una migración a medias no toca el histórico, que no se puede recuperar.

Es un clon y no un `git worktree` porque git no deja tener `main` abierta en dos a la vez.

## Copia de seguridad fuera del equipo

La copia diaria se queda en `data/copias`. Para que además suba a tu Google Drive, cifrada:

1. Instala [rclone](https://rclone.org) (`pacman -S rclone`, `apt install rclone`,
   `pkg install rclone`).
2. `rclone config` → un remoto de tipo `drive` (p. ej. `gdrive`; abre el navegador para dar
   permiso) y otro de tipo **`crypt`** encima (p. ej. `copias-mister`, sobre
   `gdrive:mister-bot`). **Guarda su contraseña fuera del equipo:** sin ella, las copias no se
   pueden abrir.
3. En `config.yaml`: `copias: {remoto: "copias-mister:"}`, y prueba con `python main.py copia`.

El bot no sube nada a un remoto sin cifrar, porque la BD lleva los nombres de los managers.

## Que te avise si se para

Un equipo apagado no puede avisar. Crea un *check* gratis en <https://healthchecks.io>
(periodo 15 minutos, margen 1-2 horas; también con `servicio`, que se despierta como mucho cada
15), copia su dirección de *ping* en `LATIDO_URL` del
`.env` y elige cómo te avisa (correo, Telegram...). El bot la llama en cada vuelta de
`pendientes` o de `servicio`; no manda ningún dato.

Los registros están en `data/logs` (o `DATA_DIR/logs`): `bot.log`, el de las tareas, y
`menu.log`, el del menú de Telegram.
