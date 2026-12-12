# Funciones compartidas por los scripts del proyecto. Se carga con:  . "$PSScriptRoot/comun.ps1"
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true        # un comando externo que falla detiene el script
$Global:RAIZ     = Split-Path -Parent $PSScriptRoot
$Global:CLUSTER  = 'bancoandino'
$Global:NODO_PRUEBA = "$CLUSTER-worker2"                # nodo privado que se apaga en la prueba de caída
$Global:EVIDENCIAS = Join-Path $RAIZ 'evidencias'
New-Item -ItemType Directory -Force -Path $EVIDENCIAS | Out-Null
Set-Location $RAIZ

function Titulo([string]$texto) {
    Write-Host ""
    Write-Host "==> $texto" -ForegroundColor Cyan
}

function Ok([string]$texto)    { Write-Host "    [OK] $texto" -ForegroundColor Green }
function Aviso([string]$texto) { Write-Host "    [!]  $texto" -ForegroundColor Yellow }

function Ejecutar-Tolerante([scriptblock]$bloque) {
    # Ejecuta un comando externo sin detener el script si falla (devuelve $true/$false)
    $prev = $PSNativeCommandUseErrorActionPreference
    $script:PSNativeCommandUseErrorActionPreference = $false
    try { & $bloque 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) }
    catch { return $false }
    finally { $script:PSNativeCommandUseErrorActionPreference = $prev }
}

function Verificar-Requisitos {
    Titulo 'Verificando herramientas'
    $faltan = @()
    $ayuda = @{
        docker  = 'winget install Docker.DockerDesktop   (y abrir Docker Desktop)'
        kind    = 'winget install Kubernetes.kind'
        kubectl = 'winget install Kubernetes.kubectl'
        helm    = 'winget install Helm.Helm'
    }
    foreach ($h in 'docker', 'kind', 'kubectl', 'helm') {
        if (Get-Command $h -ErrorAction SilentlyContinue) { Ok $h }
        else { $faltan += $h; Write-Host "    [X]  falta $h  ->  $($ayuda[$h])" -ForegroundColor Red }
    }
    if ($faltan) { throw "Instala lo que falta, cierra y vuelve a abrir la terminal, y repite." }
    if (-not (Ejecutar-Tolerante { docker info })) { throw 'Docker no responde: abre Docker Desktop y espera a que diga "Engine running".' }
    $memGB = [math]::Round(((docker info --format '{{.MemTotal}}') -as [double]) / 1GB, 1)
    if ($memGB -lt 7.5) { Aviso "Docker tiene $memGB GB de RAM. Se recomiendan 8 GB o más (Settings > Resources, o .wslconfig)." }
    else { Ok "Docker con $memGB GB de RAM" }
}

function Esperar-Rollout([string]$ns, [string]$recurso, [int]$segundos = 300) {
    kubectl -n $ns rollout status $recurso --timeout="$($segundos)s" | Out-Host
}

function Hpa-Estado {
    # Devuelve un objeto por HPA: nombre, % CPU actual, réplicas actuales y deseadas
    $json = kubectl get hpa -A -o json | ConvertFrom-Json
    foreach ($h in $json.items) {
        $cpu = $null
        foreach ($m in @($h.status.currentMetrics)) {
            if ($m.resource.name -eq 'cpu') { $cpu = $m.resource.current.averageUtilization }
        }
        [pscustomobject]@{
            Nombre    = $h.metadata.name
            Cpu       = if ($null -eq $cpu) { '-' } else { "$cpu%" }
            CpuNum    = if ($null -eq $cpu) { 0 } else { [int]$cpu }
            Actuales  = [int]$h.status.currentReplicas
            Deseadas  = [int]$h.status.desiredReplicas
        }
    }
}

function Codigo-Http([string]$url) {
    try {
        $r = Invoke-WebRequest -Uri $url -TimeoutSec 2 -SkipHttpErrorCheck -UseBasicParsing
        return [int]$r.StatusCode
    } catch { return 0 }
}

function Abrir([string]$url) {
    if ($IsWindows) { Start-Process $url } elseif ($IsMacOS) { open $url } else { Write-Host "    Abre: $url" }
}
