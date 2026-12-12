# Proyecto Final — Servicios Cloud · Banco Andino Digital (caso ficticio)

Prototipo híbrido/cloud que resuelve los tres cuellos de botella del data center monolítico:
**I/O y latencia** (Spark distribuido in-memory sobre un data lake), **puntos únicos de falla** (réplicas en varios
nodos y autorrecuperación) y **falta de observabilidad y elasticidad** (Prometheus, Grafana, sondas de disponibilidad y HPA).

```
 Navegador ─► http://localhost:8088 ─► Ingress NGINX (nodo zona=publica)
                                         ├─ /            ─► web (dmz) ──► /api/cuentas ─────────► cuentas ───┐
                                         │                              └► /api/transferencias ─► transferencias
                                         │                                                         ├─► antifraude ─► Redis
                                         │                                                         └─► cuentas ────► PostgreSQL
                                         ├─ /grafana     ─► Grafana        (monitoring)
                                         └─ /prometheus  ─► Prometheus     (monitoring) ◄── blackbox exporter (sondas cada 5 s)
 localhost:8080 / 4040 / 18080 ─► Spark Master + 2 Workers + History (analitica) ◄──► MinIO s3a://datalake (datos)
 NetworkPolicies (Calico): denegar todo por defecto y abrir solo estos flujos.
```

## Qué se ve en la demo

| Dirección | Qué muestra |
|---|---|
| http://localhost:8088 | Banca por Internet: cuentas, transferencias y **qué pod de cada microservicio atendió** (incluye una ráfaga para ver el balanceo) |
| http://localhost:8088/grafana | Dashboard «Banco Andino · Resiliencia y rendimiento» (27 paneles; se abre sin iniciar sesión) |
| http://localhost:8088/prometheus/alerts | Alertas: ServicioNoDisponible, NodoCaido, ReplicasIncompletas, LatenciaAlta… |
| http://localhost:8080 | Spark Master: workers vivos y aplicaciones |
| http://localhost:4040 | DAG del job en vivo (mientras corre `03-spark.ps1`) |
| http://localhost:18080 | History Server: DAG y plan físico de jobs terminados |

## Requisitos (Windows 10/11)

1. **Docker Desktop** con 8 GB de RAM o más para Docker (Settings → Resources; con WSL2 se ajusta en `%USERPROFILE%\.wslconfig`).
2. En PowerShell (una vez):
   ```powershell
   winget install Microsoft.PowerShell Kubernetes.kind Kubernetes.kubectl Helm.Helm
   ```
