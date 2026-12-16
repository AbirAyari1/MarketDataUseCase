# Lance Prometheus (http://127.0.0.1:9090) et Grafana (http://127.0.0.1:3000), sans Docker.
# Binaires dans C:\Users\ASUS\mit-tools (prometheus 3.16, grafana 13.3), configuration dans platform\.
#   powershell -ExecutionPolicy Bypass -File scripts\start-monitoring.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$tools = "C:\Users\ASUS\mit-tools"
New-Item -ItemType Directory -Force (Join-Path $root "logs"), "$tools\prometheus-data", "$tools\grafana-data" | Out-Null

. (Join-Path $PSScriptRoot "log-archive.ps1")

function Listening($port) { [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) }

# --- Prometheus : collecte toutes les 5 s, règles « service dégradé » (platform\prometheus\alerts.yml)
if (Listening 9090) { Write-Host "  Prometheus deja lance" } else {
    Backup-LogFile (Join-Path $root "logs\prometheus.log"), (Join-Path $root "logs\prometheus.out.log")
    Start-Process -FilePath "$tools\prometheus\prometheus.exe" -WindowStyle Hidden -WorkingDirectory (Join-Path $root "platform\prometheus") `
        -ArgumentList "--config.file=prometheus.yml", "--storage.tsdb.path=$tools\prometheus-data", "--storage.tsdb.retention.time=7d",
                      "--web.listen-address=127.0.0.1:9090", "--web.enable-lifecycle" `
        -RedirectStandardError (Join-Path $root "logs\prometheus.log") -RedirectStandardOutput (Join-Path $root "logs\prometheus.out.log")
    Write-Host "  Prometheus lance : http://127.0.0.1:9090 (cibles : /targets, alertes : /alerts)"
}

# --- Grafana : mot de passe admin lu dans .env (GRAFANA_ADMIN_PASSWORD), jamais dans le dépôt
if (Listening 3000) { Write-Host "  Grafana deja lance" } else {
    $envFile = Join-Path $root ".env"
    $line = Select-String -Path $envFile -Pattern '^GRAFANA_ADMIN_PASSWORD=(.+)$' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($line) { $password = $line.Matches[0].Groups[1].Value.Trim() } else {
        $bytes = New-Object byte[] 18; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $password = [Convert]::ToBase64String($bytes) -replace '[+/=]', 'x'
        Add-Content -Path $envFile -Value "`n# --- Grafana (compte admin local, genere par scripts\start-monitoring.ps1)`nGRAFANA_ADMIN_PASSWORD=$password" -Encoding utf8
        Write-Host "  mot de passe admin Grafana genere dans .env (GRAFANA_ADMIN_PASSWORD)"
    }
    $env:QALLALINE_ROOT = $root -replace '\\', '/'
    $env:GF_SECURITY_ADMIN_PASSWORD = $password
    $env:GF_PATHS_DATA = "$tools\grafana-data"
    $env:GF_PATHS_LOGS = Join-Path $root "logs\grafana"
    $env:GF_PATHS_PLUGINS = "$tools\grafana-data\plugins"
    $env:GF_PATHS_PROVISIONING = Join-Path $root "platform\grafana\provisioning"
    $env:GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH = Join-Path $root "platform\grafana\dashboards\plateforme.json"
    Backup-LogFile (Join-Path $root "logs\grafana.err.log"), (Join-Path $root "logs\grafana.out.log")
    Start-Process -FilePath "$tools\grafana\bin\grafana.exe" -WindowStyle Hidden -WorkingDirectory "$tools\grafana" `
        -ArgumentList "server", "--homepath", "`"$tools\grafana`"", "--config", "`"$(Join-Path $root 'platform\grafana\grafana.ini')`"" `
        -RedirectStandardError (Join-Path $root "logs\grafana.err.log") -RedirectStandardOutput (Join-Path $root "logs\grafana.out.log")
    Write-Host "  Grafana lance : http://127.0.0.1:3000/d/qallaline-plateforme (consultation sans compte)"
}

# --- Jaeger : traces OpenTelemetry des services (OTLP 127.0.0.1:4318), interface http://127.0.0.1:16686
if (Listening 16686) { Write-Host "  Jaeger deja lance" } else {
    Backup-LogFile (Join-Path $root "logs\jaeger.log"), (Join-Path $root "logs\jaeger.out.log")
    Start-Process -FilePath "$tools\jaeger\jaeger.exe" -WindowStyle Hidden -WorkingDirectory $root `
        -ArgumentList "--config=file:platform/jaeger/config.yaml" `
        -RedirectStandardError (Join-Path $root "logs\jaeger.log") -RedirectStandardOutput (Join-Path $root "logs\jaeger.out.log")
    Write-Host "  Jaeger lance : http://127.0.0.1:16686 (traces OpenTelemetry)"
}
