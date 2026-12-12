#Requires -Version 7.2
<#
  Paso 2: construye las 5 imágenes, las carga en el clúster y despliega todas las capas:
    datos (PostgreSQL, Redis, MinIO) -> app (cuentas, transferencias, antifraude) -> dmz (web + Ingress)
    -> analítica (Spark + carga del dataset al data lake) -> monitoreo (sondas, alertas, dashboard)
  Uso:  .\scripts\02-desplegar.ps1             (5-10 minutos la primera vez: descarga imágenes base)
#>
. "$PSScriptRoot/comun.ps1"
$VERSION = '2.0'

Titulo 'Construyendo imágenes Docker'
docker build -t "banco/web:$VERSION" app/web
foreach ($s in 'cuentas', 'transferencias', 'antifraude') {
    docker build --build-arg "SERVICIO=$s" -t "banco/$($s):$VERSION" app/servicios
}
docker build -f spark/Dockerfile -t "banco/spark:$VERSION" .

Titulo 'Cargando imágenes en los nodos del clúster'
kind load docker-image "banco/web:$VERSION" "banco/cuentas:$VERSION" "banco/transferencias:$VERSION" `
    "banco/antifraude:$VERSION" "banco/spark:$VERSION" --name $CLUSTER

Titulo 'Capa base: namespaces, cuotas y políticas de red'
kubectl apply -f k8s/00-namespaces.yaml -f k8s/01-cuotas.yaml -f k8s/02-politicas-red.yaml | Out-Host

Titulo 'Capa de datos: PostgreSQL, Redis y MinIO'
kubectl apply -f k8s/10-datos.yaml | Out-Host
Esperar-Rollout datos statefulset/postgres
Esperar-Rollout datos deploy/redis
Esperar-Rollout datos deploy/minio

Titulo 'Capa de aplicación: cuentas, transferencias y antifraude'
kubectl apply -f k8s/20-app-servicios.yaml | Out-Host
foreach ($s in 'cuentas', 'transferencias', 'antifraude') { Esperar-Rollout app "deploy/$s" }

Titulo 'Capa pública: web + Ingress'
kubectl apply -f k8s/30-dmz-web.yaml | Out-Host
Esperar-Rollout dmz deploy/web

Titulo 'Analítica: clúster Spark y carga del dataset (1 000 000 de transacciones) al data lake'
kubectl apply -f k8s/40-analitica-spark.yaml | Out-Host
Ejecutar-Tolerante { kubectl -n analitica delete job cargar-dataset --ignore-not-found } | Out-Null
kubectl apply -f k8s/41-job-dataset.yaml | Out-Host
Esperar-Rollout analitica statefulset/spark-master
Esperar-Rollout analitica deploy/spark-worker
Write-Host '    Generando y subiendo el dataset (1-3 min)...'
kubectl -n analitica wait --for=condition=complete job/cargar-dataset --timeout=600s | Out-Host
kubectl -n analitica logs job/cargar-dataset -c subir --tail=6 | Out-Host
kubectl apply -f k8s/42-spark-history.yaml | Out-Host

Titulo 'Monitoreo: métricas, sondas de disponibilidad, alertas y dashboard'
kubectl apply -f k8s/50-monitoreo.yaml -f k8s/51-grafana-dashboard.yaml | Out-Host

Titulo 'Comprobando la entrada pública'
$intentos = 0
while ((Codigo-Http 'http://localhost:8088/api/cuentas/clientes') -ne 200 -and $intentos -lt 30) { Start-Sleep 2; $intentos++ }
if ($intentos -lt 30) { Ok 'La banca responde en http://localhost:8088' } else { Aviso 'La banca aún no responde; revisa: kubectl get pods -A' }

kubectl get pods -n dmz -o wide | Out-Host
kubectl get pods -n app -o wide | Out-Host
Write-Host @"

  Banca por Internet ...  http://localhost:8088
  Grafana ..............  http://localhost:8088/grafana        (dashboard "Banco Andino")
  Prometheus ...........  http://localhost:8088/prometheus/alerts
  Spark Master .........  http://localhost:8080
  Spark (DAG en vivo) ..  http://localhost:4040                 (solo mientras corre 03-spark.ps1)
  Spark History ........  http://localhost:18080

  Siguientes pasos:  .\scripts\03-spark.ps1   .\scripts\04-prueba-carga.ps1   .\scripts\05-prueba-fallos.ps1 -Modo nodo
"@ -ForegroundColor Green
Abrir 'http://localhost:8088'
Abrir 'http://localhost:8088/grafana/d/banco-andino'
