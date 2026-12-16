# Lance les microservices Python en arriere-plan (sans Docker). Logs JSON dans logs\<service>.log
# Usage : powershell -ExecutionPolicy Bypass -File scripts\start-services.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$logs = Join-Path $root "logs"
New-Item -ItemType Directory -Force $logs | Out-Null
. (Join-Path $PSScriptRoot "log-archive.ps1")   # ancien journal archivé avant chaque lancement (14 jours)
Remove-OldLogArchive $logs

# nom = @(port, dossier)
$services = [ordered]@{
    "auth-service"      = @(8005, "services\auth-service")
    "inventory-service" = @(8002, "services\inventory-service")
    "payment-service"   = @(8003, "services\payment-service")
    "catalog-service"   = @(8004, "services\catalog-service")
    "orders-service"    = @(8001, "services\orders-service")
    "dashboard-api"     = @(8006, "data\dashboard-api")
    "recommendation-service" = @(8007, "services\recommendation-service")   # bonus : graphe Neo4j
    "batch-engine"      = @(8008, "services\batch-engine")             # ordonnanceur des traitements par lots
}

foreach ($name in $services.Keys) {
    $port, $folder = $services[$name]
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        Write-Host "$name deja lance sur le port $port"; continue
    }
    Backup-LogFile (Join-Path $logs "$name.log"), (Join-Path $logs "$name.err.log")
    Start-Process -FilePath $python -WorkingDirectory (Join-Path $root $folder) -WindowStyle Hidden `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$port" `
        -RedirectStandardOutput (Join-Path $logs "$name.log") -RedirectStandardError (Join-Path $logs "$name.err.log")
}

Start-Sleep -Seconds 5
foreach ($name in $services.Keys) {
    $port = $services[$name][0]
    try {
        Invoke-RestMethod "http://127.0.0.1:$port/health" -TimeoutSec 3 | Out-Null
        Write-Host ("[OK]  {0,-22} http://127.0.0.1:{1}/docs" -f $name, $port)
    } catch {
        Write-Host ("[KO]  {0,-22} :{1}  (voir logs\{0}.err.log)" -f $name, $port)
    }
}
