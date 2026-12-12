"""
Piezas compartidas por los microservicios del Banco Andino Digital (caso ficticio):
métricas Prometheus, conexión a PostgreSQL con pool, Redis, sondas de salud y cabecera X-Pod.
Cada servicio importa este módulo y declara sus propias rutas.
"""
import os
import socket
import time

import redis
from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

SERVICIO = os.getenv("SERVICIO", "desconocido")
POD = os.getenv("POD_NAME", socket.gethostname())
NODO = os.getenv("NODE_NAME", "-")

PETICIONES = Counter("http_peticiones_total", "Peticiones HTTP atendidas", ["servicio", "metodo", "ruta", "codigo"])
LATENCIA = Histogram(
    "http_latencia_segundos", "Latencia de las peticiones HTTP", ["servicio", "ruta"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)

PG_DSN = (
    f"host={os.getenv('PG_HOST', 'postgres.datos.svc.cluster.local')} "
    f"port={os.getenv('PG_PORT', '5432')} dbname={os.getenv('PG_DB', 'banco')} "
    f"user={os.getenv('PG_USER', 'banco')} password={os.getenv('PG_PASSWORD', 'cambiar-esta-clave')} "
    "connect_timeout=3 application_name=" + SERVICIO
)

_cache = None


def cache():
    """Cliente Redis perezoso (la caché es opcional: si falla, se sigue sin ella)."""
    global _cache
    if _cache is None:
        _cache = redis.Redis(host=os.getenv("REDIS_HOST", "redis.datos.svc.cluster.local"), port=int(os.getenv("REDIS_PORT", "6379")),
                             socket_timeout=1, socket_connect_timeout=1, decode_responses=True)
    return _cache


def crear_app(titulo: str, comprobar_listo) -> FastAPI:
    """Crea la app con middleware de métricas, cabeceras de trazabilidad y sondas estándar.
    comprobar_listo() debe devolver (ok: bool, detalle: dict)."""
    app = FastAPI(title=titulo, version="2.0.0")

    @app.middleware("http")
    async def medir(request: Request, call_next):
        inicio = time.perf_counter()
        try:
            resp = await call_next(request)
            codigo = resp.status_code
        except Exception:
            PETICIONES.labels(SERVICIO, request.method, "error", "500").inc()
            raise
        ruta = getattr(request.scope.get("route"), "path", "no_encontrada")
        if ruta not in ("/metrics", "/health/live", "/health/ready"):
            LATENCIA.labels(SERVICIO, ruta).observe(time.perf_counter() - inicio)
            PETICIONES.labels(SERVICIO, request.method, ruta, str(codigo)).inc()
        resp.headers["X-Pod"] = POD
        resp.headers["X-Servicio"] = SERVICIO
        resp.headers["X-Nodo"] = NODO
        return resp

    @app.get("/health/live")
    def vivo():
        return {"servicio": SERVICIO, "pod": POD, "estado": "vivo"}

    @app.get("/health/ready")
    def listo(response: Response):
        ok, detalle = comprobar_listo()
        if not ok:
            response.status_code = 503
        return {"servicio": SERVICIO, "pod": POD, "nodo": NODO, "listo": ok, **detalle}

    @app.get("/metrics")
    def metricas():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


def redis_ok() -> bool:
    try:
        return bool(cache().ping())
    except redis.RedisError:
        return False
