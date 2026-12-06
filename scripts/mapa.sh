#!/bin/bash
# Mapa de superficie de un disco: SOLO LECTURA. No escribe nada en el disco.
# Lee el disco entero por tramos de 10 GiB y, en cada tramo, apunta la velocidad,
# los errores de lectura y los contadores SMART. La app Discos (página «Mapa») lo pinta.
#
# Uso (en la Pi, como root):  mapa.sh <disco> <nombre> [desde_MB]
#   <disco>   mejor por id: /dev/disk/by-id/ata-MODELO_SERIE
#   <nombre>  nombre corto del mapa, p. ej. toshiba  →  ~/mapas/toshiba.csv
#   desde_MB  para reanudar un mapa a medias
# Como servicio (sigue aunque se cierre la sesión):
#   sudo systemd-run --unit=mapa-<nombre> bash /home/umbrel/mapa.sh <disco> <nombre>
set -u
DEV=${1:?Falta el disco}; NOMBRE=${2:?Falta el nombre}
DIR=/home/umbrel/mapas
OUT=$DIR/$NOMBRE.csv
TRAMO_MB=10240
TEMP_PARA=55; TEMP_SIGUE=45

[ -b "$DEV" ] || { echo "No existe el disco $DEV" >&2; exit 1; }
grep -q "^$(readlink -f "$DEV")" /proc/mounts && { echo "El disco está montado: no se analiza" >&2; exit 1; }
mkdir -p "$DIR"

smart() { smartctl -A "$DEV" | awk '$1==5{r=$10} $1==197{p=$10} $1==198{u=$10} $1==194{t=$10} END{print r","p","u","t}'; }

TOTAL_MB=$(( $(blockdev --getsize64 "$DEV") / 1048576 ))
INICIO_MB=${3:-0}
if [ ! -f "$OUT" ]; then
  echo "tramo,desde_GB,hasta_GB,segundos,MB_s,errores_lectura,reasignados,pendientes,incorregibles,temp_C" > "$OUT"
  modelo=$(smartctl -i "$DEV" | awk -F': *' '/Device Model|Model Number/{print $2; exit}')
  printf '{"disco": "%s", "total_GB": %s, "reasignados_inicio": %s}\n' \
    "${modelo:-$NOMBRE}" "$(awk -v m=$TOTAL_MB 'BEGIN{printf "%.2f", m/1024}')" \
    "$(smart | cut -d, -f1 | grep . || echo null)" > "$DIR/$NOMBRE.json"
fi

n=$(( INICIO_MB / TRAMO_MB ))
for (( mb=INICIO_MB; mb<TOTAL_MB; mb+=TRAMO_MB )); do
  while :; do
    t=$(smart | cut -d, -f4)
    [ -n "$t" ] && [ "$t" -ge "$TEMP_PARA" ] || break
    echo "$(date '+%F %T') pausa por temperatura: ${t} °C" >&2
    until [ "$(smart | cut -d, -f4)" -lt "$TEMP_SIGUE" ]; do sleep 120; done
  done
  cuenta=$TRAMO_MB; [ $((mb+cuenta)) -gt $TOTAL_MB ] && cuenta=$((TOTAL_MB-mb))
  t0=$(date +%s.%N)
  errs=$(dd if="$DEV" of=/dev/null bs=1M skip=$mb count=$cuenta iflag=direct conv=noerror 2>&1 | grep -ci 'error')
  t1=$(date +%s.%N)
  seg=$(awk -v a=$t0 -v b=$t1 'BEGIN{printf "%.0f", b-a}')
  vel=$(awk -v m=$cuenta -v s=$seg 'BEGIN{printf "%.1f", (s>0)?m/s:0}')
  echo "$n,$((mb/1024)),$(((mb+cuenta)/1024)),$seg,$vel,$errs,$(smart)" >> "$OUT"
  n=$((n+1))
done
echo "$(date '+%F %T') mapa terminado" >&2
