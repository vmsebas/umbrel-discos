#!/bin/sh
# Se ejecuta EN LA PI (Umbrel), con sudo. Copia la clave de cifrado de la MailFlow oficial a
# MailFlow Vitor, sin mostrarla, para poder restaurar en Vitor una copia de la oficial.
# Solo LEE la app oficial: no la para ni la cambia. Después reinicia MailFlow Vitor.
set -eu
DEST="${UMBREL_ROOT:-/home/umbrel/umbrel}/app-data/vmsebas-mailflow/data/clave"
[ -d "$DEST" ] || { echo "No encuentro $DEST: instala antes MailFlow Vitor."; exit 1; }
KEY="$(docker exec mailflow_backend_1 printenv ENCRYPTION_KEY)"
[ "${#KEY}" -eq 64 ] || { echo "No he podido leer la clave de la MailFlow oficial (¿está encendida?)."; exit 1; }
umask 077
printf '%s' "$KEY" > "$DEST/encryption.key"
chown 1000:1000 "$DEST/encryption.key"
KEY=""
echo "Clave copiada. Reiniciando MailFlow Vitor..."
docker restart vmsebas-mailflow_backend_1 >/dev/null
echo "Hecho."
