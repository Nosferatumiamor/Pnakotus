# Installation de Pnakotus (Windows) — lancée par « Installer Pnakotus.bat » à la racine.
#
# Installeur léger : le dépôt ne contient que le code ; Python, les bibliothèques, les outils et les modèles
# sont téléchargés ici, depuis leurs sources officielles, à des versions figées (empreintes vérifiées quand
# elles sont publiées). Relancer l'installeur reprend là où il s'était arrêté.
#
#   .\scripts\install.ps1                       questions interactives (paquets à ajouter)
#   .\scripts\install.ps1 -Packs video,comics   sans question
#   .\scripts\install.ps1 -All                  tous les paquets
param(
    [string]$Packs = "",
    [switch]$All,
    [switch]$SkipPython,
    [switch]$SkipTools,
    [switch]$NoShortcuts
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest est 10x plus lent avec la barre de progression
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Log = Join-Path $Root "install.log"
Start-Transcript -Path $Log -Append | Out-Null

function Step($text) { Write-Host ""; Write-Host ">>> $text" -ForegroundColor Yellow }

Write-Host ""
Write-Host "  PNAKOTUS — installation" -ForegroundColor Cyan
Write-Host "  Dossier : $Root"
Write-Host "  Journal : $Log"
Write-Host ""

# --- Paquets ------------------------------------------------------------------------------------------
$catalog = [ordered]@{
    "video"  = "Vidéo (TRACE-V) : agrandissement FlashVSR, interpolation RIFE — environ 7 Go"
    "comics" = "BD avancée (TRACE-C) : modèle de vision Gemma, SAM2, gommage MIT — environ 14 Go"
    "office" = "Outils à installer à la main (LibreOffice, Tesseract, Calibre, jbig2) : affiche seulement où les mettre"
}
$chosen = @("core")
if ($All) {
    $chosen += $catalog.Keys
} elseif ($Packs) {
    $chosen += ($Packs -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })
} elseif (-not $SkipTools) {
    Write-Host "Toujours installé : le coeur — images, livres PDF/EPUB, BD (lettrage), documents, texte et"
    Write-Host "bureautique, audio, Paper Data, archives — environ 6 Go (Python, PyTorch, modèles)."
    Write-Host ""
    foreach ($k in $catalog.Keys) {
        $a = Read-Host "Ajouter : $($catalog[$k]) ? [o/N]"
        if ($a -match "^(o|oui|y|yes)$") { $chosen += $k }
    }
}
$packList = ($chosen | Select-Object -Unique) -join ","
Write-Host ""
Write-Host "Paquets : $packList" -ForegroundColor Cyan

$drive = (Get-Item $Root).PSDrive
if ($drive.Free) {
    $freeGb = [math]::Round($drive.Free / 1GB, 1)
    $needGb = 6
    if ($chosen -contains "video") { $needGb += 7 }
    if ($chosen -contains "comics") { $needGb += 14 }
    Write-Host "Espace libre sur $($drive.Name): : $freeGb Go (besoin : environ $needGb Go)"
    if ($freeGb -lt $needGb) {
        Write-Warning "Pas assez de place pour tout installer ici."
        $a = Read-Host "Continuer quand même ? [o/N]"
        if ($a -notmatch "^(o|oui|y|yes)$") { Stop-Transcript | Out-Null; exit 1 }
    }
}

# --- Python 3.10 + venv ---------------------------------------------------------------------------------
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not $SkipPython) {
    Step "Python 3.10"
    if (-not (Test-Path $Py)) {
        $sysPy = $null
        try {
            $sysPy = (& py -3.10 -c "import sys; print(sys.executable)" 2>$null)
            if ($LASTEXITCODE -ne 0) { $sysPy = $null }
        } catch { $sysPy = $null }

        if ($sysPy) {
            Write-Host "Python 3.10 trouvé : $sysPy"
            & py -3.10 -m venv .venv
        } else {
            # Pas de Python 3.10 : uv (Astral) en télécharge un, rangé dans tools\python, sans toucher au système
            $uvDir = Join-Path $Root "tools\uv"
            $uv = Join-Path $uvDir "uv.exe"
            if (-not (Test-Path $uv)) {
                Write-Host "Téléchargement de uv (gestionnaire Python)..."
                $zip = Join-Path $env:TEMP "pnakotus-uv.zip"
                Invoke-WebRequest "https://github.com/astral-sh/uv/releases/download/0.13.15/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip -UseBasicParsing
                $hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
                if ($hash -ne "acd56d3aa1f34368c52f7f5d3230abdf3e17f43247c396c0096821f5219b5c6c") {
                    Remove-Item $zip -Force
                    throw "Empreinte SHA-256 de uv incorrecte : téléchargement refusé."
                }
                New-Item -ItemType Directory -Force $uvDir | Out-Null
                Expand-Archive $zip -DestinationPath $uvDir -Force
                Remove-Item $zip -Force
            }
            $env:UV_PYTHON_INSTALL_DIR = Join-Path $Root "tools\python"
            Write-Host "Installation de Python 3.10 dans tools\python..."
            & $uv venv .venv --python 3.10 --seed --python-preference only-managed
            if ($LASTEXITCODE -ne 0) { throw "uv n'a pas pu créer l'environnement Python." }
        }
    }
    if (-not (Test-Path $Py)) { throw "Environnement Python introuvable : $Py" }

    Step "Bibliothèques Python (PyTorch, interface, codecs) — plusieurs minutes"
    & "$PSScriptRoot\setup.ps1"
}
if (-not (Test-Path $Py)) { throw "Environnement Python introuvable : $Py (relancez sans -SkipPython)" }

# --- Outils et modèles -------------------------------------------------------------------------------
$toolsOk = $true
if (-not $SkipTools) {
    Step "Outils et modèles (grosse session de téléchargement)"
    & $Py "$PSScriptRoot\install_tools.py" --packs $packList
    if ($LASTEXITCODE -ne 0) { $toolsOk = $false }
}

# --- Raccourcis ----------------------------------------------------------------------------------------
if (-not $NoShortcuts) {
    Step "Raccourcis"
    & "$PSScriptRoot\create_launcher_shortcut.ps1" -Desktop -StartMenu
}

Write-Host ""
if ($toolsOk) {
    Write-Host "=== Installation terminée ===" -ForegroundColor Green
} else {
    Write-Host "=== Installation terminée avec des erreurs ===" -ForegroundColor Red
    Write-Host "Certains outils n'ont pas pu être téléchargés (voir plus haut ou install.log)."
    Write-Host "Relancez « Installer Pnakotus.bat » : ce qui est déjà en place est gardé."
}
Write-Host ""
Write-Host "Lancer Pnakotus : double-clic sur « Pnakotus » (Bureau, menu Démarrer, ou Pnakotus.bat ici)."
Write-Host "Les fichiers produits vont dans $Root\OUTPUTS — modifiable dans l'application (ADVANCED)."
Write-Host "Ajouter un paquet plus tard : .\scripts\install.ps1 -SkipPython -Packs video"
Stop-Transcript | Out-Null
if (-not $toolsOk) { exit 1 }
