# PyTorch avec CUDA pour TRACE-I / SAM2 / Surya / EasyOCR (NVIDIA requis)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
& ".\.venv\Scripts\Activate.ps1"

$nvidia = $false
try {
    $null = & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null
    if ($LASTEXITCODE -eq 0) { $nvidia = $true }
} catch { }

if (-not $nvidia) {
    Write-Warning "Aucun GPU NVIDIA detecte (nvidia-smi). Gardez torch CPU ou installez les drivers NVIDIA."
    exit 1
}

$gpuName = (& nvidia-smi --query-gpu=name --format=csv,noheader | Select-Object -First 1).Trim()
Write-Host "GPU detecte : $gpuName"
Write-Host "Installation PyTorch CUDA 12.4 (cu124)…"

pip uninstall torch torchvision torchaudio -y 2>$null
pip install torch==2.6.0 torchvision==0.21.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124

Write-Host ""
Write-Host "Verification :"
& ".\.venv\Scripts\python.exe" -c @"
import torch
print('torch:', torch.__version__)
print('cuda:', torch.cuda.is_available())
if torch.cuda.is_available():
    print('device:', torch.cuda.get_device_name(0))
    print('VRAM:', round(torch.cuda.get_device_properties(0).total_memory / 1e9, 1), 'Go')
else:
    raise SystemExit('CUDA toujours indisponible apres installation')
"@

Write-Host ""
Write-Host "OK — TRACE-I, SAM2, Surya et EasyOCR utiliseront le GPU au prochain lancement de Pnakotus."
Write-Host "VLM (Gemma) : llama-server deja configure GPU via scripts\setup_vlm.ps1"
