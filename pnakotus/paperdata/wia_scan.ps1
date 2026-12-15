<#
  Numérise une page A4 en gris 8 bits sans interface, via WIA (inclus dans Windows) : pas de TWAIN, pas de logiciel du fabricant.

  Exemples :
    .\paperdata-scan.ps1 -List
    .\paperdata-scan.ps1 -Out ..\test-pages\scans\E-600.bmp
    .\paperdata-scan.ps1 -Out ..\test-pages\scans\E-1200.bmp -Dpi 1200

  Résultat à passer à : node tools/paperdata-test.mjs check E <fichier>
#>
param(
  [string]$Out,
  [int]$Dpi = 600,
  [string]$Device,
  [switch]$List
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8   # Pnakotus lit la sortie en UTF-8 (accents)
trap { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }

$dm = New-Object -ComObject WIA.DeviceManager
$infos = @($dm.DeviceInfos)
if ($List -or -not $Out) {
  $i = 0
  foreach ($d in $infos) {
    $name = ($d.Properties | Where-Object { $_.Name -eq 'Name' }).Value
    Write-Host "[$i] $name"
    $i++
  }
  if (-not $infos.Count) { Write-Host "Aucun scanner WIA détecté." }
  return
}

$info = $infos | Where-Object { -not $Device -or (($_.Properties | Where-Object { $_.Name -eq 'Name' }).Value -like "*$Device*") } | Select-Object -First 1
if (-not $info) { throw "Scanner introuvable ($Device)" }
$dev = $info.Connect()
$item = $dev.Items.Item(1)

function Set-Prop($item, [int]$id, $value) {
  foreach ($p in $item.Properties) {
    if ($p.PropertyID -eq $id) {
      try { $p.Value = $value; return $true } catch { Write-Warning "Propriété $($p.Name) ($id) refusée : $value"; return $false }
    }
  }
  Write-Warning "Propriété $id absente"
  return $false
}

# 4103 type de données (2 = gris 8 bits), 6146 intention (2 = gris), 6147/6148 résolution, 6149/6150 début, 6151/6152 étendue (pixels)
# l'intention et le type de données remettent la résolution à zéro : on les fixe d'abord
Set-Prop $item 6146 2 | Out-Null
Set-Prop $item 4103 2 | Out-Null
Set-Prop $item 6147 $Dpi | Out-Null
Set-Prop $item 6148 $Dpi | Out-Null
Set-Prop $item 6149 0 | Out-Null
Set-Prop $item 6150 0 | Out-Null
$actual = [int](($item.Properties | Where-Object { $_.PropertyID -eq 6147 }).Value)
if ($actual -ne $Dpi) { Write-Warning "Le scanner n'accepte pas $Dpi dpi : il travaille à $actual dpi (WIA accepte de 50 à 600 dpi)." }
$w = [int][math]::Floor(210 / 25.4 * $actual)
$h = [int][math]::Floor(297 / 25.4 * $actual)
Set-Prop $item 6151 $w | Out-Null
Set-Prop $item 6152 $h | Out-Null
foreach ($p in $item.Properties) {
  if ($p.PropertyID -in 6147, 6148, 6151, 6152, 4103, 6154, 6155) { Write-Host "$($p.Name) = $($p.Value)" }
}

# Chemin absolu tel quel, relatif depuis le dossier courant (Join-Path collait l'absolu derrière le dossier courant)
$Out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)
New-Item -ItemType Directory -Force -Path (Split-Path $Out -Parent) | Out-Null
if (Test-Path $Out) { Remove-Item $Out }
Write-Host "Numérisation à $Dpi dpi…"
$image = $item.Transfer('{B96B3CAB-0728-11D3-9D7B-0000F81EF32E}') # BMP
$image.SaveFile($Out)
if (-not (Test-Path $Out)) { throw "Le scanner a numérisé, mais l'image n'a pas pu être enregistrée dans $Out" }
Write-Host "Écrit : $Out ($($image.Width) x $($image.Height) px, $($image.PixelDepth) bits)"
