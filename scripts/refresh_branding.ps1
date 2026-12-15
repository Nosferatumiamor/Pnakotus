# Copie les visuels depuis D:\005-GIT (ou le dossier parent du repo) et régénère les .ico
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Parent = Split-Path -Parent $Root
$Assets = Join-Path $Root "assets"
New-Item -ItemType Directory -Force -Path $Assets | Out-Null

$map = @{
    "Pnak-logo2.png"    = "splash.png"
    "Pnak-icon2.png"    = "icon.png"
    "Pnak-icon.png"     = "launcher-icon.png"
}

foreach ($srcName in $map.Keys) {
    $src = Join-Path $Parent $srcName
    if (Test-Path $src) {
        Copy-Item $src (Join-Path $Assets $map[$srcName]) -Force
        Write-Host "Copie : $srcName -> assets\$($map[$srcName])"
    }
}

& "$Root\.venv\Scripts\python.exe" -c @"
from pathlib import Path
from PIL import Image

assets = Path(r'$Assets')
pairs = [('icon.png', 'icon.ico'), ('launcher-icon.png', 'launcher.ico')]
for src, dst in pairs:
    p = assets / src
    if not p.is_file():
        continue
    img = Image.open(p).convert('RGBA')
    img.save(assets / dst, format='ICO', sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print(f'ICO : {dst}')
"@

& "$PSScriptRoot\create_launcher_shortcut.ps1"
