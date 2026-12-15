$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "Pnakotus — installation dans $Root"

if (-not (Test-Path ".venv")) {
    # Python 3.10 : version avec laquelle les codecs ont été mesurés
    py -3.10 -m venv .venv
    if ($LASTEXITCODE -ne 0) { Write-Error "Python 3.10 introuvable : installez-le depuis python.org (3.10.x, 64 bits)" }
}

& ".\.venv\Scripts\Activate.ps1"
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip
function pip { & "$Root\.venv\Scripts\python.exe" -m pip @args }

Write-Host "Etape 1/2 — torch (CUDA ou CPU) — peut prendre plusieurs minutes..."
$useCuda = $false
try {
    $null = & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null
    if ($LASTEXITCODE -eq 0) { $useCuda = $true }
} catch { }

if ($useCuda) {
    $gpuName = (& nvidia-smi --query-gpu=name --format=csv,noheader | Select-Object -First 1).Trim()
    Write-Host "GPU NVIDIA detecte : $gpuName — installation torch CUDA (cu124)"
    pip install torch==2.6.0 torchvision==0.21.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124
} else {
    Write-Host "Pas de GPU NVIDIA — installation torch CPU"
    pip install torch==2.6.0 torchvision==0.21.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cpu
}

Write-Host "Etape 2/2 — interface + codecs (versions de reference : constraints.txt)..."
pip install -r requirements.txt -c constraints.txt

if ($LASTEXITCODE -ne 0) { throw "Échec de l'installation des bibliothèques Python (voir plus haut)." }
Write-Host "Bibliothèques Python installées."
