"""
Microservicio CUENTAS — dueño de clientes, cuentas y movimientos (PostgreSQL) con caché de saldos (Redis).

  GET  /clientes                           lista de clientes de la demo
  GET  /clientes/{id}/cuentas              cuentas y saldos de un cliente (caché Redis 30 s)
  GET  /cuentas/{numero}/movimientos       últimos movimientos
  POST /interno/transferir                 débito y crédito atómicos (solo lo llama transferencias)
"""
import json
import random
from decimal import Decimal

import psycopg
from fastapi import HTTPException
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

import comun
from comun import POD, cache

pool = ConnectionPool(comun.PG_DSN, min_size=1, max_size=5, open=False, kwargs={"autocommit": True})

ESQUEMA = """
CREATE TABLE IF NOT EXISTS clientes (
    id        INTEGER PRIMARY KEY,
    nombre    VARCHAR(80) NOT NULL,
    documento VARCHAR(12) NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS cuentas (
    numero     VARCHAR(20) PRIMARY KEY,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    tipo       VARCHAR(10) NOT NULL,
    moneda     CHAR(3)     NOT NULL DEFAULT 'PEN',
    saldo      NUMERIC(14,2) NOT NULL CHECK (saldo >= 0)
);
CREATE TABLE IF NOT EXISTS movimientos (
    id               BIGSERIAL PRIMARY KEY,
    numero           VARCHAR(20) NOT NULL REFERENCES cuentas(numero),
    tipo             VARCHAR(6)  NOT NULL CHECK (tipo IN ('CARGO','ABONO')),
    monto            NUMERIC(14,2) NOT NULL CHECK (monto > 0),
    saldo_resultante NUMERIC(14,2) NOT NULL,
    descripcion      VARCHAR(120),
    referencia       VARCHAR(40),
    atendido_por     VARCHAR(80),
    creado_en        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_mov_numero ON movimientos(numero, id DESC);
"""

NOMBRES = ["Lucía", "Mateo", "Valeria", "Santiago", "Camila", "Diego", "Sofía", "Andrés", "Daniela", "Joaquín",
           "Fernanda", "Gabriel", "Mariana", "Rodrigo", "Ximena", "Sebastián", "Renata", "Adrián", "Antonella", "Bruno"]
APELLIDOS = ["Quispe", "Flores", "Rojas", "Huamán", "Mendoza", "Torres", "Vargas", "Castillo", "Ramos", "Chávez",
             "Paredes", "Salazar", "Gutiérrez", "Ccori", "Espinoza", "Cárdenas", "Rivera", "Mamani", "Ortiz", "Navarro"]
N_CLIENTES = 40


def numero_cuenta(cliente: int, n: int) -> str:
    """191-000CCCC-N : formato fijo para que la prueba de carga pueda construir números válidos."""
    return f"191000{cliente:04d}{n}"


def inicializar():
    """Crea el esquema y los datos de demo una sola vez (bloqueo consultivo: varias réplicas arrancan a la vez)."""
    with pool.connection() as c:
        c.execute("SELECT pg_advisory_lock(19100)")
        try:
            c.execute(ESQUEMA)
            (hay,) = c.execute("SELECT count(*) FROM clientes").fetchone()
            if hay == 0:
                r = random.Random(2026)
                with c.transaction():
                    for i in range(1, N_CLIENTES + 1):
                        nombre = f"{NOMBRES[(i - 1) % 20]} {APELLIDOS[(i * 7) % 20]} {APELLIDOS[(i * 3 + 5) % 20]}"
                        c.execute("INSERT INTO clientes VALUES (%s,%s,%s)", (i, nombre, f"{70000000 + i * 1373}"))
                        for n, tipo in ((1, "AHORROS"), (2, "CORRIENTE")):
                            saldo = Decimal(r.randrange(80_000, 2_500_000)) / 100
                            c.execute("INSERT INTO cuentas VALUES (%s,%s,%s,'PEN',%s)",
                                      (numero_cuenta(i, n), i, tipo, saldo))
                            c.execute("INSERT INTO movimientos (numero,tipo,monto,saldo_resultante,descripcion,referencia,atendido_por)"
                                      " VALUES (%s,'ABONO',%s,%s,'Apertura de cuenta','APERTURA',%s)",
                                      (numero_cuenta(i, n), saldo, saldo, POD))
        finally:
            c.execute("SELECT pg_advisory_unlock(19100)")


def comprobar_listo():
    try:
        with pool.connection(timeout=2) as c:
            c.execute("SELECT 1")
        pg = True
    except Exception:
        pg = False
    rd = comun.redis_ok()
    return pg, {"postgresql": "ok" if pg else "caido", "redis": "ok" if rd else "caido"}


app = comun.crear_app("cuentas", comprobar_listo)


