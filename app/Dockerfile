FROM python:3.12-alpine
# hdparm, util-linux (blkid, nsenter), e2fsprogs-extra (badblocks) y coreutils (dd con
# iflag=direct) solo los usa la pieza vigilante (vigilancia.py, pruebas.py).
RUN apk add --no-cache smartmontools hdparm util-linux e2fsprogs-extra coreutils
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY server.py vigilancia.py pruebas.py panel.py ./
COPY static ./static
COPY static-vigilancia ./static-vigilancia
EXPOSE 3000
# Root solo dentro del contenedor y sin capacidades salvo SYS_RAWIO (lo pide smartctl);
# ver docker-compose.yml: sistema de archivos de solo lectura y discos solo para leer.
CMD ["python3", "/app/server.py"]
