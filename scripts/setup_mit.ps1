# Installe manga-image-translator pour TRACE-C (--tipex-mode mit)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Mit = Join-Path $Root "tools\manga-image-translator"
$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Mit)) {
    Write-Host "Clone MIT dans tools/manga-image-translator d'abord."
    exit 1
}

Write-Host "Installation deps MIT dans le venv Pnakotus (peut prendre plusieurs minutes)..."
& $VenvPy -m pip install -r (Join-Path $Mit "requirements.txt")

Write-Host ""
Write-Host "OK. Test rapide :"
Write-Host "  $VenvPy -m manga_translator --help"
Write-Host "  (depuis $Mit, avec PYTHONPATH=$Mit)"
Write-Host ""
Write-Host "Encode TRACE-C :"
Write-Host "  $VenvPy codecs\trace_c\trace_c.py encode test\BD\PlancheS_59.jpg --text-dir test\BD\003\text_extract --tipex-mode mit --out test\BD\encoded_mit"
