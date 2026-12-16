# Lance le stockage objet S3 du Data Lake : SeaweedFS (compatible S3), API S3 sur http://127.0.0.1:9000
# MinIO ne publie plus de binaires (410 Gone) → SeaweedFS, voir docs\adr\ADR-004.
# Ports déplacés : le port volume par défaut (8080) est déjà pris sur ce poste.
$root  = Split-Path -Parent $PSScriptRoot
$weed  = Join-Path $root "tools\seaweedfs\weed.exe"
$tools = "C:\Users\ASUS\mit-tools"
$data  = "$tools\seaweed-data"
$s3cfg = "$tools\s3-identities.json"   # hors du dépôt : contient la clé secrète
New-Item -ItemType Directory -Force $data | Out-Null

# Identités S3 générées depuis .env (jamais écrites dans le projet)
$envFile = Get-Content (Join-Path $root ".env") | Where-Object { $_ -match "^\s*S3_(ACCESS|SECRET)_KEY=" }
$vars = @{}; foreach ($l in $envFile) { $k, $v = $l -split "=", 2; $vars[$k.Trim()] = $v.Trim() }
@{
    identities = @(@{
        name        = "lakehouse"
        credentials = @(@{ accessKey = $vars["S3_ACCESS_KEY"]; secretKey = $vars["S3_SECRET_KEY"] })
        actions     = @("Admin", "Read", "List", "Tagging", "Write")
    })
} | ConvertTo-Json -Depth 5 | Out-File -Encoding ascii $s3cfg

if (Get-NetTCPConnection -LocalPort 9000 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "S3 deja lance sur http://127.0.0.1:9000"; exit 0
}
$args = @(
    "server", "-dir=$data", "-ip=127.0.0.1", "-ip.bind=127.0.0.1",
    "-master.port=19333", "-master.volumeSizeLimitMB=512", "-volume.port=18080", "-volume.max=20",
    "-filer", "-filer.port=18888",
    "-s3", "-s3.port=9000", "-s3.config=$s3cfg"
)
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null
. (Join-Path $PSScriptRoot "log-archive.ps1")
Backup-LogFile (Join-Path $root "logs\seaweedfs.log"), (Join-Path $root "logs\seaweedfs.err.log")
Start-Process -FilePath $weed -ArgumentList $args -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $root "logs\seaweedfs.log") -RedirectStandardError (Join-Path $root "logs\seaweedfs.err.log")
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    if (Get-NetTCPConnection -LocalPort 9000 -State Listen -ErrorAction SilentlyContinue) { break }
}
if (Get-NetTCPConnection -LocalPort 9000 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "S3 pret : http://127.0.0.1:9000"
} else {
    Write-Host "S3 n'a pas demarre : voir logs\seaweedfs.err.log"; exit 1
}
