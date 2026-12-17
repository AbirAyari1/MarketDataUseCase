# Lance Kafka 4.4 (KRaft, sans Docker) et crée les topics de la plateforme.
# Kafka est installé hors du projet (C:\Users\ASUS\mit-tools\kafka) : ses scripts .bat ne supportent pas
# les espaces du chemin "Data Use Case".
# Code de sortie : 0 si Kafka répond sur 127.0.0.1:9092 et que les 3 topics existent, 1 sinon.
$ErrorActionPreference = "Continue"   # Java écrit des avertissements sur stderr
$root  = Split-Path -Parent $PSScriptRoot
$tools = "C:\Users\ASUS\mit-tools"
$bin   = "$tools\kafka\bin\windows"
$conf  = "$tools\server.properties"
$data  = "$tools\kafka-data"
$log   = "$tools\kafka-console.log"

function Listening { [bool](Get-NetTCPConnection -LocalPort 9092 -State Listen -ErrorAction SilentlyContinue) }

# Java 17 relu depuis la config machine (un terminal ouvert avant l'installation ne le connaît pas).
$env:JAVA_HOME = [Environment]::GetEnvironmentVariable("JAVA_HOME", "Machine").TrimEnd("\")
$env:Path = "$env:JAVA_HOME\bin;$env:Path"
# Le script officiel réserve 1 Go d'office (et appelle wmic, absent de Windows 11 récent) : 512 Mo suffisent ici.
$env:KAFKA_HEAP_OPTS = "-Xmx512M -Xms512M"

Copy-Item (Join-Path $root "platform\kafka\server.properties") $conf -Force

if (-not (Test-Path "$data\meta.properties")) {
    $clusterId = (cmd /c "`"$bin\kafka-storage.bat`" random-uuid 2>nul" | Select-Object -Last 1).Trim()
    cmd /c "`"$bin\kafka-storage.bat`" format --standalone -t $clusterId -c `"$conf`" 2>nul"
    Write-Host "stockage Kafka formaté (cluster $clusterId)"
}

if (Listening) {
    Write-Host "Kafka deja lance sur 127.0.0.1:9092"
} else {
    # Kafka crée ses instantanés de métadonnées en lecture seule ; Windows refuse alors de supprimer ceux qu'il a
    # marqués « .deleted » et Kafka s'arrête au démarrage (AccessDeniedException). On retire l'attribut, il les supprime.
    Get-ChildItem "$data\__cluster_metadata-0" -Filter "*.checkpoint.deleted" -ErrorAction SilentlyContinue |
        ForEach-Object { $_.IsReadOnly = $false }
    # cmd /c retire la première et la dernière guillemet de la ligne : sans la paire extérieure, il coupe le
    # chemin du .bat et la redirection, Kafka ne démarre pas et aucun log n'est écrit.
    Start-Process -FilePath cmd.exe -WindowStyle Hidden `
        -ArgumentList "/c", "`"`"$bin\kafka-server-start.bat`" `"$conf`" > `"$log`" 2>&1`""
    Write-Host "demarrage de Kafka..."
    for ($i = 0; $i -lt 45 -and -not (Listening); $i++) { Start-Sleep -Seconds 2 }
    if (-not (Listening)) {
        Write-Host "Kafka n'a pas demarre : voir $log" -ForegroundColor Red
        Get-Content $log -Tail 5 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" }
        exit 1
    }
}

# topic                 partitions   clé de partitionnement
$topics = @(
    @{ name = "order-events";       partitions = 3 },   # order_id
    @{ name = "clickstream-events"; partitions = 6 },   # session_id (le flux le plus volumineux)
    @{ name = "stock-events";       partitions = 3 }    # warehouse_id (un entrepôt = une partition)
)
$env:KAFKA_HEAP_OPTS = "-Xmx128M"
$existing = cmd /c "`"$bin\kafka-topics.bat`" --bootstrap-server 127.0.0.1:9092 --list 2>nul"
foreach ($t in $topics) {
    if ($existing -notcontains $t.name) {
        cmd /c "`"$bin\kafka-topics.bat`" --bootstrap-server 127.0.0.1:9092 --create --if-not-exists --topic $($t.name) --partitions $($t.partitions) --replication-factor 1 2>nul" | Out-Null
        Write-Host "topic cree : $($t.name) ($($t.partitions) partitions)"
    }
}
$existing = cmd /c "`"$bin\kafka-topics.bat`" --bootstrap-server 127.0.0.1:9092 --list 2>nul"
$missing = $topics | Where-Object { $existing -notcontains $_.name } | ForEach-Object { $_.name }
if ($missing) {
    Write-Host "topics absents : $($missing -join ', ')" -ForegroundColor Red; exit 1
}
Write-Host "Kafka pret sur 127.0.0.1:9092 (topics : $(($topics | ForEach-Object { $_.name }) -join ', '))"
exit 0
