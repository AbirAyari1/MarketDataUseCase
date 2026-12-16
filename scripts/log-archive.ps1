# Archive des journaux, chargée par les scripts de lancement (". scripts\log-archive.ps1").
# Start-Process -RedirectStandardOutput ÉCRASE le fichier : sans archive, un redémarrage efface les traces de la
# session précédente (c'est ce qui a empêché d'enquêter sur la commande 402010). Avant chaque lancement, l'ancien
# journal est déplacé dans logs\archive\<nom>_<date de dernière écriture>.log.
# Rétention : 14 jours (LOG_RETENTION_DAYS) ; les journaux contiennent des identifiants d'utilisateurs, donc des
# données personnelles (pseudonymes) : on ne les garde pas plus longtemps que l'enquête n'en a besoin (RGPD, art. 5.1.e).

$LogRetentionDays = if ($env:LOG_RETENTION_DAYS) { [int]$env:LOG_RETENTION_DAYS } else { 14 }

function Backup-LogFile([string[]]$Paths) {
    foreach ($path in $Paths) {
        $item = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
        if (-not $item -or $item.Length -eq 0) { continue }
        $archive = Join-Path $item.DirectoryName "archive"
        New-Item -ItemType Directory -Force $archive | Out-Null
        $name = "{0}_{1:yyyyMMdd-HHmmss}{2}" -f $item.BaseName, $item.LastWriteTime, $item.Extension
        try { Move-Item -LiteralPath $item.FullName -Destination (Join-Path $archive $name) -Force -ErrorAction Stop }
        catch { Write-Host "  journal $($item.Name) non archive (encore ouvert par un programme ?)" -ForegroundColor Yellow }
    }
}

function Remove-OldLogArchive([string]$LogDir) {
    $archive = Join-Path $LogDir "archive"
    if (-not (Test-Path $archive)) { return }
    Get-ChildItem $archive -File | Where-Object LastWriteTime -lt (Get-Date).AddDays(-$LogRetentionDays) |
        Remove-Item -Force -ErrorAction SilentlyContinue
}
