"""
Microservicio TRANSFERENCIAS — orquesta una transferencia entre cuentas:

  1. pide la calificación de riesgo a ANTIFRAUDE
  2. si se aprueba, ordena el movimiento atómico a CUENTAS
  3. registra el resultado en su propia tabla y devuelve la RUTA (qué pod de cada servicio participó)

  POST /transferencias                {origen, destino, monto, descripcion}
  GET  /transferencias?cuenta=...     últimas transferencias de una cuenta

Patrones: reintento con espera ante fallos de conexión y "fail-safe": sin antifraude no se transfiere.
"""
import os
import time
import uuid
from decimal import Decimal

import httpx
import psycopg
from psycopg.types.json import Jsonb
from fastapi import HTTPException
from prometheus_client import Counter
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

import comun
from comun import POD

URL_CUENTAS = os.getenv("URL_CUENTAS", "http://cuentas.app.svc.cluster.local:8000")
URL_ANTIFRAUDE = os.getenv("URL_ANTIFRAUDE", "http://antifraude.app.svc.cluster.local:8000")
RESULTADOS = Counter("transferencias_total", "Transferencias procesadas por resultado", ["estado"])

pool = ConnectionPool(comun.PG_DSN, min_size=1, max_size=5, open=False, kwargs={"autocommit": True})
# Sin keep-alive: cada llamada abre conexión nueva y kube-proxy la reparte entre TODAS las réplicas.
http = httpx.Client(timeout=httpx.Timeout(4.0, connect=1.5), limits=httpx.Limits(max_keepalive_connections=0))

ESQUEMA = """
CREATE TABLE IF NOT EXISTS transferencias (
    id            UUID PRIMARY KEY,
    origen        VARCHAR(20) NOT NULL,
    destino       VARCHAR(20) NOT NULL,
    monto         NUMERIC(14,2) NOT NULL,
    estado        VARCHAR(12) NOT NULL,
    puntaje       INTEGER,
    motivo        VARCHAR(200),
    ruta          JSONB,
    creado_en     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tr_origen ON transferencias(origen, creado_en DESC);
"""


def comprobar_listo():
    try:
        with pool.connection(timeout=2) as c:
            c.execute("SELECT 1")
        return True, {"postgresql": "ok"}
    except Exception:
        return False, {"postgresql": "caido"}


app = comun.crear_app("transferencias", comprobar_listo)


@app.on_event("startup")
def arrancar():
    pool.open(wait=False)
    for _ in range(60):
        try:
            with pool.connection() as c:
                c.execute("SELECT pg_advisory_lock(19101)")
                try:
                    c.execute(ESQUEMA)
                finally:
                    c.execute("SELECT pg_advisory_unlock(19101)")
            return
        except psycopg.Error:
            time.sleep(2)


def llamar(metodo: str, url: str, **kw) -> httpx.Response:
    """Reintento simple: 3 intentos con espera creciente solo ante errores de conexión (pod caído/reiniciando)."""
    for intento in range(3):
        try:
            return http.request(metodo, url, **kw)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError):
            if intento == 2:
                raise
            time.sleep(0.2 * (intento + 1))


class Solicitud(BaseModel):
    origen: str = Field(..., pattern=r"^\d{10,20}$")
    destino: str = Field(..., pattern=r"^\d{10,20}$")
    monto: Decimal = Field(..., gt=0, max_digits=12, decimal_places=2)
    descripcion: str = Field("Transferencia", max_length=80)


def registrar(tid, s: Solicitud, estado, puntaje, motivo, ruta):
    RESULTADOS.labels(estado).inc()
    try:
        with pool.connection() as c:
            c.execute("INSERT INTO transferencias (id,origen,destino,monto,estado,puntaje,motivo,ruta) "
                      "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                      (tid, s.origen, s.destino, s.monto, estado, puntaje, motivo[:200], Jsonb(ruta)))
    except psycopg.Error:
        pass


@app.post("/transferencias", status_code=201)
def crear(s: Solicitud):
    tid = uuid.uuid4()
    ruta = {"transferencias": POD}
    # 1) Antifraude
    try:
        r = llamar("POST", f"{URL_ANTIFRAUDE}/evaluar",
                   json={"origen": s.origen, "destino": s.destino, "monto": str(s.monto)})
        r.raise_for_status()
    except httpx.HTTPError:
        RESULTADOS.labels("ERROR").inc()
        raise HTTPException(503, "Antifraude no disponible: por seguridad no se procesa la transferencia")
    af = r.json()
    ruta["antifraude"] = af.get("atendido_por")
    if af["decision"] == "RECHAZAR":
        motivo = "Rechazada por antifraude: " + ", ".join(af["motivos"])
        registrar(tid, s, "RECHAZADA", af["puntaje"], motivo, ruta)
        return {"id": str(tid), "estado": "RECHAZADA", "puntaje": af["puntaje"], "motivo": motivo, "ruta": ruta}
    # 2) Movimiento atómico en cuentas
    try:
        r = llamar("POST", f"{URL_CUENTAS}/interno/transferir",
                   json={"origen": s.origen, "destino": s.destino, "monto": str(s.monto),
                         "referencia": str(tid)[:8].upper(), "descripcion": s.descripcion})
    except httpx.HTTPError:
        RESULTADOS.labels("ERROR").inc()
        raise HTTPException(503, "Servicio de cuentas no disponible")
    ruta["cuentas"] = r.headers.get("X-Pod")
    if r.status_code in (400, 404, 409):
        motivo = r.json().get("detail", "Rechazada")
        registrar(tid, s, "RECHAZADA", af["puntaje"], motivo, ruta)
        return {"id": str(tid), "estado": "RECHAZADA", "puntaje": af["puntaje"], "motivo": motivo, "ruta": ruta}
    if r.status_code >= 300:
        RESULTADOS.labels("ERROR").inc()
        raise HTTPException(502, f"Cuentas respondió {r.status_code}")
    estado = "OBSERVADA" if af["decision"] == "OBSERVAR" else "APROBADA"
    motivo = ", ".join(af["motivos"]) if af["motivos"] else "Sin observaciones"
    registrar(tid, s, estado, af["puntaje"], motivo, ruta)
    return {"id": str(tid), "estado": estado, "puntaje": af["puntaje"], "motivo": motivo,
            "saldo_origen": r.json()["saldo_origen"], "ruta": ruta}


@app.get("/transferencias")
def listar(cuenta: str, limite: int = 10):
    limite = max(1, min(limite, 50))
    with pool.connection() as c:
        filas = c.execute("SELECT id, origen, destino, monto, estado, puntaje, motivo, creado_en FROM transferencias "
                          "WHERE origen=%s OR destino=%s ORDER BY creado_en DESC LIMIT %s",
                          (cuenta, cuenta, limite)).fetchall()
    return {"atendido_por": POD, "transferencias": [
        {"id": str(f[0]), "origen": f[1], "destino": f[2], "monto": float(f[3]), "estado": f[4],
         "puntaje": f[5], "motivo": f[6], "fecha": f[7].isoformat()} for f in filas]}
