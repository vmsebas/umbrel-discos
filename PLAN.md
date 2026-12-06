# Umbrel Discos — plan para construir

Widget para la pantalla principal de umbrelOS que enseña **capacidad y salud** de los discos del Umbrel de Vitor, con una ficha detallada por disco. Este documento es la especificación: quien lo construya (Claude Code) debe leerlo entero antes de empezar.

Idioma de la interfaz: **español**. Números con coma decimal (`1,9 TB`, `38,5 °C`).

---

## 1. Contexto (diciembre 2026)

- **Equipo:** Raspberry Pi 5 (8 GB), umbrelOS **2.0.1**, por wifi. Acceso remoto por Tailscale (`http://umbrel`, `100.124.181.89`).
- **Discos** (todos por USB):

| Papel | Disco | Adaptador | Puerto | Etiqueta en Umbrel | Formato |
|---|---|---|---|---|---|
| Sistema | SSD WD Blue 250 GB (`WDC WDS250G2B0A`) | Carcasa **NGS** | USB 3 (azul) | almacenamiento interno | — |
| Almacén | HDD WD Red 3 TB (`WDC WD30EFRX-68EUZN0`) | **UGREEN** SATA-USB | USB 3 (azul) | `Almacen` | ext4 |
| Copias | HDD WD Blue 4 TB (`WDC WD40EZRZ-22GXCB0`) | **UGREEN** SATA-USB | USB 2 (negro) | `Copias` | ext4 |

- Los discos externos aparecen en el host en `/home/umbrel/umbrel/external/<Etiqueta>` (en Files: `/External/<Etiqueta>`).
- El **WD Blue 4 TB** tiene ~2,3 millones de ciclos de carga de cabezal (Load_Cycle_Count): es el disco que más interesa vigilar.
- Con estos adaptadores UGREEN el SMART se leyó sin problemas en esta misma Pi (con `smartctl -d sat`). La carcasa NGS del SSD **no está probada**.
- **Lección aprendida:** un cable USB defectuoso en el SSD del sistema tumbó Umbrel entero. Todo lo que toque USB debe ser prudente: consultas SMART **espaciadas** y con tiempo límite.
- umbrelOS permite **3 widgets** a la vez en la pantalla principal.

## 2. Qué hay que construir

Una app de Umbrel instalable desde una **tienda comunitaria** (este mismo repositorio), con:

### 2.1 Widget `discos` (tipo `four-stats`)

Cuatro casillas, en este orden:

| Casilla | `title` | `text` | `subtext` |
|---|---|---|---|
| 1 | `SSD sistema` | % usado (`1 %`) | temperatura y estado (`34 °C`, o `—` si no hay SMART) |
| 2 | `Almacen` | % usado | temperatura y estado |
| 3 | `Copias` | % usado | temperatura y estado |
| 4 | `Estado` | `Todo bien` / `1 aviso` / `2 avisos` / `Fallo` | `3 / 3 conectados` |

- Las casillas 2 y 3 salen de las etiquetas reales de los discos externos (orden alfabético o configurable), no a mano. Si hay más de dos discos externos, el widget muestra los dos primeros y la casilla 4 cuenta todos.
- Si falta un disco esperado (estaba y ya no está), la casilla 4 lo dice: `2 / 3 conectados`.
- Refresco del widget: `refresh: 30s`. La respuesta se sirve de una caché en memoria; **nunca** lanza `smartctl` dentro de la petición del widget.
- Formato exacto del JSON de `four-stats`: copiarlo del widget `lightning-stats` de la app oficial Lightning Node (`getumbrel/umbrel-apps`, `lightning/umbrel-app.yml`) y comprobarlo en el umbrelOS real. Incluir `example` en el manifiesto.

### 2.2 Ficha de discos (al pulsar el widget)

Página web de la app (enlace del widget y icono de la app). Una tarjeta por disco con:

