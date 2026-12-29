$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Host "[setup] Creating Python virtual environment (.venv)..." -ForegroundColor Cyan
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -3 -m venv .venv
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        python -m venv .venv
    } else {
        Write-Error "Python 3 not found. Install Python 3.11+ from https://python.org"
        exit 1
    }
    Write-Host "[setup] Installing dependencies..." -ForegroundColor Cyan
    & $venvPython -m pip install -r requirements.txt
}

& $venvPython scripts\setup_env.py
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[run] Starting Reddit Auto AI Bot (Ctrl+C to stop)..." -ForegroundColor Green
& $venvPython main.py
