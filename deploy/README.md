# Despliegue: cómo dejar el bot funcionando solo

El bot tiene dos modos de ejecución, elige **uno**:

| Modo | Qué hace | Cuándo elegirlo |
|---|---|---|
| `python main.py pendientes` | Ejecuta lo que toque ahora mismo y termina. Se llama cada 15 min desde el planificador del sistema. Es seguro lanzarlo a la vez (usa un archivo de bloqueo). | **Recomendado** en Windows, Linux, macOS y Raspberry Pi: el sistema lo reinicia y recupera lo perdido tras apagados. |
| `python main.py servicio` | Proceso permanente que duerme y ejecuta cada tarea a su hora; al arrancar recupera las perdidas. | Cuando no hay planificador (Android/Termux) o prefieres un solo proceso. |
| `python main.py escuchar` | Proceso permanente: el menú de Telegram (`/menu` y botones). Enseña lo que ya ha recogido el bot; solo 🔄 Recoger ahora pide datos a Mister. | Siempre, junto al timer o al servicio. |

## Qué archivo usar

| Sistema | Archivos |
|---|---|
| Windows | `windows/instalar_tarea.ps1` (y `desinstalar_tarea.ps1`) |
| Linux / Raspberry Pi | `linux/mister-bot.service` + `linux/mister-bot.timer` (systemd), o `linux/crontab.txt` (cron). Alternativa permanente: `linux/mister-bot-servicio.service`. Menú de Telegram: `linux/mister-bot-escucha.service` |
| macOS | `macos/com.misterbot.pendientes.plist` (launchd) |
| Android | `android-termux/` (ver su README) |

Todos son ejemplos: ajusta las rutas a donde tengas el proyecto. Antes de nada,
ejecuta `python main.py setup` y `python main.py backfill`.

En una Raspberry Pi con systemd de usuario, activa `loginctl enable-linger $USER`
para que el timer funcione sin sesión abierta.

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
(periodo 15 minutos, margen 1-2 horas; con `servicio`, que duerme entre tareas, periodo de
12 horas), copia su dirección de *ping* en `LATIDO_URL` del
`.env` y elige cómo te avisa (correo, Telegram...). El bot la llama en cada vuelta de
`pendientes` o de `servicio`; no manda ningún dato.

El bot escribe su propio registro en `data/logs/bot.log` (o en `DATA_DIR/logs`).
