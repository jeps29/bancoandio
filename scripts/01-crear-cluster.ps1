#Requires -Version 7.2
<#
  Paso 1: crea el clúster Kubernetes local (kind, 4 nodos) e instala la plataforma:
    Calico (red con NetworkPolicies) · metrics-server (para el HPA) · Ingress NGINX (entrada única :8088)
    kube-prometheus-stack (Prometheus + Grafana + Alertmanager) · blackbox exporter (sondas de disponibilidad)
  Uso:  .\scripts\01-crear-cluster.ps1          (tarda 6-10 minutos la primera vez)
#>
. "$PSScriptRoot/comun.ps1"
$CALICO  = 'v3.29.1'
$INGRESS = 'controller-v1.12.0'

Verificar-Requisitos

Titulo "Creando el clúster kind '$CLUSTER' (1 control-plane + 3 workers)"
$existentes = (kind get clusters 2>$null) -split "`n"
if ($existentes -contains $CLUSTER) { Aviso 'El clúster ya existe: se reutiliza.' }
else { kind create cluster --config kind/kind-config.yaml --wait 0s }
kubectl config use-context "kind-$CLUSTER" | Out-Null

Titulo "Instalando Calico $CALICO (segmentación de red real con NetworkPolicies)"
kubectl apply -f "https://raw.githubusercontent.com/projectcalico/calico/$CALICO/manifests/calico.yaml" | Out-Null
Esperar-Rollout kube-system ds/calico-node 420
kubectl wait --for=condition=Ready nodes --all --timeout=300s | Out-Host

Titulo 'Instalando metrics-server (CPU/RAM para el autoescalado)'
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.7.2/components.yaml | Out-Null
kubectl -n kube-system patch deploy metrics-server --type=json --patch-file k8s/parches/metrics-server.json | Out-Null
Esperar-Rollout kube-system deploy/metrics-server 240

Titulo "Instalando Ingress NGINX ($INGRESS) -> http://localhost:8088"
kubectl apply -f "https://raw.githubusercontent.com/kubernetes/ingress-nginx/$INGRESS/deploy/static/provider/kind/deploy.yaml" | Out-Null
Start-Sleep -Seconds 5
kubectl -n ingress-nginx wait --for=condition=Ready pod -l app.kubernetes.io/component=controller --timeout=300s | Out-Host

Titulo 'Instalando Prometheus + Grafana (kube-prometheus-stack) y blackbox exporter'
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update | Out-Null
helm repo update | Out-Null
helm upgrade --install monitoreo prometheus-community/kube-prometheus-stack -n monitoring --create-namespace `
    -f monitoring/values-kube-prometheus.yaml --wait --timeout 12m
helm upgrade --install blackbox prometheus-community/prometheus-blackbox-exporter -n monitoring `
    -f monitoring/values-blackbox.yaml --wait --timeout 5m

Titulo 'Clúster listo'
kubectl get nodes -L zona,rol | Out-Host
Write-Host "Siguiente paso:  .\scripts\02-desplegar.ps1" -ForegroundColor Green
