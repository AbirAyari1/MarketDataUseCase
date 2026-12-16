# Lance Neo4j 5.26 Community (graphe des recommandations produits), sans Docker.
# Bolt : 127.0.0.1:7687 (utilisé par recommendation-service) ; Neo4j Browser : http://127.0.0.1:7474
# Neo4j est installé hors du projet (C:\Users\ASUS\mit-tools\neo4j), comme Kafka.
$ErrorActionPreference = "Continue"
$root  = Split-Path -Parent $PSScriptRoot
$home4j = "C:\Users\ASUS\mit-tools\neo4j"
$conf  = "$home4j\conf\neo4j.conf"
$dist  = "$home4j\conf\neo4j.conf.dist"
$log   = Join-Path $root "logs\neo4j.log"
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null

if (Get-NetTCPConnection -LocalPort 7687 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Neo4j deja lance : bolt://127.0.0.1:7687"; exit 0
}

# Java 17 relu depuis la config machine (un terminal ouvert avant l'installation ne le connaît pas).
$env:JAVA_HOME = [Environment]::GetEnvironmentVariable("JAVA_HOME", "Machine").TrimEnd("\")
$env:Path = "$env:JAVA_HOME\bin;$env:Path"
$env:NEO4J_HOME = $home4j

# Configuration = configuration d'origine de Neo4j + réglages du projet (platform\neo4j\neo4j-overrides.conf)
if (-not (Test-Path $dist)) { Copy-Item $conf $dist }
$overrides = Get-Content (Join-Path $root "platform\neo4j\neo4j-overrides.conf") -Encoding UTF8
# UTF-8 sans BOM : Neo4j lit le BOM comme un nom de réglage inconnu et refuse de démarrer
[IO.File]::WriteAllLines($conf, [string[]]((Get-Content $dist -Encoding UTF8) + "" + $overrides), (New-Object Text.UTF8Encoding $false))

# Mot de passe lu dans .env, posé une seule fois avant le premier démarrage (jamais écrit dans le projet)
if (-not (Test-Path "$home4j\data\dbms\auth.ini")) {
    $line = Get-Content (Join-Path $root ".env") | Where-Object { $_ -match "^\s*NEO4J_PASSWORD=" } | Select-Object -First 1
    if (-not $line) { Write-Host "NEO4J_PASSWORD absent de .env" -ForegroundColor Red; exit 1 }
    $password = ($line -split "=", 2)[1].Trim()
    & cmd /c "`"$home4j\bin\neo4j-admin.bat`" dbms set-initial-password `"$password`" 2>&1" | Select-Object -Last 1
}

# « console » garde Neo4j au premier plan d'un cmd caché (le mode service Windows exige les droits admin)
Start-Process -FilePath cmd.exe -WindowStyle Hidden -ArgumentList "/c", "`"`"$home4j\bin\neo4j.bat`" console > `"$log`" 2>&1`""
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 2
    if (Get-NetTCPConnection -LocalPort 7687 -State Listen -ErrorAction SilentlyContinue) { break }
}
if (Get-NetTCPConnection -LocalPort 7687 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Neo4j pret : bolt://127.0.0.1:7687 (navigateur http://127.0.0.1:7474)"
} else {
    Write-Host "Neo4j n'a pas demarre : voir logs\neo4j.log" -ForegroundColor Red; exit 1
}
