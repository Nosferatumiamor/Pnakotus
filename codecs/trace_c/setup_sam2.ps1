# Installe SAM 2.1 pour TRACE-C (segmentation bulles)
$ErrorActionPreference = "Stop"
$Repo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$Sam2 = Join-Path $Repo "tools\sam2"
$VenvPy = Join-Path $Repo ".venv\Scripts\python.exe"
$Ckpt = Join-Path $Sam2 "checkpoints\sam2.1_hiera_small.pt"

if (-not (Test-Path $Sam2)) {
    git clone --depth 1 https://github.com/facebookresearch/sam2.git $Sam2
}

& $VenvPy -m pip install -e $Sam2

New-Item -ItemType Directory -Force -Path (Join-Path $Sam2 "checkpoints") | Out-Null
if (-not (Test-Path $Ckpt)) {
    Write-Host "Téléchargement checkpoint sam2.1_hiera_small.pt …"
    Invoke-WebRequest `
        -Uri "https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_small.pt" `
        -OutFile $Ckpt
}

& $VenvPy -c "from sam2.build_sam import build_sam2; from sam2.sam2_image_predictor import SAM2ImagePredictor; import torch; p=r'$Ckpt'; c=r'$Sam2\sam2\configs\sam2.1\sam2.1_hiera_s.yaml'; SAM2ImagePredictor(build_sam2(c,p,device='cpu')); print('SAM2 OK')"

Write-Host "SAM2 prêt : $Ckpt"