3. Cierra y abre **PowerShell 7** (`pwsh`), entra a la carpeta del proyecto y permite los scripts en esa sesión:
   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass -Force
   ```

En Mac/Linux funciona igual instalando PowerShell 7 (`brew install powershell` o el paquete de tu distribución).

## Ejecución

```powershell
.\scripts\01-crear-cluster.ps1           # clúster de 4 nodos + Calico + metrics-server + Ingress + Prometheus/Grafana (~8 min)
.\scripts\02-desplegar.ps1               # imágenes, capas y dataset de 1 M de transacciones al data lake        (~8 min)
.\scripts\03-spark.ps1                   # spark-submit: abre localhost:8080 y localhost:4040 mientras corre
.\scripts\04-prueba-carga.ps1            # k6 con hasta 80 clientes: CPU y réplicas de cada servicio cada 10 s
.\scripts\05-prueba-fallos.ps1 -Modo pod    # elimina réplicas
.\scripts\05-prueba-fallos.ps1 -Modo nodo   # apaga bancoandino-worker2 y lo restaura
.\scripts\05-prueba-fallos.ps1 -Modo spark  # elimina un worker de Spark en pleno job
.\scripts\99-destruir.ps1                # borra el clúster
```

Cada prueba deja su registro en `evidencias/` (CSV con hora, código HTTP, nodos y réplicas; logs de Spark y k6).
Úsalo para las capturas y tablas del informe.

### Guion sugerido para la demo (≈ 8 min)

1. `kubectl get nodes -L zona,rol` y `kubectl get pods -A -o wide`: 4 nodos y capas separadas.
2. Banca en `localhost:8088`: hacer una transferencia, ver la ruta *web → transferencias → antifraude → cuentas* y pulsar **Ráfaga** para mostrar el reparto entre réplicas. «Probar monto alto» muestra el rechazo del motor antifraude.
3. Segmentación: desde el front no se llega a la base de datos, desde cuentas sí.
   ```powershell
   kubectl -n dmz exec deploy/web -- sh -c "nc -w 3 postgres.datos.svc.cluster.local 5432 </dev/null && echo conecta || echo BLOQUEADO"
   kubectl -n app exec deploy/cuentas -- python -c "import socket;socket.create_connection(('postgres.datos.svc.cluster.local',5432),3);print('conecta')"
   ```
4. `03-spark.ps1`: Spark UI (`:4040`) → *Jobs* → *DAG Visualization*, pestañas *Storage* y *SQL*.
5. `04-prueba-carga.ps1` con Grafana al lado: la CPU de antifraude pasa el 60 % y el HPA sube de 2 a 6 réplicas.
6. `05-prueba-fallos.ps1 -Modo nodo`: «Nodos listos» baja a 3, se dispara la alerta NodoCaido y las réplicas reaparecen en los nodos sanos.

## Estructura

| Ruta | Contenido |
|---|---|
| `app/servicios/` | 3 microservicios FastAPI (cuentas, transferencias, antifraude) que comparten `comun.py`; un Dockerfile multietapa genera una imagen por servicio |
| `app/web/` | Front de la banca (HTML/JS) servido por nginx, que además hace de proxy inverso hacia la capa privada |
| `docker-compose.yml` | La misma app sin Kubernetes, con cuotas por contenedor y red privada `internal: true` |
| `kind/kind-config.yaml` | Clúster de 4 nodos (`zona=publica/privada`, `rol=datos`) y puertos 8088/8080/4040/18080 |
| `k8s/00–02` | Namespaces (segmentos), ResourceQuotas/LimitRanges y NetworkPolicies |
| `k8s/10–30` | Datos (PostgreSQL, Redis, MinIO), microservicios con HPA y PDB, web e Ingress |
| `k8s/40–42` | Spark (Master + 2 Workers), Job que carga el dataset al data lake y History Server |
| `k8s/50–51` | ServiceMonitor, PodMonitor, sondas (Probe), alertas, Ingress de Grafana/Prometheus y dashboard |
| `k8s/60-job-k6.yaml`, `k6/carga.js` | Prueba de carga |
| `spark/` | Imagen de Spark con conector S3A y el job `conciliacion.py` |
| `data/generar_dataset.py` | Generador reproducible del lote (1 M de transacciones con discrepancias inyectadas) |
| `monitoring/` | Valores de Helm (kube-prometheus-stack, blackbox exporter) y JSON del dashboard |
| `terraform/aws/` | Diseño de referencia en AWS: VPC en 2 AZ, subredes públicas/privadas, RDS Multi-AZ, ElastiCache, S3 |

## Decisiones y limitaciones (para la sustentación)

- **PostgreSQL, MinIO y el Spark Master viven en el nodo `rol=datos`**. Sus volúmenes locales quedan atados a ese nodo, y un StatefulSet no se reprograma solo si su nodo deja de responder. Por eso la prueba apaga `worker2`. En la nube se resuelve con RDS Multi-AZ, S3 y EMR.
- Kubernetes tarda unos 40 s en marcar un nodo como NotReady, más 20 s de tolerancia configurada antes de mover los pods. En ese intervalo pueden fallar algunas peticiones que caen en réplicas del nodo apagado. El Ingress reintenta en otra réplica (`proxy-next-upstream`), lo que reduce los errores.
- Antifraude **falla de forma segura**: si no responde, la transferencia no se procesa (503) en vez de aprobarse sin revisión.
- Las credenciales son de demostración (`cambiar-esta-clave`); en producción irían en AWS Secrets Manager.
- La cuota de ancho de banda (`kubernetes.io/ingress-bandwidth`) depende del plugin CNI *bandwidth*.
