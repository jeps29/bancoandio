#!/usr/bin/env python3
"""
Genera el lote de datos empresariales del caso "Banco Andino Digital" (ficticio):

  core_transacciones.csv      -> registros del core bancario (fuente de verdad interna)
  pasarela_liquidaciones.csv  -> archivo de liquidación de la pasarela/procesador de pagos

Se inyectan discrepancias controladas para que el job de conciliación las detecte:
  ~0.50 %  transacciones del core que NO llegan a la pasarela
  ~0.30 %  diferencias de monto
  ~0.10 %  liquidaciones duplicadas en la pasarela
  ~0.20 %  liquidaciones sin transacción en el core
Además se simula un pico transaccional (quincena / Cyber) para medir TPS pico.

Uso:  python3 generar_dataset.py --filas 1000000 --salida .
La semilla es fija: el mismo comando produce siempre el mismo dataset (reproducible).
"""
import argparse
import csv
import os
import random
from datetime import datetime, timedelta

CANALES = [("APP", 0.46), ("WEB", 0.18), ("POS", 0.20), ("ATM", 0.11), ("AGENCIA", 0.05)]
TIPOS = [("PAGO", 0.40), ("TRANSFERENCIA", 0.30), ("RETIRO", 0.18), ("DEPOSITO", 0.12)]
REGIONES = ["LIMA", "AREQUIPA", "LA LIBERTAD", "PIURA", "CUSCO", "JUNIN", "LAMBAYEQUE", "ICA"]


def elegir(opciones, r):
    x, acum = r.random(), 0.0
    for valor, peso in opciones:
        acum += peso
        if x <= acum:
            return valor
    return opciones[-1][0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--filas", type=int, default=1_000_000)
    ap.add_argument("--dias", type=int, default=7)
    ap.add_argument("--salida", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--semilla", type=int, default=2026)
    a = ap.parse_args()

    r = random.Random(a.semilla)
    inicio = datetime(2026, 11, 9, 0, 0, 0)
    segundos_totales = a.dias * 86400
    cuentas = [f"{1000000000 + i}" for i in range(60_000)]

    ruta_core = os.path.join(a.salida, "core_transacciones.csv")
    ruta_pas = os.path.join(a.salida, "pasarela_liquidaciones.csv")
    stats = dict(core=0, pasarela=0, faltantes=0, dif_monto=0, duplicados=0, huerfanas=0)

    with open(ruta_core, "w", newline="") as fc, open(ruta_pas, "w", newline="") as fp:
        wc, wp = csv.writer(fc), csv.writer(fp)
        wc.writerow(["id_tx", "fecha_hora", "cuenta", "tipo", "canal", "region", "moneda", "monto", "estado"])
        wp.writerow(["id_tx", "fecha_liquidacion", "monto_liquidado", "moneda", "comision", "estado_liquidacion"])

        for i in range(a.filas):
            # Distribución horaria realista: más tráfico 9-13 h y 18-22 h; el día 6 (sábado 14/11) hay pico.
            while True:
                s = r.randrange(segundos_totales)
                h = (s // 3600) % 24
                peso = 0.15 if h < 6 else (1.0 if 9 <= h <= 13 or 18 <= h <= 22 else 0.6)
                if s // 86400 == 5 and 19 <= h <= 21:
                    peso = 3.0  # campaña "Cyber" -> pico transaccional
                if r.random() * 3.0 <= peso:
                    break
            ts = inicio + timedelta(seconds=s, milliseconds=r.randrange(1000))
            canal, tipo = elegir(CANALES, r), elegir(TIPOS, r)
            moneda = "USD" if r.random() < 0.08 else "PEN"
            monto = round(min(r.lognormvariate(4.3, 1.1), 45_000.0), 2)
            if moneda == "USD":
                monto = round(monto / 3.75, 2)
            estado = "RECHAZADA" if r.random() < 0.015 else "APROBADA"
            id_tx = f"TX{i:010d}"
            wc.writerow([id_tx, ts.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], r.choice(cuentas), tipo,
                         canal, r.choice(REGIONES), moneda, f"{monto:.2f}", estado])
            stats["core"] += 1

            if estado == "RECHAZADA":
                continue  # las rechazadas no se liquidan
            x = r.random()
            if x < 0.005:
                stats["faltantes"] += 1
                continue
            monto_liq = monto
            if x < 0.008:
                monto_liq = round(monto + r.choice([-1, 1]) * max(0.01, round(monto * r.uniform(0.001, 0.05), 2)), 2)
                stats["dif_monto"] += 1
            comision = round(monto_liq * (0.0035 if canal in ("POS", "WEB") else 0.0), 2)
            fila = [id_tx, (ts + timedelta(hours=r.randint(2, 30))).strftime("%Y-%m-%d"),
                    f"{monto_liq:.2f}", moneda, f"{comision:.2f}", "LIQUIDADA"]
            wp.writerow(fila)
            stats["pasarela"] += 1
            if r.random() < 0.001:
                wp.writerow(fila)
                stats["duplicados"] += 1
                stats["pasarela"] += 1

        # Patrón sospechoso: cuentas "mula" con ráfagas de retiros en ATM (>= 5 en 10 minutos)
        n = a.filas
        for k in range(max(5, a.filas // 40_000)):
            cuenta = r.choice(cuentas)
            base = inicio + timedelta(seconds=r.randrange(segundos_totales - 3600))
            for _ in range(r.randint(5, 8)):
                base += timedelta(seconds=r.randint(20, 110))
                id_tx = f"TX{n:010d}"
                n += 1
                monto = round(r.choice([200, 300, 400, 500]) * 1.0, 2)
                wc.writerow([id_tx, base.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], cuenta, "RETIRO", "ATM",
                             r.choice(REGIONES), "PEN", f"{monto:.2f}", "APROBADA"])
                wp.writerow([id_tx, (base + timedelta(hours=3)).strftime("%Y-%m-%d"), f"{monto:.2f}",
                             "PEN", "0.00", "LIQUIDADA"])
                stats["core"] += 1
                stats["pasarela"] += 1
            stats["mulas"] = stats.get("mulas", 0) + 1

        # Liquidaciones "huérfanas": la pasarela reporta operaciones que el core no tiene
        for j in range(int(a.filas * 0.002)):
            wp.writerow([f"TXEXT{j:08d}", (inicio + timedelta(days=r.randrange(a.dias))).strftime("%Y-%m-%d"),
                         f"{round(r.lognormvariate(4.3, 1.1), 2):.2f}", "PEN", "0.00", "LIQUIDADA"])
            stats["huerfanas"] += 1
            stats["pasarela"] += 1

    print("Dataset generado:")
    for k, v in stats.items():
        print(f"  {k:<11} {v:>10,}")
    for ruta in (ruta_core, ruta_pas):
        print(f"  {os.path.basename(ruta)}: {os.path.getsize(ruta) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
