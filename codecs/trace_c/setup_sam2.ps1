# Installe SAM 2.1 pour TRACE-C (segmentation bulles)
$ErrorActionPreference = "Stop"
$Repo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$Sam2 = Join-Path $Repo "tools\sam2"
$VenvPy = Join-Path $Repo ".venv\Scripts\python.exe"
$Ckpt = Join-Path $Sam2 "checkpoints\sam2.1_hiera_small.pt"

if (-not (Test-Path (Join-Path $Sam2 "setup.py"))) {
    # Sans git : archive du dépôt à un commit figé
    $Ref = "2b90b9f5ceec907a1c18123530e92e794ad901a4"
    $zip = Join-Path $env:TEMP "pnakotus-sam2.zip"
    $tmp = Join-Path $env:TEMP "pnakotus-sam2"
    Write-Host "Téléchargement de SAM2 ($($Ref.Substring(0,10)))…"
    Invoke-WebRequest "https://codeload.github.com/facebookresearch/sam2/zip/$Ref" -OutFile $zip -UseBasicParsing
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
    Expand-Archive $zip -DestinationPath $tmp -Force
    $inner = Get-ChildItem $tmp -Directory | Select-Object -First 1
    New-Item -ItemType Directory -Force -Path (Split-Path $Sam2 -Parent) | Out-Null
    if (Test-Path $Sam2) { Remove-Item $Sam2 -Recurse -Force }
    Move-Item $inner.FullName $Sam2
    Remove-Item $zip, $tmp -Recurse -Force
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
