# Lance (ou recharge) la gateway NGINX sur http://localhost:8090 avec gateway\nginx.conf
# NGINX est lancé depuis son dossier avec un chemin relatif : le chemin du projet contient des espaces.
$root = Split-Path -Parent $PSScriptRoot
$prefix = Join-Path $root "tools\nginx"
$conf = "../../gateway/nginx.conf"
Push-Location $prefix
try {
    & .\nginx.exe -c $conf -t
    if ($LASTEXITCODE -ne 0) { Write-Host "configuration invalide"; exit 1 }
    if (Get-Process nginx -ErrorAction SilentlyContinue) {
        & .\nginx.exe -c $conf -s reload
        Write-Host "gateway rechargee : http://localhost:8090"
    } else {
        Start-Process -FilePath (Join-Path $prefix "nginx.exe") -ArgumentList "-c", $conf -WorkingDirectory $prefix -WindowStyle Hidden
        Write-Host "gateway lancee : http://localhost:8090"
    }
} finally {
    Pop-Location
}
