# Fuentes externas

Mister no da todo lo que necesita el motor. Estas fuentes son **opcionales**: sin ellas el bot
funciona solo con Mister, con menos confianza en las recomendaciones.

## futbolfantasy.com

Aporta lesiones y dudas (con probabilidad de jugar y fecha de vuelta), sanciones y las
alineaciones probables (titulares y suplentes con su probabilidad) de los partidos de la jornada.

- La web es de su propietario. El bot lee pocas páginas al día (2 para los estados y 1 por
  partido de la jornada, unas 12 en total), con pausas entre peticiones, un User-Agent que
  identifica el proyecto y solo para uso personal.
- Cada usuario es responsable de respetar los términos de uso de la web.
- Se desactiva con `fuentes.futbolfantasy.activa: false` en `config.yaml`; con
  `fuentes.futbolfantasy.alineaciones: false` solo se piden las dos páginas de estados.
- Si la web cambia o no responde, el bot lo registra, sigue sin esos datos y lo indica en el
  resumen de la recogida (`fuentes_caidas`).
- La página de sancionados incluye también a los entrenadores sancionados (sin enlace de
  jugador, con la foto en `uploads/images/entrenadores/`): el bot se los salta.

### Emparejamiento con Mister

Los nombres difieren entre sitios ("Vinícius Júnior" / "Vini Jr."). El bot empareja equipos y
jugadores solo dentro del mismo equipo y, si hay duda, prefiere no emparejar. Los que no
empareja los lista el log de la recogida: se añaden a `config/mapeo_manual.yaml` (hay una plantilla
en `config/mapeo_manual.example.yaml`) y tienen prioridad sobre lo automático.

## Calendario de LaLiga

Sale de la ficha de cada jugador de Mister (todas las jornadas de su equipo, con rival y fecha
de inicio); no usa ninguna web externa.