@app.on_event("startup")
def arrancar():
    pool.open(wait=False)
    for _ in range(60):
        try:
            inicializar()
            return
        except psycopg.Error:
            import time
            time.sleep(2)


def _invalidar(cliente_ids):
    try:
        cache().delete(*[f"cuentas:cliente:{i}" for i in cliente_ids])
    except Exception:
        pass


@app.get("/clientes")
def clientes():
    with pool.connection() as c:
        filas = c.execute("SELECT id, nombre FROM clientes ORDER BY id").fetchall()
    return {"atendido_por": POD, "clientes": [{"id": f[0], "nombre": f[1]} for f in filas]}


@app.get("/clientes/{cliente_id}/cuentas")
def cuentas_de_cliente(cliente_id: int):
    clave = f"cuentas:cliente:{cliente_id}"
    try:
        enc = cache().get(clave)
        if enc:
            return {**json.loads(enc), "fuente": "redis", "atendido_por": POD}
    except Exception:
        pass
    with pool.connection() as c:
        cli = c.execute("SELECT nombre FROM clientes WHERE id=%s", (cliente_id,)).fetchone()
        if not cli:
            raise HTTPException(404, "Cliente no existe")
        filas = c.execute("SELECT numero, tipo, moneda, saldo FROM cuentas WHERE cliente_id=%s ORDER BY numero",
                          (cliente_id,)).fetchall()
    datos = {"cliente": {"id": cliente_id, "nombre": cli[0]},
             "cuentas": [{"numero": f[0], "tipo": f[1], "moneda": f[2], "saldo": float(f[3])} for f in filas]}
    try:
        cache().setex(clave, 30, json.dumps(datos))
    except Exception:
        pass
    return {**datos, "fuente": "postgresql", "atendido_por": POD}


@app.get("/cuentas/{numero}/movimientos")
def movimientos(numero: str, limite: int = 15):
    limite = max(1, min(limite, 100))
    with pool.connection() as c:
        filas = c.execute(
            "SELECT tipo, monto, saldo_resultante, descripcion, referencia, atendido_por, creado_en "
            "FROM movimientos WHERE numero=%s ORDER BY id DESC LIMIT %s", (numero, limite)).fetchall()
    return {"numero": numero, "atendido_por": POD, "movimientos": [
        {"tipo": f[0], "monto": float(f[1]), "saldo": float(f[2]), "descripcion": f[3], "referencia": f[4],
         "atendido_por": f[5], "fecha": f[6].isoformat()} for f in filas]}


class OrdenTransferencia(BaseModel):
    origen: str = Field(..., pattern=r"^\d{10,20}$")
    destino: str = Field(..., pattern=r"^\d{10,20}$")
    monto: Decimal = Field(..., gt=0, max_digits=12, decimal_places=2)
    referencia: str = Field(..., max_length=40)
    descripcion: str = Field("Transferencia", max_length=120)


@app.post("/interno/transferir")
def transferir(o: OrdenTransferencia):
    if o.origen == o.destino:
        raise HTTPException(400, "Origen y destino son la misma cuenta")
    with pool.connection() as c:
        with c.transaction():
            # Bloqueo en orden fijo para evitar interbloqueos entre transferencias cruzadas
            filas = c.execute("SELECT numero, saldo, cliente_id FROM cuentas WHERE numero = ANY(%s) "
                              "ORDER BY numero FOR UPDATE", ([o.origen, o.destino],)).fetchall()
            por_num = {f[0]: f for f in filas}
            if o.origen not in por_num or o.destino not in por_num:
                raise HTTPException(404, "Cuenta inexistente")
            if por_num[o.origen][1] < o.monto:
                raise HTTPException(409, "Saldo insuficiente")
            (s_or,) = c.execute("UPDATE cuentas SET saldo = saldo - %s WHERE numero=%s RETURNING saldo",
                                (o.monto, o.origen)).fetchone()
            (s_de,) = c.execute("UPDATE cuentas SET saldo = saldo + %s WHERE numero=%s RETURNING saldo",
                                (o.monto, o.destino)).fetchone()
            ins = ("INSERT INTO movimientos (numero,tipo,monto,saldo_resultante,descripcion,referencia,atendido_por) "
                   "VALUES (%s,%s,%s,%s,%s,%s,%s)")
            c.execute(ins, (o.origen, "CARGO", o.monto, s_or, f"{o.descripcion} a {o.destino}", o.referencia, POD))
            c.execute(ins, (o.destino, "ABONO", o.monto, s_de, f"{o.descripcion} de {o.origen}", o.referencia, POD))
    _invalidar({por_num[o.origen][2], por_num[o.destino][2]})
    return {"saldo_origen": float(s_or), "saldo_destino": float(s_de), "atendido_por": POD}
