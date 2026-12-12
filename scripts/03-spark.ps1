#Requires -Version 7.2
<#
  Paso 3: ejecuta el pipeline de conciliación con spark-submit en el clúster (Master + 2 Workers).
  Lee el lote desde el data lake (s3a://datalake/entrada) y escribe Parquet/CSV en s3a://datalake/salida.
  -Pausa: segundos que la UI de la aplicación (http://localhost:4040) sigue abierta al terminar, para mostrar el DAG.
  Uso:  .\scripts\03-spark.ps1            .\scripts\03-spark.ps1 -Pausa 0
#>
param([int]$Pausa = 90)
. "$PSScriptRoot/comun.ps1"
$MASTER = 'spark://spark-master-0.spark-master.analitica.svc.cluster.local:7077'
$marca = Get-Date -Format 'yyyyMMdd-HHmmss'
$log = Join-Path $EVIDENCIAS "spark-$marca.log"

Titulo "spark-submit en $MASTER"
Write-Host '    Abre ahora http://localhost:8080 (workers y aplicación) y, en unos segundos, http://localhost:4040 (DAG).' -ForegroundColor Yellow
$cmd = "/opt/spark/bin/spark-submit --master $MASTER --deploy-mode client " +
       "--conf spark.driver.host=`$(hostname -i) --conf spark.driver.memory=512m " +
       "--executor-memory 768m --total-executor-cores 4 --name conciliacion-banco-andino " +
       "/opt/jobs/conciliacion.py --entrada s3a://datalake/entrada --salida s3a://datalake/salida " +
       "--local /tmp/salida --pausa $Pausa"
$inicio = Get-Date
kubectl -n analitica exec spark-master-0 -- bash -c $cmd 2>&1 | Tee-Object -FilePath $log | ForEach-Object {
    if ($_ -match '^\[\d') { Write-Host $_ -ForegroundColor White }
    elseif ($_ -match 'RESUMEN_JSON|WARN|INFO|^\s*$') { }        # el resumen se muestra abajo como tabla
    else { Write-Host $_ -ForegroundColor DarkGray }
}
$duracion = [math]::Round(((Get-Date) - $inicio).TotalSeconds, 1)

$linea = Select-String -Path $log -Pattern '^RESUMEN_JSON ' | Select-Object -Last 1
if (-not $linea) { throw "El job no terminó bien. Revisa $log" }
$r = ($linea.Line -replace '^RESUMEN_JSON ', '') | ConvertFrom-Json

Titulo 'Resultado de la conciliación'
$r.conciliacion | Select-Object @{n = 'Resultado'; e = { $_.resultado } },
    @{n = 'Operaciones'; e = { '{0:N0}' -f $_.operaciones } },
    @{n = 'Monto en disputa (S/)'; e = { '{0:N2}' -f $_.monto_en_disputa } } | Format-Table -AutoSize | Out-Host
Write-Host ("    Filas procesadas: {0:N0}  |  Executors: {1}  |  TPS pico: {2}  |  Alertas de retiros: {3}" -f `
    $r.filas_core, $r.executors, $r.tps_pico, $r.cuentas_alerta_retiros)
Write-Host ("    Tiempo del job: {0} s (spark-submit completo: {1} s)" -f $r.tiempos.total_s, $duracion) -ForegroundColor Green

# Ruta RELATIVA a propósito: kubectl cp confunde "C:\..." con un pod (problema conocido en Windows)
$destino = "evidencias/spark-$marca"
kubectl cp "analitica/spark-master-0:/tmp/salida" $destino | Out-Null
Ok "Evidencias: $log y $destino (resumen.json, plan_fisico.txt)"
Write-Host '    DAG y plan físico del job terminado: http://localhost:18080' -ForegroundColor Yellow
