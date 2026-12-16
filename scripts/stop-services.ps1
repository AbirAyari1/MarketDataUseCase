# Arrête les microservices lancés par start-services.ps1 (processus qui écoutent sur leurs ports)
$ports = 8001, 8002, 8003, 8004, 8005, 8006, 8007, 8008
foreach ($port in $ports) {
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host "arrêté : port $port (pid $($_.OwningProcess))"
    }
}
