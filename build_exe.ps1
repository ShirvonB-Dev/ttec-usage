# Builds "dist\TTEC Usage.exe" - a single-file Windows app.
# Usage (from this folder):  powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .\.venv\Scripts\python.exe)) {
    Write-Host "Creating build environment (.venv)..."
    python -m venv .venv
}
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet -r requirements-app.txt pyinstaller

& $py -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name "TTEC Usage" `
    --add-data "ui;ui" `
    ttec_app.py

Write-Host ""
Write-Host "Built: $PSScriptRoot\dist\TTEC Usage.exe"
