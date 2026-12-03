FROM python:3.12-alpine
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY server.py ./
COPY static ./static
USER 1000:1000
EXPOSE 3000
CMD ["python3", "/app/server.py"]
