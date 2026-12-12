#Requires -Version 7.2
<#
  Paso 5: pruebas controladas de fallo con marcador en vivo (cada 2 s):
    hora | código HTTP que recibe un usuario | nodos listos | réplicas disponibles por servicio
  Modos:
    pod    -> elimina una réplica de cuentas y una de antifraude      (recuperación esperada: segundos)
    nodo   -> apaga el nodo bancoandino-worker2 con docker stop       (recuperación: ~1-2 min) y luego lo restaura
    spark  -> elimina un worker de Spark en pleno job                 (Spark reintenta las tareas)
  Uso:  .\scripts\05-prueba-fallos.ps1 -Modo nodo
#>
param([ValidateSet('pod', 'nodo', 'spark')][string]$Modo = 'pod')
. "$PSScriptRoot/comun.ps1"
$marca = Get-Date -Format 'yyyyMMdd-HHmmss'
$csv = Join-Path $EVIDENCIAS "fallo-$Modo-$marca.csv"
'hora,segundos,http,nodos_listos,web,cuentas,transferencias,antifraude,evento' | Set-Content $csv
$URL = 'http://localhost:8088/api/cuentas/clientes/1/cuentas'
$script:inicio = Get-Date
$script:total = 0; $script:ok = 0; $script:primerFallo = $null; $script:ultimoFallo = $null

function Estado([string]$evento = '') {
    $seg = [int]((Get-Date) - $script:inicio).TotalSeconds
    $codigo = Codigo-Http $URL
    $script:total++
    if ($codigo -eq 200) { $script:ok++ } else { if (-not $script:primerFallo) { $script:primerFallo = $seg }; $script:ultimoFallo = $seg }
    $nodos = kubectl get nodes --no-headers 2>$null
    $listos = @($nodos | Where-Object { $_ -match '\sReady\s' }).Count
    $dep = @{}
    foreach ($d in (kubectl get deploy -n app -o json | ConvertFrom-Json).items + (kubectl get deploy -n dmz -o json | ConvertFrom-Json).items) {
        $dep[$d.metadata.name] = "{0}/{1}" -f [int]$d.status.availableReplicas, [int]$d.spec.replicas
    }
    $color = if ($codigo -eq 200) { 'Green' } else { 'Red' }
    Write-Host ("[{0} | {1,4}s] " -f (Get-Date -Format 'HH:mm:ss'), $seg) -NoNewline
    Write-Host (" HTTP {0,3} " -f $codigo) -NoNewline -BackgroundColor $color -ForegroundColor Black
    Write-Host ("  nodos {0}/{1}  web {2}  cuentas {3}  transferencias {4}  antifraude {5}  {6}" -f `
        $listos, @($nodos).Count, $dep['web'], $dep['cuentas'], $dep['transferencias'], $dep['antifraude'], $evento) `
        -ForegroundColor $(if ($evento) { 'Yellow' } else { 'Gray' })
    "$(Get-Date -Format 'HH:mm:ss'),$seg,$codigo,$listos,$($dep['web']),$($dep['cuentas']),$($dep['transferencias']),$($dep['antifraude']),$evento" | Add-Content $csv
    return [pscustomobject]@{ Seg = $seg; Codigo = $codigo; Listos = $listos; Dep = $dep }
}

function Todo-Disponible($e) {
    foreach ($v in $e.Dep.Values) { $a, $b = $v -split '/'; if ([int]$a -lt [int]$b) { return $false } }
    return $true
}

Titulo "Prueba de fallo: $Modo   (Grafana: http://localhost:8088/grafana/d/banco-andino)"
kubectl get pods -n app -o wide | Out-Host
for ($i = 0; $i -lt 5; $i++) { Estado | Out-Null; Start-Sleep 2 }

switch ($Modo) {
    'pod' {
        $v1 = kubectl -n app get pods -l app=cuentas -o jsonpath='{.items[0].metadata.name}'
        $v2 = kubectl -n app get pods -l app=antifraude -o jsonpath='{.items[0].metadata.name}'
        kubectl -n app delete pod $v1 $v2 --wait=false | Out-Null
        Estado "<< FALLO: eliminados $v1 y $v2" | Out-Null
        for ($i = 0; $i -lt 20; $i++) { Start-Sleep 2; $e = Estado }
    }
    'nodo' {
        Write-Host "    Pods en $NODO_PRUEBA antes del fallo:" -ForegroundColor Yellow
        kubectl get pods -A -o wide --field-selector "spec.nodeName=$NODO_PRUEBA" | Out-Host
        docker stop $NODO_PRUEBA | Out-Null
        $tFallo = (Estado "<< FALLO: docker stop $NODO_PRUEBA").Seg
        $tDetectado = $null; $tRecuperado = $null; $seguidos = 0
        while ($true) {
            Start-Sleep 2
            $e = Estado
            if (-not $tDetectado -and $e.Listos -lt 4) { $tDetectado = $e.Seg; Estado "<< Kubernetes detecta el nodo NotReady" | Out-Null }
            if ($tDetectado -and (Todo-Disponible $e) -and $e.Codigo -eq 200) { $seguidos++ } else { $seguidos = 0 }
            if ($seguidos -ge 3) { $tRecuperado = $e.Seg; Estado "<< RECUPERADO: réplicas reprogramadas en nodos sanos" | Out-Null; break }
            if ($e.Seg - $tFallo -gt 360) { Aviso 'No se recuperó en 6 minutos'; break }
        }
        kubectl get pods -n app -o wide | Out-Host
        Start-Sleep 5
        docker start $NODO_PRUEBA | Out-Null
        Estado "<< Restaurando $NODO_PRUEBA (docker start)" | Out-Null
        kubectl wait --for=condition=Ready "node/$NODO_PRUEBA" --timeout=180s | Out-Null
        Estado "<< $NODO_PRUEBA de vuelta en Ready" | Out-Null
        if ($tDetectado) { Write-Host ("    Detección del fallo: {0} s después del apagado" -f ($tDetectado - $tFallo)) -ForegroundColor Cyan }
        if ($tRecuperado) { Write-Host ("    Recuperación completa: {0} s después del apagado" -f ($tRecuperado - $tFallo)) -ForegroundColor Cyan }
    }
    'spark' {
        $job = Start-Job -ScriptBlock { param($r) & pwsh -NoProfile -File "$r/scripts/03-spark.ps1" -Pausa 0 } -ArgumentList $RAIZ
        for ($i = 0; $i -lt 10; $i++) { Start-Sleep 2; Estado | Out-Null }
        $w = kubectl -n analitica get pods -l app=spark-worker -o jsonpath='{.items[0].metadata.name}'
        kubectl -n analitica delete pod $w --grace-period=0 --force 2>$null | Out-Null
        Estado "<< FALLO: worker Spark $w eliminado en pleno job" | Out-Null
        while ($job.State -eq 'Running') { Start-Sleep 3; Estado | Out-Null }
        Receive-Job $job | Select-Object -Last 20 | Out-Host
        Write-Host '    En http://localhost:18080 se ven el executor perdido y las tareas reintentadas.' -ForegroundColor Yellow
    }
}

$disp = if ($script:total) { [math]::Round(100 * $script:ok / $script:total, 2) } else { 0 }
Titulo 'Resumen'
Write-Host ("    Sondeos: {0}   exitosos: {1}   disponibilidad percibida: {2} %" -f $script:total, $script:ok, $disp) -ForegroundColor Green
if ($script:primerFallo) { Write-Host ("    Ventana con errores: del segundo {0} al {1}" -f $script:primerFallo, $script:ultimoFallo) -ForegroundColor Yellow }
Ok "Evidencia: $csv"
