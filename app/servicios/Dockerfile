# Una imagen por microservicio a partir del mismo Dockerfile:
#   docker build --build-arg SERVICIO=cuentas        -t banco/cuentas:2.0        app/servicios
#   docker build --build-arg SERVICIO=transferencias -t banco/transferencias:2.0 app/servicios
#   docker build --build-arg SERVICIO=antifraude     -t banco/antifraude:2.0     app/servicios
FROM python:3.12-slim AS dependencias
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
ARG SERVICIO
LABEL org.opencontainers.image.title="banco-${SERVICIO}" \
      org.opencontainers.image.description="Microservicio ${SERVICIO} - Proyecto Final Servicios Cloud"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SERVICIO=${SERVICIO}
COPY --from=dependencias /install /usr/local
RUN useradd --uid 10001 --no-create-home app
WORKDIR /app
COPY comun.py .
COPY ${SERVICIO}.py main.py
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2)" || exit 1
# 1 proceso por contenedor: la escala la da Kubernetes (réplicas + HPA), no el número de workers
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
