"""
Microservicio ANTIFRAUDE — califica el riesgo de cada transferencia (0-100).

  POST /evaluar   {origen, destino, monto}  ->  {puntaje, decision: APROBAR|OBSERVAR|RECHAZAR, motivos}

Reglas: monto alto, velocidad (transferencias de la misma cuenta en 60 s, contador en Redis) y un
"modelo de riesgo" que hace cálculo intensivo en CPU (hash encadenado). Ese cálculo es lo que hace
subir la CPU bajo carga y dispara el autoescalado (HPA) de este servicio.
"""
import hashlib
import os
from decimal import Decimal

from prometheus_client import Counter
from pydantic import BaseModel, Field

import comun
from comun import POD, cache

ITERACIONES_MODELO = int(os.getenv("ITERACIONES_MODELO", "12000"))
DECISIONES = Counter("antifraude_decisiones_total", "Decisiones del motor antifraude", ["decision"])

app = comun.crear_app("antifraude", lambda: (True, {"redis": "ok" if comun.redis_ok() else "caido (modo degradado)"}))


class Solicitud(BaseModel):
    origen: str = Field(..., pattern=r"^\d{10,20}$")
    destino: str = Field(..., pattern=r"^\d{10,20}$")
    monto: Decimal = Field(..., gt=0)


def modelo_riesgo(origen: str, destino: str, monto: Decimal) -> int:
    """Simula la inferencia de un modelo (CPU intensivo) y devuelve un ajuste de 0 a 10 puntos."""
    h = f"{origen}|{destino}|{monto}".encode()
    for _ in range(ITERACIONES_MODELO):
        h = hashlib.sha256(h).digest()
    return h[0] % 11


@app.post("/evaluar")
def evaluar(s: Solicitud):
    puntaje, motivos = 0, []
    if s.monto > 10000:
        puntaje += 85
        motivos.append("monto muy alto (> S/ 10 000)")
    elif s.monto > 5000:
        puntaje += 50
        motivos.append("monto alto (> S/ 5 000)")
    try:
        clave = f"vel:{s.origen}"
        n = cache().incr(clave)
        if n == 1:
            cache().expire(clave, 60)
        if n > 5:
            puntaje += 40
            motivos.append(f"{n} transferencias en 60 s")
    except Exception:
        motivos.append("sin Redis: regla de velocidad omitida")
    puntaje = min(100, puntaje + modelo_riesgo(s.origen, s.destino, s.monto))
    decision = "RECHAZAR" if puntaje >= 80 else ("OBSERVAR" if puntaje >= 50 else "APROBAR")
    DECISIONES.labels(decision).inc()
    return {"puntaje": puntaje, "decision": decision, "motivos": motivos, "atendido_por": POD}
