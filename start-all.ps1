# Démarre toute la plateforme Made in Tunisia, sans Docker, avec une seule commande :
#   powershell -ExecutionPolicy Bypass -File start-all.ps1
# Prérequis (installés une fois, voir README) : PostgreSQL 18 et MongoDB (services Windows), Java 17,
# .venv Python, node_modules de ui\, Kafka, Neo4j, Prometheus et Grafana dans C:\Users\ASUS\mit-tools, winutils, tools\nginx, tools\seaweedfs.
param(
    [switch]$NoStreaming,   # ne pas lancer le job Spark (économise ~2 Go de RAM)
    [switch]$NoUi,          # ne pas lancer le serveur Angular
    [switch]$NoBatch        # moteur batch sans horaires ni rattrapage (lancements manuels seulement) : démo sans Spark batch
)
$ErrorActionPreference = "Continue"
$root = $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null

function Step($n, $text) { Write-Host "`n[$n] $text" -ForegroundColor Cyan }
. (Join-Path $root "scripts\log-archive.ps1")   # un redémarrage n'efface plus les journaux (logs\archive, 14 jours)

function Listening($port) { [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) }

Step 1 "Bases de donnees (services Windows)"
foreach ($svc in "postgresql-x64-18", "MongoDB") {
    $s = Get-Service $svc -ErrorAction SilentlyContinue
    if (-not $s) { Write-Host "  $svc introuvable" -ForegroundColor Red; continue }
    if ($s.Status -ne "Running") { Start-Service $svc }
    Write-Host "  $svc : $((Get-Service $svc).Status)"
}

Step 2 "Migrations PostgreSQL"
& $python (Join-Path $root "db\migrate.py") | Select-Object -Last 1

Step 3 "Kafka (KRaft)"
# Sortie affichée en entier : « Select-Object -First 1 » arrêtait le script après sa première ligne
# (topics jamais vérifiés) et masquait un échec de Kafka, que Spark révélait ensuite par un timeout.
& powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\start-kafka.ps1") 2>$null | ForEach-Object { "  $_" }
$kafkaOk = ($LASTEXITCODE -eq 0)
if (-not $kafkaOk) { Write-Host "  Kafka KO : le job Spark ne sera pas lance (les services marchent sans Kafka)" -ForegroundColor Red }

Step "3b" "Neo4j (graphe des recommandations produits)"
& powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\start-neo4j.ps1")

Step 4 "Stockage objet S3 du Data Lake (SeaweedFS)"
& powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\start-s3.ps1")

Step 5 "Microservices Python + API du tableau de bord + moteur batch"
$env:BATCH_SCHEDULER_ENABLED = if ($NoBatch) { "false" } else { "true" }   # hérité par le moteur batch
& powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\start-services.ps1")

Step 6 "API gateway NGINX (port 8090)"
& powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\start-gateway.ps1") 2>$null | Select-Object -Last 1

if (-not $NoStreaming -and $kafkaOk) {
    Step 7 "Job Spark Structured Streaming (metriques : http://127.0.0.1:8010/metrics)"
    if (Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match "stream_job.py" }) {
        Write-Host "  deja lance"
    } else {
        Backup-LogFile (Join-Path $root "logs\streaming.log"), (Join-Path $root "logs\streaming.err.log")
        Start-Process -FilePath $python -ArgumentList "data\streaming\stream_job.py" -WorkingDirectory $root -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $root "logs\streaming.log") -RedirectStandardError (Join-Path $root "logs\streaming.err.log")
        Write-Host "  lance (reprise automatique sur checkpoint) - logs\streaming.err.log"
    }
}

Step 8 "Supervision : Prometheus (metriques toutes les 5 s, alertes), Grafana et Jaeger (traces)"
& powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts\start-monitoring.ps1")

Step 9 "Republication de l'etat du stock dans Kafka (resynchronisation)"
& $python -c "import httpx,os; from dotenv import load_dotenv; load_dotenv(r'$root\.env'); t=httpx.post('http://127.0.0.1:8090/api/v1/auth/service-token',headers={'X-API-Key':os.environ['DASHBOARD_SVC_API_KEY']}).json()['access_token']; print('  lignes republiees :', httpx.post('http://127.0.0.1:8090/api/v1/stock/resync',headers={'Authorization':'Bearer '+t}).json()['published'])" 2>$null

if (-not $NoUi) {
    Step 10 "Interface Angular (http://localhost:4200)"
    if (Listening 4200) { Write-Host "  deja lancee" } else {
        Backup-LogFile (Join-Path $root "logs\ui.log")
        Start-Process -FilePath "cmd.exe" -ArgumentList "/c", "`"$env:APPDATA\npm\ng.cmd`" serve --port 4200 > ..\logs\ui.log 2>&1" `
            -WorkingDirectory (Join-Path $root "ui") -WindowStyle Hidden
        Write-Host "  lancee (compilation ~10 s)"
    }
}

Write-Host "`nPlateforme demarree." -ForegroundColor Green
Write-Host "  Interface      http://localhost:4200"
Write-Host "  API gateway    http://localhost:8090/api/v1/..."
Write-Host "  Swagger        http://127.0.0.1:8001/docs (commandes)  8002 (stock)  8003 (paiement)  8005 (auth)  8006 (dashboard)"
Write-Host "  GraphQL        http://127.0.0.1:8004/v1/graphql"
Write-Host "  Recommandations http://127.0.0.1:8007/docs  (graphe : Neo4j Browser http://127.0.0.1:7474)"
Write-Host "  Moteur batch   http://127.0.0.1:8008/docs  (jobs : platform\batch\jobs.yaml ; -NoBatch = manuel seulement)"
Write-Host "  Grafana        http://127.0.0.1:3000/d/qallaline-plateforme"
Write-Host "  Prometheus     http://127.0.0.1:9090/alerts"
Write-Host "  Jaeger         http://127.0.0.1:16686 (traces OpenTelemetry)"
Write-Host "  Trafic simule  .venv\Scripts\python data\producer\simulator.py"
