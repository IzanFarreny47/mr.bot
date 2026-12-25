# Mister Bot

Bot que vigila una liga de Mister Fantasy (BeManager, `mister.mundodeportivo.com`) y te manda
por Telegram lo que conviene hacer: pujas, ventas, alineación y capitán, cláusulas y ofertas.

**Solo lee.** Nunca puja, vende, acepta ofertas, clausula ni guarda alineaciones: tú decides y
tú lo haces.

> Proyecto personal, sin relación con Mister, Mundo Deportivo ni futbolfantasy.com. Usa la API
> interna de la web con tu propia sesión, a ritmo bajo; puede dejar de funcionar si la cambian.
> Comprueba que su uso te está permitido.

## Qué hace

- **Informe diario** con lo importante, y avisos con sonido solo si algo no puede esperar.
- **Antes de cada jornada**, el once y el capitán, y un repaso dos horas antes si algo cambia.
- **Menú en Telegram** (`/menu`): mercado, ventas, once, cláusulas, cómo están los rivales, qué
  vender para conseguir un importe, ajustes y reglas de la liga. Escribe un nombre y te dice qué
  hacer con ese jugador.
- **Se evalúa solo:** mide qué pasó con cada recomendación y propone recalibrar sus modelos.

Los modelos estiman si un jugador jugará, sus puntos, cómo cambiará su valor, el riesgo de que te
lo quiten y si pujará un rival. Con eso calcula cuánto vale cada jugador *para ti*, en euros.
Está explicado en [`docs/como-funciona.md`](docs/como-funciona.md).

## Instalación

Necesitas git, Python 3.11 o posterior y un equipo que esté encendido la mayor parte del día
(un PC, una Raspberry Pi o un Android viejo). Se instala desde la terminal, una vez; el resto se
maneja desde Telegram.

### 1. Prepara dos cosas

- **Un bot de Telegram propio**, gratis: escribe a [@BotFather](https://t.me/BotFather), manda
  `/newbot` y guarda el token que te da.
- **Tu sesión de Mister.** Entra en <https://mister.mundodeportivo.com> con el ordenador, en la
  liga que quieras vigilar. Pulsa F12 → *Application* (*Aplicación*) → *Cookies* → la web de Mister
  y copia el valor de `refresh-token` (empieza por `ey`). En Firefox: F12 → *Almacenamiento*.
  Vale como tu contraseña: no la compartas. Si cierras sesión en la web, hay que copiarla otra vez.

### 2. Instálalo

Linux, Raspberry Pi o macOS:

```sh
git clone https://github.com/IzanFarreny47/mr.bot.git mister_bot && cd mister_bot
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python main.py setup      # te pide los dos tokens y las reglas de tu liga
.venv/bin/python main.py backfill   # el histórico y los datos de tu liga: una media hora
```

Windows (PowerShell):

```powershell
git clone https://github.com/IzanFarreny47/mr.bot.git mister_bot; cd mister_bot
python -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\python main.py setup
.venv\Scripts\python main.py backfill
```

En Android, sigue su [guía](deploy/android-termux/README.md). En `setup`, Enter deja las reglas
como están: se pueden cambiar después desde Telegram. Con `main.py recomendar` ya puedes ver las
recomendaciones por pantalla.

### 3. Déjalo funcionando solo

Son dos programas: el que hace las tareas a su hora y el que contesta en Telegram. En
[`deploy/README.md`](deploy/README.md) está cómo dejarlos puestos en cada sistema.

### 4. Termina en Telegram

Escribe `/start` a tu bot. Te guía para revisar las reglas de tu liga, tu estilo de juego y los
avisos. A partir de ahí, el informe llega solo cada día a las 08:00 y `/menu` abre todo lo demás.

Los tokens se guardan solo en `.env`, y los datos de tu liga en `data/`. Ninguno va a git: no los
compartas, porque el token de Mister da acceso a tu cuenta.

## Desarrollo

`pip install -e ".[dev]"`, `ruff check .` y `pytest` (sin red). Más en
[`docs/desarrollo.md`](docs/desarrollo.md).

## Licencia

[MIT](LICENSE).
