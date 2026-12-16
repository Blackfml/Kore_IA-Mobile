param(
  [Parameter(Mandatory = $true)]
  [string]$Version,
  [string]$Notes = "Atualização do Kore."
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$AppDir = Join-Path $Root "Opencode\opencode-dev\dist\desktop\app"
$ReleaseDir = Join-Path $Root "dist\releases"

if (-not (Test-Path (Join-Path $AppDir "Kore Dev.exe"))) {
  throw "Build não encontrado em $AppDir. Feche o Kore Dev.exe e rode bun run build && bun run pack em Opencode\opencode-dev\packages\desktop primeiro."
}

New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
$ZipName = "Kore-win-x64.zip"
$ZipPath = Join-Path $ReleaseDir $ZipName
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }

Write-Host "Compactando $AppDir -> $ZipPath ..."
Compress-Archive -Path (Join-Path $AppDir "*") -DestinationPath $ZipPath -CompressionLevel Optimal

$Sha = (Get-FileHash -Algorithm SHA256 -Path $ZipPath).Hash.ToLowerInvariant()
$Tag = if ($Version.StartsWith("v")) { $Version } else { "v$Version" }
$CleanVer = $Version.TrimStart("v", "V")

$Manifest = [ordered]@{
  version = $CleanVer
  url     = "https://github.com/RyanNXZ9/kore/releases/download/$Tag/$ZipName"
  sha256  = $Sha
  notes   = $Notes
}

$ManifestPath = Join-Path $Root "latest.json"
$Manifest | ConvertTo-Json -Depth 4 | Set-Content -Path $ManifestPath -Encoding UTF8

Write-Host ""
Write-Host "Release pronta:"
Write-Host "  ZIP    : $ZipPath"
Write-Host "  SHA256 : $Sha"
Write-Host "  JSON   : $ManifestPath"
Write-Host ""
Write-Host "Proximos passos:"
Write-Host "  1. Crie a Release $Tag em https://github.com/RyanNXZ9/kore/releases/new e anexe $ZipPath"
Write-Host "  2. Rode: git add latest.json && git commit -m `"release: $Tag`" && git push"
