"""
Pipeline analítico in-memory — Conciliación masiva de transacciones (Banco Andino Digital, ficticio).

Etapas (cada una genera stages/tareas visibles en el DAG de la Spark UI):
  1. Ingesta de core_transacciones.csv y pasarela_liquidaciones.csv con esquema explícito.
  2. Normalización a PEN y CACHÉ en memoria del core (pestaña "Storage" de la UI).
  3. Detección de duplicados en la pasarela (groupBy + count).
  4. Conciliación por full outer join -> CONCILIADO / DIFERENCIA_MONTO / FALTANTE_EN_PASARELA /
     NO_REGISTRADO_EN_CORE / DUPLICADO_PASARELA.
  5. Indicadores: volumen por día y canal, TPS pico (ventana de 1 s), percentil 99 de montos,
     alertas de posible fraude (>= 5 retiros de una cuenta en 10 minutos).
  6. Escritura: Parquet particionado por fecha + resúmenes CSV/JSON + plan físico (explain).

Ejecución en el clúster (la hace scripts/03-spark.ps1 desde el pod master):
  /opt/spark/bin/spark-submit --master spark://spark-master-0.spark-master.analitica.svc.cluster.local:7077 \
      /opt/jobs/conciliacion.py --entrada s3a://datalake/entrada --salida s3a://datalake/salida --local /tmp/salida
Ejecución local para pruebas:  spark-submit --master local[4] conciliacion.py --entrada ./datos --salida ./salida
"""
import argparse
import json
import os
import time

from pyspark import StorageLevel
from pyspark.sql import SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql.types import DecimalType, StringType, StructField, StructType, TimestampType, DateType

