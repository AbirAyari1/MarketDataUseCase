# Démonstration EXPLAIN avant/après index et élagage des partitions -> docs\explain-results.txt
$root = Split-Path -Parent $PSScriptRoot
$vars = @{}; Get-Content (Join-Path $root ".env") | Where-Object { $_ -match "^\s*PG_" } | ForEach-Object { $k, $v = $_ -split "=", 2; $vars[$k.Trim()] = $v.Trim() }
$env:PGPASSWORD = $vars["PG_ADMIN_PASSWORD"]; $env:PGCLIENTENCODING = "UTF8"
$out = Join-Path $root "docs\explain-results.txt"
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -U $vars["PG_ADMIN_USER"] -h $vars["PG_HOST"] -d $vars["PG_DATABASE"] `
    -f (Join-Path $root "db\demo\explain_demo.sql") -o $out
Write-Host "resultats : $out"
