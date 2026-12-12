#Requires -Version 7.2
<#
  Paso 4: prueba de elasticidad. Lanza k6 dentro del clúster (clientes simultáneos entrando por el Ingress)
  y cada 10 s muestra, por servicio, la CPU frente al umbral del HPA (60 %) y las réplicas actuales -> deseadas.
  Uso:  .\scripts\04-prueba-carga.ps1                 (corta: ~2,5 min, hasta 80 usuarios)
        .\scripts\04-prueba-carga.ps1 -Perfil completa (~6 min, hasta 120 usuarios)
#>
param([ValidateSet('corta', 'completa')][string]$Perfil = 'corta')
. "$PSScriptRoot/comun.ps1"
$marca = Get-Date -Format 'yyyyMMdd-HHmmss'
$registro = Join-Path $EVIDENCIAS "carga-$marca.csv"
'hora,segundos,servicio,cpu,replicas_actuales,replicas_deseadas' | Set-Content $registro

Titulo 'Estado inicial'
try { kubectl top pods -n app 2>$null | Out-Host } catch { Aviso 'metrics-server aún no tiene datos (espera 1 minuto)' }
kubectl get hpa -A | Out-Host

Titulo "Lanzando k6 (perfil $Perfil): $(if ($Perfil -eq 'corta') {'hasta 80'} else {'hasta 120'}) clientes simultáneos"
Write-Host '    Mira Grafana mientras tanto: http://localhost:8088/grafana/d/banco-andino' -ForegroundColor Yellow
kubectl -n carga create configmap k6-script --from-file=carga.js=k6/carga.js --dry-run=client -o yaml | kubectl apply -f - | Out-Null
Ejecutar-Tolerante { kubectl -n carga delete job k6 --ignore-not-found --wait=true } | Out-Null
(Get-Content k8s/60-job-k6.yaml -Raw) -replace '__PERFIL__', $Perfil | kubectl apply -f - | Out-Null

$inicio = Get-Date
$orden = 'web', 'cuentas', 'transferencias', 'antifraude'
do {
    Start-Sleep -Seconds 10
    $seg = [int]((Get-Date) - $inicio).TotalSeconds
    $hora = Get-Date -Format 'HH:mm:ss'
    $estado = Hpa-Estado | Sort-Object { $orden.IndexOf($_.Nombre) }
    Write-Host ("[{0} | {1,4}s] " -f $hora, $seg) -NoNewline
    foreach ($h in $estado) {
        $color = if ($h.CpuNum -ge 60) { 'Yellow' } elseif ($h.Deseadas -gt $h.Actuales) { 'Magenta' } else { 'Gray' }
        Write-Host ("{0,-14} CPU {1,5}  réplicas {2}->{3}" -f $h.Nombre, $h.Cpu, $h.Actuales, $h.Deseadas) -NoNewline -ForegroundColor $color
        Write-Host ' | ' -NoNewline
        "$hora,$seg,$($h.Nombre),$($h.CpuNum),$($h.Actuales),$($h.Deseadas)" | Add-Content $registro
    }
    Write-Host ''
    $job = kubectl -n carga get job k6 -o json | ConvertFrom-Json
} while (-not ($job.status.succeeded -or $job.status.failed))

Titulo 'Resumen de k6'
kubectl -n carga logs job/k6 --tail=45 | Tee-Object -FilePath (Join-Path $EVIDENCIAS "k6-$marca.txt") | Out-Host
Titulo 'Réplicas al terminar (el HPA las reduce solo en 1-3 minutos)'
kubectl get hpa -A | Out-Host
Ok "Registro: $registro"
