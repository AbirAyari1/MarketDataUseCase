# Arrête la plateforme (les bases PostgreSQL et MongoDB, services Windows, restent lancées).
#   powershell -ExecutionPolicy Bypass -File stop-all.ps1
$root = $PSScriptRoot
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match "stream_job.py|simulator.py|pipeline.py" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "arrete : $($_.CommandLine.Split(' ')[-1])" }
& powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\stop-services.ps1")
# 7687 : Neo4j (java). Arrêt brutal sans risque : Neo4j rejoue son journal de transactions au démarrage.
foreach ($port in 4200, 8090, 9000, 9090, 3000, 7687) {
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Host "arrete : port $port"
    }
}
Get-Process nginx, weed, prometheus, grafana, jaeger -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
# Kafka : kafka-server-stop.bat appelle wmic, absent de Windows 11 récent, et ne faisait donc rien.
# On arrête le processus du port 9092 : au redémarrage, Kafka vérifie ses segments et reprend sans perte
# (les messages acquittés avec acks=all sont déjà sur disque).
Get-NetTCPConnection -LocalPort 9092 -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
    Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Host "arrete : Kafka (port 9092)"
}
Write-Host "plateforme arretee"
