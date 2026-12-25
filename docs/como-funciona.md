# Cómo funciona

El bot lee tu liga de Mister, estima qué va a pasar con cada jugador, lo convierte en euros y te
dice qué haría. Solo recomienda: nunca puja, vende ni toca nada en Mister.

```
Mister + futbolfantasy → base de datos → modelos (M1–M5) → valor para ti → decisiones (D1–D6) → Telegram
```

## Qué datos mira

- **De Mister**, con tu sesión: el mercado, tu plantilla y tu saldo, la clasificación, las plantillas
  y cláusulas de los rivales, los movimientos de la liga, y los puntos y el valor de cada jugador.
- **De futbolfantasy.com** (opcional, ver [`fuentes.md`](fuentes.md)): lesiones, sanciones y
  alineaciones probables.

Todo se guarda en una base de datos SQLite en tu equipo (`data/`). El motor trabaja solo con ella,
y con lo que se sabía en cada momento: así se puede repetir cualquier día pasado y medir.

## Qué estima: los modelos

| | Pregunta | Cómo |
|---|---|---|
| **M1** | ¿Jugará? | Alineación probable, titularidades y minutos recientes, lesiones y sanciones con su fecha de vuelta. Lo afina con su valor: el mercado suele saber quién cuenta |
| **M2** | ¿Cuántos puntos hará? | Su media, corregida hacia lo normal en alguien de su precio y posición si ha jugado poco; después, el rival y si juega en casa |
| **M3** | ¿Subirá o bajará su valor? | El valor tiene mucha inercia: lo que se movió estos días es lo que más dice. Los pesos cambian según el precio, y cuentan también los puntos por encima de lo esperado y las lesiones nuevas |
| **M4** | ¿Qué riesgo tiene? | Lesión, pérdida del puesto, valor inestable y, en los tuyos, que te lo clausulen |
| **M5** | ¿Pujarán los rivales, y cuánto? | Lo que han pagado antes, lo activos que están y qué posiciones les faltan |

Son modelos sencillos a propósito (medias suavizadas, regresiones con pocos pesos): hay pocos datos
por jugador, y así cada recomendación se puede explicar.

## Cuánto vale un jugador para ti

Un jugador vale lo que se espera que valga dentro de una semana **más los puntos que añade a tu
mejor once** en las próximas jornadas. Un buen delantero vale poco para quien ya tiene tres mejores.

Los puntos se pasan a euros: de serie, 250.000 € por punto (los 100.000 € que paga la liga y
150.000 € por lo que ayudan a ganar). Valen más si peleas por el primer puesto. Cerca del final de la
temporada, o de un reinicio de la liga, el dinero sobrante vale cada vez menos.

## Qué decide

| | Decisión | En pocas palabras |
|---|---|---|
| **D1** | Pujas | La puja máxima es lo que vale para ti menos un margen. La sugerida busca el mejor equilibrio entre ganar la subasta y no pagar de más. Elige la combinación que cabe en tu saldo y en tus plazas |
| **D2** | Ventas | Vender si te dan más de lo que vale para ti y hay un motivo: va a bajar, está lesionado, ha perdido el puesto... |
| **D3** | Once y capitán | Prueba todas las formaciones y capitanes posibles, y tiene en cuenta el multiplicador según el valor |
| **D4** | Cláusulas | Subir la de un jugador tuyo solo si cuesta menos que el riesgo de perderlo; pagar la de otro si vale bastante más para ti |
| **D5** | Ofertas | Si aceptar las que te hacen, y a quién le podrías ofrecer tú |
| **D6** | Saldo | Que no empieces la jornada en negativo, y qué vender si hace falta |

Se deciden en cadena (D1, D2, D5, D4 y D6): cada una sabe el dinero y las plazas que han
comprometido las anteriores. Al final, unas reglas fijas (`logic/rules.py`) comprueban que el
conjunto es posible. Con datos de más de 30 horas no recomienda nada.

## Cómo sabe si acierta

- **Mide cada recomendación** con lo que pasó de verdad, la siguieras o no.
- **«¿Y si lo hubiera comprado?»:** repasa también las ofertas que no se compraron. Aprende de sus
  predicciones, no de lo que tú haces.
- **Prueba cada modelo en el pasado**, avanzando en el tiempo: solo ve lo que se sabía ese día. Un
  cambio entra si mejora en datos que no ha visto.
- **Cada semana propone recalibrar** si hay datos nuevos y se gana algo. Lo aplicas tú, desde
  Telegram, y se puede deshacer.

Medido con la temporada 2026-27:

| | El bot | La referencia |
|---|---|---|
| Puntos por jugador y jornada, con alineaciones probables (error medio) | 1,84 | 2,06 con su media de la temporada |
| Lo mismo, sin ellas | 2,12 | 2,14 |
| Si el valor sube o baja mañana (aciertos) | 93 % | 84 % con la versión anterior del modelo |

Los puntos de una jornada son sobre todo azar: ahí se gana poco. El valor es mucho más predecible.

## Ajustarlo a tu liga

- **Desde Telegram** (⚙️ Ajustes): reglas de la liga, estilo de juego, reserva de dinero y avisos.
- **En `config.yaml`:** todo lo demás. [`config.example.yaml`](../config.example.yaml) explica cada
  parámetro. Los de los rivales (`rivales`) salen de una liga concreta de 8 managers en la que se
  puja poco; con el tiempo, el bot te propondrá los de la tuya.

## Dónde está cada cosa

| Carpeta | Qué hay |
|---|---|
| `core/` | Lo que habla con el exterior: Mister, futbolfantasy, Telegram, la base de datos y el programador de tareas |
| `logic/` | El motor. Sin red ni base de datos. `recommender.py` lo une todo |
| `deploy/` | Cómo dejarlo funcionando solo en cada sistema |
| `tests/` | Pruebas, sin red y con datos inventados |