- Nombre y papel: `Copias · WD Blue 4 TB`, con etiqueta de estado (`Bien` / `Vigilar` / `Fallo`).
- Barra de capacidad: usado / libre / total.
- Temperatura, horas encendido, ciclos de carga de cabezal, sectores reasignados, sectores pendientes, errores CRC de la interfaz, estado general SMART (PASSED/FAILED).
- Actividad: leyendo / escribiendo / parado (de `/proc/diskstats`, comparando lecturas cada pocos segundos) con MB/s.
- «Última lectura SMART: hace X min».
- Aspecto: el de umbrelOS 2.0 (fondo oscuro translúcido, tarjetas redondeadas). Sin librerías externas.
- Debe verse bien en el iPhone (la app de Umbrel abre las apps dentro).

### 2.3 Avisos (fase 3)

Cuando algo pasa a `Vigilar` o `Fallo`, avisar a Uptime Kuma (ya instalado en el mismo Umbrel, `http://umbrel.local:8385`) mediante un **monitor Push**: la app llama a la URL push con `status=down` y un mensaje corto, o `status=up` cuando todo está bien. La URL push se configura como variable de entorno de la app (no va en el repositorio). Uptime Kuma ya avisa por Telegram.

## 3. Reglas de salud (umbrales)

| Dato | Bien | Vigilar | Fallo |
|---|---|---|---|
| Estado SMART general | PASSED | — | FAILED |
| Temperatura HDD | < 45 °C | 45–54 °C | ≥ 55 °C |
| Temperatura SSD | < 55 °C | 55–69 °C | ≥ 70 °C |
| Sectores reasignados (5) | 0 y sin subir | > 0 estable | sube respecto a la lectura anterior |
| Sectores pendientes (197) / incorregibles (198) | 0 | — | > 0 |
| Errores CRC (199) | estable | sube (suele ser cable o adaptador) | — |
| Ciclos de cabezal (193) | < 600.000 | ≥ 600.000 | — |
| Disco esperado ausente | — | — | Fallo |
| Espacio libre | > 15 % | 5–15 % | < 5 % |

Guardar el historial mínimo (último valor de cada contador por disco) en `${APP_DATA_DIR}` para poder decir «sube».

## 4. Cómo leer los datos

- **Capacidad:** `statvfs` sobre los puntos de montaje (externos en solo lectura; el interno sobre el directorio de datos de Umbrel).
- **Mapa etiqueta → dispositivo** (`Almacen` → `/dev/sdb1` → `/dev/sdb`): por `/sys` y la tabla de montajes del host. Encontrar la forma más limpia y documentarla.
- **SMART:** `smartctl --json -a -d sat /dev/sdX` (probar también sin `-d sat` si falla). Una consulta por disco **cada 30 minutos**, en un hilo aparte, con tiempo límite de 20 s, nunca dos a la vez, y sin consultas de autotest (`-t`). Si un disco no responde a SMART, marcarlo `—` y no reintentar hasta la siguiente ronda.
- **Actividad:** `/proc/diskstats` del host cada 5 s.

## 5. Seguridad (no negociable)

1. **Solo lectura.** Ninguna orden que escriba en los discos. Solo `smartctl -i/-a/-H/--json`, nunca `-t`, `-s`, `-o` ni `--set`.
2. **No montar `umbrel.yaml`** ni ningún archivo de configuración de Umbrel (contiene, entre otras cosas, el secreto del 2FA). El app de referencia `hades-ext-disk` lo hacía para leer el fondo de pantalla: **no copiar eso**.
3. Permisos mínimos para SMART: acceso a los dispositivos de bloque en lectura y la capacidad que haga falta (`SYS_RAWIO`), nada de `privileged: true` salvo que se demuestre imprescindible y se documente por qué.
4. Sin salida a internet en tiempo de ejecución. Imagen Docker propia, construida en GitHub Actions para `linux/arm64` (y `amd64`), publicada en `ghcr.io/vmsebas/umbrel-discos`, y referenciada en `docker-compose.yml` **con digest** (`@sha256:…`).
5. Proceso no root salvo lo imprescindible para `smartctl`.
6. Nada de claves en el repositorio. La URL push de Uptime Kuma va como variable de entorno.

## 6. Estructura del repositorio (tienda comunitaria de Umbrel)

