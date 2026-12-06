# Umbrel Discos

Widget para umbrelOS con la **capacidad y la salud** (temperatura, SMART, ciclos) de los discos del Umbrel, en español.

Estado: **en construcción**. La especificación completa está en [PLAN.md](PLAN.md).

## Instalar (cuando esté listo)

1. En umbrelOS: **App Store → ⋯ → Community App Stores → Añadir**, y pega `https://github.com/vmsebas/umbrel-discos`.
2. Instala **Discos** desde «Tienda de Vitor».
3. Clic derecho en la pantalla principal → **Editar widgets** → **Discos**.

## Mapa del disco

La página **Mapa del disco** (al final de la ficha) pinta los análisis de superficie que hace `scripts/mapa.sh` en el Umbrel: un cuadradito por cada tramo de 10 GiB, en verde, amarillo (lento), naranja (aviso) o rojo (error). Ver PLAN.md §10.

## Seguridad

Solo lee: nunca escribe en los discos ni lee la configuración de Umbrel. Detalles en la sección 5 de [PLAN.md](PLAN.md).

## Licencia

MIT.


## Vigilancia

Segunda app de la tienda: temperaturas de la Raspberry y los discos, con avisos a Uptime Kuma, corte de pruebas y apagado ordenado. Tiene permisos totales a propósito; ver PLAN.md §9. Empieza en modo simulacro.
