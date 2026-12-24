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
El detalle está en [`docs/plan.md`](docs/plan.md) (Parte C).

## Instalación

Necesitas Python 3.11 o posterior y un bot de Telegram propio, gratis, creado con
[@BotFather](https://t.me/BotFather).

```sh
git clone <este repositorio> mister_bot && cd mister_bot
python -m venv .venv
.venv/bin/pip install -e .          # en Windows: .venv\Scripts\pip
.venv/bin/python main.py setup      # tokens y reglas de tu liga
.venv/bin/python main.py backfill   # el histórico; tarda un rato
.venv/bin/python main.py recomendar # las recomendaciones, por pantalla
```

Para que trabaje solo (Linux, Raspberry Pi, macOS, Windows o Android con Termux):
[`deploy/README.md`](deploy/README.md).

Los tokens se guardan solo en `.env`, y los datos de tu liga en `data/`. Ninguno va a git: no los
compartas, porque el token de Mister da acceso a tu cuenta.

## Desarrollo

`pip install -e ".[dev]"`, `ruff check .` y `pytest` (sin red). Más en
[`docs/desarrollo.md`](docs/desarrollo.md) y [`docs/endpoints.md`](docs/endpoints.md).
