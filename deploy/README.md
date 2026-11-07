# Despliegue: cómo dejar el bot funcionando solo

El bot tiene dos modos de ejecución, elige **uno**:

| Modo | Qué hace | Cuándo elegirlo |
|---|---|---|
| `python main.py pendientes` | Ejecuta lo que toque ahora mismo y termina. Se llama cada 15 min desde el planificador del sistema. Es seguro lanzarlo a la vez (usa un archivo de bloqueo). | **Recomendado** en Windows, Linux, macOS y Raspberry Pi: el sistema lo reinicia y recupera lo perdido tras apagados. |
| `python main.py servicio` | Proceso permanente que duerme y ejecuta cada tarea a su hora; al arrancar recupera las perdidas. | Cuando no hay planificador (Android/Termux) o prefieres un solo proceso. |
| `python main.py escuchar` | Proceso permanente: el menú de Telegram (`/menu` y botones). Solo enseña lo que ya ha recogido el bot; no pide nada a Mister. | Siempre, junto al timer o al servicio. |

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

El bot escribe su propio registro en `data/logs/bot.log` (o en `DATA_DIR/logs`).
