#Requires -Version 7.2
# Elimina el clúster completo (las evidencias de la carpeta evidencias/ se conservan).
. "$PSScriptRoot/comun.ps1"
kind delete cluster --name $CLUSTER
