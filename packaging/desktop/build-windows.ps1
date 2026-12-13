# Build the lfhai desktop application for Windows (run on Windows, or inside a
# Wine/Bottles prefix that has a Windows Python installed).
#
#   powershell -ExecutionPolicy Bypass -File build-windows.ps1
#
# Produces dist\lfhai-desktop.exe (single-file, no console).

$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$spec = Join-Path $root "packaging\desktop\lfhai-desktop.spec"
$out  = Join-Path $root "dist"

$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }

Write-Host ">> installing build tooling"
& $python -m pip install --quiet --upgrade pyinstaller

Write-Host ">> building single-file exe"
& $python -m PyInstaller --noconfirm --clean --distpath $out --workpath (Join-Path $out "build-win") $spec

$exe = Join-Path $out "lfhai-desktop.exe"
if (-not (Test-Path $exe)) { throw "build failed: $exe not found" }
Write-Host ">> done: $exe"
Write-Host ">> running headless selftest against the local hub"
& $exe --selftest
