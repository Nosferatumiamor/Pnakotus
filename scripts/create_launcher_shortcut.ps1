# Raccourci « Pnakotus » avec son icône (un .bat ne peut pas avoir d'icône), sans fenêtre de console.
#   -Desktop    aussi sur le Bureau
#   -StartMenu  aussi dans le menu Démarrer
param(
    [switch]$Desktop,
    [switch]$StartMenu
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Ico = Join-Path $Root "assets\launcher.ico"
$Vbs = Join-Path $Root "scripts\launch.vbs"

if (-not (Test-Path $Vbs)) {
    Write-Warning "scripts\launch.vbs introuvable."
    exit 1
}

$targets = @(Join-Path $Root "Pnakotus.lnk")
if ($Desktop) { $targets += Join-Path ([Environment]::GetFolderPath("Desktop")) "Pnakotus.lnk" }
if ($StartMenu) { $targets += Join-Path ([Environment]::GetFolderPath("Programs")) "Pnakotus.lnk" }

$Wsh = New-Object -ComObject WScript.Shell
foreach ($lnk in $targets) {
    $Sc = $Wsh.CreateShortcut($lnk)
    $Sc.TargetPath = Join-Path $env:WINDIR "System32\wscript.exe"
    $Sc.Arguments = "`"$Vbs`""
    $Sc.WorkingDirectory = $Root
    if (Test-Path $Ico) { $Sc.IconLocation = "$Ico,0" }
    $Sc.Description = "Pnakotus — compression générative pour l'archivage"
    $Sc.Save()
    Write-Host "Raccourci : $lnk"
}