ESQUEMA_CORE = StructType([
    StructField("id_tx", StringType(), False),
    StructField("fecha_hora", TimestampType(), False),
    StructField("cuenta", StringType(), False),
    StructField("tipo", StringType(), False),
    StructField("canal", StringType(), False),
    StructField("region", StringType(), False),
    StructField("moneda", StringType(), False),
    StructField("monto", DecimalType(14, 2), False),
    StructField("estado", StringType(), False),
])
ESQUEMA_PASARELA = StructType([
    StructField("id_tx", StringType(), False),
    StructField("fecha_liquidacion", DateType(), False),
    StructField("monto_liquidado", DecimalType(14, 2), False),
    StructField("moneda", StringType(), False),
    StructField("comision", DecimalType(14, 2), False),
    StructField("estado_liquidacion", StringType(), False),
])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--entrada", default="s3a://datalake/entrada", help="carpeta con los CSV (s3a:// o local)")
    ap.add_argument("--salida", default="s3a://datalake/salida", help="destino de Parquet/CSV (s3a:// o local)")
    ap.add_argument("--local", default=None, help="carpeta local del driver para resumen.json y plan_fisico.txt")
    ap.add_argument("--tipo-cambio", type=float, default=3.75, help="PEN por USD")
    ap.add_argument("--pausa", type=int, default=int(os.getenv("PAUSA_SEGUNDOS", "0")),
                    help="segundos de espera al final para revisar la UI en :4040")
    a = ap.parse_args()

    spark = (SparkSession.builder.appName("conciliacion-transacciones-banco-andino")
             .config("spark.sql.shuffle.partitions", "8")
             .config("spark.sql.session.timeZone", "America/Lima")
             .getOrCreate())
    sc = spark.sparkContext
    sc.setLogLevel("WARN")
    t0 = time.time()
    tiempos = {}

    # ---------- 1. Ingesta ----------
    sc.setJobGroup("1-ingesta", "Lectura de CSV con esquema explícito")
    core = (spark.read.option("header", True).option("timestampFormat", "yyyy-MM-dd HH:mm:ss.SSS")
            .schema(ESQUEMA_CORE).csv(f"{a.entrada}/core_transacciones.csv"))
    pas = (spark.read.option("header", True).option("dateFormat", "yyyy-MM-dd")
           .schema(ESQUEMA_PASARELA).csv(f"{a.entrada}/pasarela_liquidaciones.csv"))

    # ---------- 2. Normalización + caché in-memory ----------
    sc.setJobGroup("2-normalizacion", "Conversión a PEN y caché en memoria")
    tc = F.lit(a.tipo_cambio).cast(DecimalType(10, 4))
    core = (core
            .withColumn("monto_pen", F.when(F.col("moneda") == "USD", F.col("monto") * tc)
                        .otherwise(F.col("monto")).cast(DecimalType(16, 2)))
            .withColumn("fecha", F.to_date("fecha_hora")))
    core.persist(StorageLevel.MEMORY_AND_DISK)          # visible en la pestaña Storage
    n_core = core.count()                                # acción: materializa la caché
    tiempos["ingesta_y_cache_s"] = round(time.time() - t0, 2)
    print(f"[1-2] core: {n_core:,} filas en {core.rdd.getNumPartitions()} particiones (cacheado)")

    # ---------- 3. Duplicados en la pasarela ----------
    sc.setJobGroup("3-duplicados", "Detección de liquidaciones duplicadas")
    conteo = pas.groupBy("id_tx").agg(F.count("*").alias("veces"),
                                      F.first("monto_liquidado").alias("monto_liquidado"),
                                      F.first("comision").alias("comision"),
                                      F.first("fecha_liquidacion").alias("fecha_liquidacion"))
    conteo.persist(StorageLevel.MEMORY_AND_DISK)

    # ---------- 4. Conciliación ----------
    sc.setJobGroup("4-conciliacion", "Full outer join core vs pasarela")
    t = time.time()
    aprobadas = core.filter(F.col("estado") == "APROBADA").select(
        "id_tx", "fecha", "cuenta", "canal", "tipo", "monto", "monto_pen")
    cruce = aprobadas.alias("c").join(conteo.alias("p"), on="id_tx", how="full_outer")
    resultado = cruce.withColumn(
        "resultado",
        F.when(F.col("c.monto").isNull(), "NO_REGISTRADO_EN_CORE")
         .when(F.col("p.monto_liquidado").isNull(), "FALTANTE_EN_PASARELA")
         .when(F.col("p.veces") > 1, "DUPLICADO_PASARELA")
         .when(F.col("c.monto") != F.col("p.monto_liquidado"), "DIFERENCIA_MONTO")
         .otherwise("CONCILIADO"),
    ).withColumn("diferencia", F.coalesce(F.col("p.monto_liquidado"), F.lit(0)) - F.coalesce(F.col("c.monto"), F.lit(0))) \
     .withColumn("fecha_part", F.coalesce(F.col("c.fecha"), F.col("p.fecha_liquidacion")))
    resultado.persist(StorageLevel.MEMORY_AND_DISK)

    resumen = (resultado.groupBy("resultado")
               .agg(F.count("*").alias("operaciones"),
                    F.round(F.sum(F.abs("diferencia")), 2).alias("monto_en_disputa"))
               .orderBy(F.desc("operaciones")))
    filas_resumen = [r.asDict() for r in resumen.collect()]
    tiempos["conciliacion_s"] = round(time.time() - t, 2)
    print("[4] Resultado de la conciliación:")
    for r in filas_resumen:
        print(f"     {r['resultado']:<24} {r['operaciones']:>10,}   S/ {float(r['monto_en_disputa'] or 0):>14,.2f}")

    # ---------- 5. Indicadores operativos ----------
    sc.setJobGroup("5-indicadores", "Volumen por día/canal, TPS pico, alertas")
    t = time.time()
    por_dia_canal = (core.groupBy("fecha", "canal")
                     .agg(F.count("*").alias("transacciones"),
                          F.round(F.sum("monto_pen"), 2).alias("monto_total_pen"),
                          F.round(F.avg("monto_pen"), 2).alias("ticket_promedio_pen"),
                          F.sum(F.when(F.col("estado") == "RECHAZADA", 1).otherwise(0)).alias("rechazadas"))
                     .orderBy("fecha", "canal"))

    por_segundo = core.groupBy(F.date_trunc("second", "fecha_hora").alias("segundo")).count()
    tps = por_segundo.agg(F.max("count").alias("tps_pico"), F.avg("count").alias("tps_promedio")).first()
    seg_pico = por_segundo.orderBy(F.desc("count")).first()
    p99 = core.agg(F.percentile_approx("monto_pen", 0.99).alias("p99")).first()["p99"]

    retiros = core.filter((F.col("tipo") == "RETIRO") & (F.col("estado") == "APROBADA"))
    ventana = Window.partitionBy("cuenta").orderBy(F.col("fecha_hora").cast("long")).rangeBetween(-600, 0)
    alertas = (retiros.withColumn("retiros_10min", F.count("*").over(ventana))
               .filter(F.col("retiros_10min") >= 5)
               .groupBy("cuenta").agg(F.max("retiros_10min").alias("max_retiros_10min"),
                                      F.round(F.sum("monto_pen"), 2).alias("monto_retirado_pen")))
    n_alertas = alertas.count()
    tiempos["indicadores_s"] = round(time.time() - t, 2)
    print(f"[5] TPS pico: {tps['tps_pico']} (a las {seg_pico['segundo']}), TPS promedio: {tps['tps_promedio']:.2f}")
    print(f"    Percentil 99 de montos: S/ {float(p99):,.2f}   Cuentas con alerta de retiros: {n_alertas}")

    # ---------- 6. Escritura ----------
    sc.setJobGroup("6-escritura", "Parquet particionado y resúmenes")
    t = time.time()
    (resultado.filter(F.col("resultado") != "CONCILIADO")
     .select("id_tx", "fecha_part", "c.cuenta", "c.canal", "c.tipo", "c.monto", "p.monto_liquidado",
             "p.veces", "diferencia", "resultado")
     .write.mode("overwrite").partitionBy("fecha_part").parquet(f"{a.salida}/discrepancias_parquet"))
    por_dia_canal.coalesce(1).write.mode("overwrite").option("header", True).csv(f"{a.salida}/volumen_dia_canal_csv")
    alertas.coalesce(1).write.mode("overwrite").option("header", True).csv(f"{a.salida}/alertas_retiros_csv")
    tiempos["escritura_s"] = round(time.time() - t, 2)
    tiempos["total_s"] = round(time.time() - t0, 2)

    local = a.local or a.salida
    os.makedirs(local, exist_ok=True)
    with open(f"{local}/plan_fisico.txt", "w") as f:
        f.write(resultado._jdf.queryExecution().explainString(
            spark._jvm.org.apache.spark.sql.execution.ExplainMode.fromString("formatted")))
    informe = {
        "aplicacion": sc.applicationId, "master": sc.master,
        "executors": len(sc._jsc.sc().statusTracker().getExecutorInfos()) - 1,
        "filas_core": n_core,
        "conciliacion": [{k: (float(v) if hasattr(v, "is_finite") else v) for k, v in r.items()} for r in filas_resumen],
        "tps_pico": int(tps["tps_pico"]), "segundo_pico": str(seg_pico["segundo"]),
        "tps_promedio": round(float(tps["tps_promedio"]), 2),
        "percentil_99_monto_pen": float(p99), "cuentas_alerta_retiros": n_alertas,
        "tiempos": tiempos,
    }
    with open(f"{local}/resumen.json", "w") as f:
        json.dump(informe, f, ensure_ascii=False, indent=2)
    # El resumen también se guarda en el data lake, junto a los resultados
    spark.createDataFrame([(json.dumps(informe, ensure_ascii=False),)], ["resumen"]).coalesce(1) \
        .write.mode("overwrite").text(f"{a.salida}/resumen")
    print(f"[6] Salidas en {a.salida} (resumen local en {local})  |  tiempos: {tiempos}")
    print("RESUMEN_JSON " + json.dumps(informe, ensure_ascii=False))

    if a.pausa > 0:
        print(f"Pausa de {a.pausa} s: revise el DAG en http://localhost:4040")
        time.sleep(a.pausa)
    spark.stop()


if __name__ == "__main__":
    main()