```
umbrel-app-store.yml          # id: vmsebas  name: "Tienda de Vitor"
vmsebas-discos/
  umbrel-app.yml              # id: vmsebas-discos, widget four-stats
  docker-compose.yml          # app_proxy + app
  icon.svg
app/                          # código fuente de la imagen
  Dockerfile                  # python:3.12-alpine + smartmontools
  server.py                   # servidor HTTP (solo biblioteca estándar)
  static/                     # ficha de discos
.github/workflows/imagen.yml  # build multi-arquitectura a GHCR
PLAN.md                       # este documento
README.md
LICENSE                       # MIT
```

El id de la app debe llevar el prefijo de la tienda (`vmsebas-…`) y coincidir con el nombre de la carpeta.

**Referencia:** `github.com/hm-webgeek/umbrel-hades-apps` (`hades-ext-disk`), un widget de capacidad revisado el 3-12-2026. **No tiene licencia**: tomar solo ideas (montaje de `/home/umbrel/umbrel/external` en solo lectura, endpoint del widget), **no copiar su código**.

## 7. Fases y criterios de aceptación

**Fase 1 — Capacidad**
- Widget `four-stats` con % usado y libre de SSD, Almacen y Copias, y casilla de estado con discos conectados.
- Ficha con barras de capacidad.
- Probado instalado de verdad en el Umbrel, y que desconectar/conectar un disco se refleja sin romper nada.

**Fase 2 — Salud**
- SMART cada 30 min con las reglas de la sección 3; temperatura en las casillas; ficha completa.
- Comprobado que la consulta SMART **no** provoca desconexiones USB (vigilar `dmesg`/registros de Umbrel durante varias rondas). Probar primero con los discos de datos; el SSD del sistema (carcasa NGS) el último.

**Fase 3 — Avisos**
- Monitor Push en Uptime Kuma y prueba de que llega el aviso por Telegram al simular un estado `Vigilar`.

**En cada fase:** consumo medido (memoria y CPU del contenedor) y anotado en el README.

## 8. Cómo se instala (para Vitor)

1. En Umbrel: **App Store → ⋯ → Community App Stores → Añadir** → `https://github.com/vmsebas/umbrel-discos`.
2. Instalar **Discos** desde «Tienda de Vitor».
3. Clic derecho en la pantalla principal → **Editar widgets** → elegir **Discos** (si ya hay 3, quitar uno).

---

## 9. App «Vigilancia» (vmsebas-vigilancia), añadida el 5-12-2026

App aparte de Discos, pedida por Vitor para vigilar temperaturas antes de la prueba larga del Toshiba (badblocks de solo lectura en el disco «Pruebas»). Sustituye al script provisional `vigilancia.sh` (temporizador systemd en el host).

- **Por qué aparte y con permisos totales:** Discos es de solo lectura (§5) y debe seguir así. Vigilancia tiene que actuar: parar `badblocks`, dormir el disco de pruebas (`hdparm -y`) y apagar la Pi (`nsenter -t 1 … systemctl poweroff`). Eso exige `privileged: true` y `pid: host`. Vitor lo aprobó el 5-12-2026. Las reglas 1, 3 y 5 de §5 **no** se aplican a esta app; la 2, 4 y 6 sí (no monta `umbrel.yaml`, imagen fijada por digest, sin secretos en el repo).
- **Lectura, cada minuto:** temperatura de la CPU (`/sys/class/thermal/thermal_zone0/temp`). SMART con `smartctl -n standby -i -A` (no despierta discos dormidos): el disco de pruebas cada minuto, los demás cada 5 min, el SSD del sistema **nunca** (se detecta por el montaje de `/home/umbrel/umbrel` y, por si acaso, por el modelo `WDS250G2B0A`).
- **Umbrales (°C), aviso / corte / apagar:** Raspberry 70 / 80 / 85; discos 50 / 55 / 60; SSD 60 / 65 / 70. Fuentes: WD Red 0–65 °C, WD Blue 3,5" y Toshiba MD04 0–60 °C, la Pi 5 frena a 80 y 85 °C.
- **Acciones:** aviso → Uptime Kuma (Push `status=down`). Corte (2 lecturas seguidas) → para `badblocks` y duerme el disco de pruebas (los demás solo si no están montados). Apagar (5 lecturas seguidas) → apagado ordenado de la Pi.
- **Modo simulacro** activado al instalar: solo apunta lo que haría. Se quita desde la página de la app.
- **Configuración** en `${APP_DATA_DIR}/data/config.json`, editable desde la página (la URL Push de Uptime Kuma la pega Vitor ahí; no va en el repo). Registro en `temperaturas.csv` y `eventos.log`.
- **Imagen:** la misma de Discos (`ghcr.io/vmsebas/umbrel-discos`, desde la 0.4.0), que ya incluye `vigilancia.py`; el compose de Vigilancia arranca ese archivo. Así no hace falta otro flujo de GitHub Actions. Discos sigue fijada a su propio digest.

