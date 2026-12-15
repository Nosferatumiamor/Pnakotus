# Installe llama-server (llama.cpp CUDA) + modeles Gemma 4 E2B pour VLM TRACE-C
param(
    [switch]$SkipModels,
    [switch]$CpuOnly
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Dest = Join-Path $Root "tools\llama.cpp"
$VlmDir = Join-Path $Root "tools\vlm"
New-Item -ItemType Directory -Force -Path $Dest, $VlmDir | Out-Null

function Find-LlamaServer {
    param([string]$Dir)
    $names = @("llama-server.exe", "llama-server")
    foreach ($name in $names) {
        $hit = Get-ChildItem -Path $Dir -Filter $name -Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

function Install-LlamaCudaBuild {
    param([string]$Tag, [string]$Base, [string]$Tmp)
    $variants = @()
    if (-not $CpuOnly) {
        $variants += "llama-$Tag-bin-win-cuda-12.4-x64.zip"
        $variants += "cudart-llama-bin-win-cuda-12.4-x64.zip"
        $variants += "llama-$Tag-bin-win-cuda-13.3-x64.zip"
        $variants += "cudart-llama-bin-win-cuda-13.3-x64.zip"
    }
    $variants += "llama-$Tag-bin-win-cpu-x64.zip"

    $cudaVer = $null
    $i = 0
    while ($i -lt $variants.Count) {
        $zip = $variants[$i]
        $isCuda = $zip -match "cuda"
        if ($isCuda -and $cudaVer -and ($zip -notmatch $cudaVer)) {
            $i++
            continue
        }
        try {
            Write-Host "  -> $zip"
            $out = Join-Path $Tmp $zip
            Invoke-WebRequest -Uri "$Base/$zip" -OutFile $out
            Expand-Archive -Path $out -DestinationPath $Dest -Force
            if ($isCuda) {
                if ($zip -match "cuda-([\d.]+)") { $cudaVer = $Matches[1] }
            }
        } catch {
            Write-Warning "  indisponible : $zip ($($_.Exception.Message))"
        }
        $i++
    }
}

$Exe = Join-Path $Dest "llama-server.exe"
if (-not (Test-Path $Exe)) {
    Write-Host "Telechargement llama.cpp (release GitHub, build GPU si possible)..."
    $tag = (Invoke-RestMethod "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest").tag_name
    $base = "https://github.com/ggml-org/llama.cpp/releases/download/$tag"
    $tmp = Join-Path $env:TEMP "pnakotus-llama-$tag"
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    try {
        Install-LlamaCudaBuild -Tag $tag -Base $base -Tmp $tmp
    } finally {
        Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    }

    $found = Find-LlamaServer -Dir $Dest
    if ($found -and $found -ne $Exe) {
        Copy-Item -Force $found $Exe
        Write-Host "llama-server copie vers $Exe"
    }
}

if (Test-Path $Exe) {
    Write-Host "llama-server : $Exe"
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Exe --version 2>&1 | ForEach-Object { Write-Host $_ }
    $ErrorActionPreference = $prevEap
} else {
    Write-Warning "llama-server introuvable apres installation."
}

$Repo = "ggml-org/gemma-4-E2B-it-GGUF"
$Quant = "Q8_0"
$ModelFile = "gemma-4-E2B-it-$Quant.gguf"
$MmprojFile = "mmproj-gemma-4-E2B-it-$Quant.gguf"
$ModelPath = Join-Path $VlmDir $ModelFile
$MmprojPath = Join-Path $VlmDir $MmprojFile
$CanonModel = Join-Path $VlmDir "gemma-4-e2b-it.gguf"
$CanonMmproj = Join-Path $VlmDir "mmproj-gemma-4-e2b.gguf"

function Ensure-Link {
    param([string]$Target, [string]$Link)
    if (-not (Test-Path $Target)) { return }
    if (Test-Path $Link) { return }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    cmd /c mklink /H $Link $Target 2>$null | Out-Null
    if (-not (Test-Path $Link)) {
        cmd /c mklink $Link $Target 2>$null | Out-Null
    }
    $ErrorActionPreference = $prevEap
    if (-not (Test-Path $Link)) {
        Write-Host "  (alias optionnel non cree, fichier principal OK : $Target)"
    }
}

if (-not $SkipModels) {
    $expectedModel = 4967494592
    $expectedMmproj = 557367776
    if ((Test-Path $ModelPath) -and (Get-Item $ModelPath).Length -lt ($expectedModel * 0.99)) {
        Write-Warning "Fichier partiel detecte, reprise du download : $ModelFile"
        Remove-Item -Force $ModelPath -ErrorAction SilentlyContinue
    }
    if ((Test-Path $MmprojPath) -and (Get-Item $MmprojPath).Length -lt ($expectedMmproj * 0.99)) {
        Write-Warning "Fichier partiel detecte, reprise du download : $MmprojFile"
        Remove-Item -Force $MmprojPath -ErrorAction SilentlyContinue
    }

    $needModel = -not (Test-Path $ModelPath)
    $needMmproj = -not (Test-Path $MmprojPath)
    if ($needModel -or $needMmproj) {
        Write-Host ""
        Write-Host "Telechargement Gemma 4 E2B ($Quant) depuis Hugging Face..."
        Write-Host "Licence Google Gemma: connectez-vous a HF si le download echoue (hf login)."
        $py = Join-Path $Root ".venv\Scripts\python.exe"
        $dlScript = Join-Path $Root "scripts\download_vlm_models.py"
        if ((Test-Path $py) -and (Test-Path $dlScript)) {
            & $py $dlScript
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "Echec huggingface_hub - essayez: hf login puis relancez setup_vlm.ps1"
            }
        } else {
            $hf = Get-Command hf -ErrorAction SilentlyContinue
            if ($hf) {
                if ($needModel) { & hf download $Repo $ModelFile --local-dir $VlmDir }
                if ($needMmproj) { & hf download $Repo $MmprojFile --local-dir $VlmDir }
            } else {
                $baseUrl = "https://huggingface.co/$Repo/resolve/main"
                if ($needModel) {
                    Write-Host "  $ModelFile (~4.6 Go)..."
                    curl.exe -L -C - -o $ModelPath "$baseUrl/$ModelFile"
                }
                if ($needMmproj) {
                    Write-Host "  $MmprojFile (~530 Mo)..."
                    curl.exe -L -C - -o $MmprojPath "$baseUrl/$MmprojFile"
                }
            }
        }
    }
    Ensure-Link -Target $ModelPath -Link $CanonModel
    Ensure-Link -Target $MmprojPath -Link $CanonMmproj
}

if ((Test-Path $ModelPath) -and (Test-Path $MmprojPath)) {
    Ensure-Link -Target $ModelPath -Link $CanonModel
    Ensure-Link -Target $MmprojPath -Link $CanonMmproj
    Write-Host ""
    Write-Host "Modeles VLM OK :"
    Write-Host "  $ModelPath"
    Write-Host "  $MmprojPath"
    Write-Host ""
    Write-Host "Test manuel (GPU) :"
    Write-Host "  $Exe --model `"$ModelPath`" --mmproj `"$MmprojPath`" --port 1234 --n-gpu-layers 99 --flash-attn"
    Write-Host ""
    Write-Host "Pnakotus demarre llama-server automatiquement (vlm_auto_start dans ~/.pnakotus/config.json)."
} else {
    Write-Host ""
    Write-Host "Modeles vision manquants. Relancez apres acceptation licence HF :"
    Write-Host "  scripts\setup_vlm.ps1"
    Write-Host ""
    Write-Host "Ou manuellement dans tools\vlm\ :"
    Write-Host "  $ModelFile"
    Write-Host "  $MmprojFile"
}
