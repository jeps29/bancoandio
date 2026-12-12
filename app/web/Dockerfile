FROM nginxinc/nginx-unprivileged:1.27-alpine
# Valores por defecto para Kubernetes; Docker Compose los sobrescribe.
ENV RESOLVER=kube-dns.kube-system.svc.cluster.local \
    CUENTAS_HOST=cuentas.app.svc.cluster.local \
    TRANSFERENCIAS_HOST=transferencias.app.svc.cluster.local \
    NGINX_ENVSUBST_FILTER="^(RESOLVER|CUENTAS_HOST|TRANSFERENCIAS_HOST)$"
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY index.html /usr/share/nginx/html/index.html
EXPOSE 8080