---

## 10. Página «Mapa» (mapa de superficie), añadida el 6-12-2026

Pedida por Vitor para ver el análisis del Toshiba 4 TB (y de futuros discos) como un mapa de cuadraditos de colores, al estilo de Victoria o HD Sentinel. Antes se miró lo que ya existe: no hay nada gratuito que lo haga dentro de Umbrel (Scrutiny solo enseña SMART; Sectorama mide la velocidad en unos pocos puntos; Victoria, HD Sentinel y MHDD son de Windows).

- **Quién escanea:** `scripts/mapa.sh`, en el host, como servicio `systemd-run`. Lee el disco entero por tramos de 10 GiB con `dd iflag=direct` a `/dev/null` (solo lectura) y apunta por tramo velocidad, errores de lectura y SMART (5, 197, 198, 194). Se niega a analizar un disco montado. Pausa a 55 °C y sigue al bajar de 45 °C.
- **Dónde deja los datos:** `/home/umbrel/mapas/<nombre>.csv` y `<nombre>.json` (modelo, `total_GB`, `reasignados_inicio`). Discos monta esa carpeta en solo lectura en `/mapas`. Nada más de `/home/umbrel` se monta (§5.2).
- **Discos solo pinta:** `/api/mapas`, `/api/mapa?nombre=` y la página `/mapa` (enlace al final de la ficha). La app no lanza escaneos: §5 sigue igual.
- **Colores por tramo:** rojo = errores de lectura, pendientes o incorregibles > 0; naranja = los reasignados suben respecto al tramo anterior (o a `reasignados_inicio`); amarillo = lectura por debajo del 90 % de la mediana de los 5 tramos vecinos a cada lado (relativo, porque un disco va más lento hacia el final); verde = bien; gris = sin leer; azul = leyendo ahora.
- **Estado:** «Analizando» si el CSV se escribió hace menos de 3 tramos (mín. 15 min); «Parado» si no; «Terminado» con todos los tramos. Velocidad «ahora», tiempo por tramo y fin estimado = mediana de los últimos 5 tramos completos (la velocidad cambia con el puerto USB: el Toshiba pasó de 36 a ~165 MB/s al moverlo al hub); la media global se muestra aparte.
- El Toshiba empezó con el script antiguo en `~/toshiba-mapa.csv`; se ve en la página con un enlace duro (`ln`) a `~/mapas/toshiba.csv`, que sigue al fichero porque el script escribe con `>>`.

---

## 11. Vigilante del Wi-Fi en Vigilancia, añadido el 6-12-2026

La Pi va por Wi-Fi hasta que la torre esté junto al router. La noche del 5 al 6 de diciembre estuvo 12 h asociada al Wi-Fi sin pasar datos. Se puso un vigilante con un temporizador systemd en `/etc`, pero umbrelOS borra lo que está fuera de `/home/umbrel` al reiniciar, así que pasa a la app Vigilancia (que ya tiene `privileged` y `pid: host`).

- Cada 2 min, desde el espacio de red del equipo (`nsenter -t 1 -n`), `ping` a la puerta de enlace, a 1.1.1.1 y a 8.8.8.8. Si responde uno, hay red.
- Sin red: fallo 2 (~4 min) `nmcli device reconnect wlan0`; fallo 4 (~8 min) y luego cada 3 fallos, `nmcli radio wifi off/on`; desde el fallo 10 (~20 min), `systemctl reboot` del equipo, solo si lleva más de 6 h encendido y no hay `badblocks` ni `mapa.sh` en marcha.
- Al arrancar quita el ahorro de energía del Wi-Fi (`802-11-wireless.powersave 2` en la conexión de `wlan0`).
- No depende del simulacro (ese es para las temperaturas). Se desactiva desde la página («solo mira»).
- Si el temporizador antiguo `wifi-vigia.timer` sigue activo en el host, la app solo mira, para no actuar dos veces.
- Registro en `/home/umbrel/wifi-vigia/registro.log` (mismo sitio que el script antiguo) y en la página.

---

## 12. App «Servidor» (Discos + Vigilancia + pruebas), decidida el 6-12-2026

Vitor no quiere muchas apps y pidió poder lanzar, con un botón y sobre cualquier disco (también nuevos), una prueba de **lectura** o de **escritura**. Se buscó antes: no hay app; lo que se usa son scripts de terminal (Spearfoot `disk-burnin.sh`, `bht`). Decisión de Vitor: una sola app **Servidor** (`vmsebas-servidor`) con dos piezas por dentro, como MailFlow Plus. MailFlow Plus sigue aparte.

- **`web`** (detrás de `app_proxy`): `server.py`. Mismos permisos mínimos que Discos (§5): widget, ficha, mapas, y las páginas Vigilancia y Pruebas. No toca nada: lo que actúa lo pide a `vigilante`.
- **`vigilante`** (sin página propia, no sale por `app_proxy`): `vigilancia.py` con `privileged` y `pid: host` (§9): temperaturas, Wi-Fi (§11) y el motor de pruebas. Su API de escritura exige la cabecera `X-Token` = `${APP_SEED}`, que solo conocen las dos piezas: la red de Docker de Umbrel la comparten todas las apps.
- **Pruebas** (`pruebas.py`, en `vigilante`):
  - Lectura: `dd iflag=direct` a `/dev/null` por tramos de 10 GiB (como `mapa.sh`).
  - Escritura rápida: `badblocks -w -t 0xaa` por tramo (escribe y comprueba). Completa: 4 patrones (`0xaa 0x55 0xff 0x00`).
  - Antes y después: SMART (5, 197, 198, 194) y autotest corto. Veredicto: **retirar** si hay errores, pendientes o incorregibles; **vigilar** si suben los reasignados; **apto** si no.
  - Pausa a 55 °C, sigue a 45 °C. Pausar, parar y reanudar desde el último tramo. Tras un reinicio la prueba queda «parada» (no se reanuda sola).
  - Resultado en `/home/umbrel/mapas/<id>.csv` + `.json`, el mismo formato que lee la página Mapa.
- **Salvaguardas de escritura** (las comprueba `vigilante`, no la página): nunca el SSD del sistema; nunca un disco con algo montado; nunca un disco ocupado por otra prueba o por un proceso del host (`mapa.sh`, `badblocks`, `dd`); hay que escribir el número de serie exacto, que se compara con el que da `smartctl`.
- **Mudanza:** antes de desinstalar Vigilancia, copiar su `data/` (config con la URL de Uptime Kuma, historial) a `vmsebas-servidor/data/vigilancia/`. Discos solo guarda `estado.json` (discos vistos), que se vuelve a crear solo.
- Discos y Vigilancia siguen en la tienda hasta que Servidor esté instalada y comprobada; luego se quitan.
- **Vigilar bien (pedido por Vitor, 6-12-2026):** avisar por **subida** respecto a la lectura anterior, no por valor absoluto, de SMART 5, 187, 188, 197, 198 y 199 (199 suele ser cable o adaptador). Seguir también 193 (ciclos de cabezal; WD los garantiza hasta ~300.000 y Copias pasa de 2,3 millones), 9 (horas) y la temperatura máxima. SMART largo mensual por disco, programado y espaciado. Para un disco reutilizado con zonas excluidas (Toshiba), repetir de vez en cuando la prueba de escritura por partición.
