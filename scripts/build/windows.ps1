$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

function Resolve-Python {
  if ($env:PYTHON) {
    $selected = Get-Command $env:PYTHON -ErrorAction SilentlyContinue
    if (-not $selected) { throw "Python configurado em PYTHON não encontrado: $env:PYTHON" }
    return @($selected.Source)
  }
  if ($env:VIRTUAL_ENV) {
    $venvPython = Join-Path $env:VIRTUAL_ENV "Scripts\python.exe"
    if (Test-Path $venvPython) { return @($venvPython) }
  }
  $pyLauncher = Get-Command "py" -ErrorAction SilentlyContinue
  if ($pyLauncher) { return @($pyLauncher.Source, "-3") }
  $pyCmd = Get-Command "python" -ErrorAction SilentlyContinue
  if ($pyCmd) { return @($pyCmd.Source) }
  throw "Nenhum interpretador Python 3 encontrado. Defina `$env:PYTHON ou instale Python 3."
}

$pyParts = @(Resolve-Python)
$pyExe = $pyParts[0]
$pyPrefix = @()
if ($pyParts.Count -gt 1) { $pyPrefix = $pyParts[1..($pyParts.Count - 1)] }

function Invoke-Py {
  param([string[]]$ArgsList)
  & $pyExe @pyPrefix @ArgsList
  if ($LASTEXITCODE -ne 0) { throw "Python command failed (exit $LASTEXITCODE): $($ArgsList -join ' ')" }
}

Set-Location $root

$workspace = Join-Path $root "Opencode\opencode-dev"
$cli = Join-Path $workspace "packages\cli"
$dist = Join-Path $root "dist"
New-Item -ItemType Directory -Force -Path $dist | Out-Null
$version = & $pyExe @pyPrefix -c "import sys; sys.path.insert(0,'src'); from kore_common import VERSION; print(VERSION)"
if ($LASTEXITCODE -ne 0) { throw "Versão do Kore indisponível" }
Push-Location $workspace
$previousChannel = $env:OPENCODE_CHANNEL
$previousVersion = $env:OPENCODE_VERSION
try {
  if (-not (Test-Path "packages\cli\node_modules")) {
    bun install --frozen-lockfile
    if ($LASTEXITCODE -ne 0) { throw "Erro ao instalar dependências do Kore" }
  }
  $env:OPENCODE_CHANNEL = "dev"
  # The provider checks the embedded engine version, independently of the Desktop release.
  $release = Select-String -LiteralPath (Join-Path $workspace "CHANGELOG.md") -Pattern '^## v(\d+\.\d+\.\d+)\s' | Select-Object -First 1
  if (-not $release) { throw "Versão da base OpenCode ausente no CHANGELOG.md" }
  $engineVersion = $release.Matches[0].Groups[1].Value
  if ([version]$engineVersion -lt [version]"1.18.0") { throw "Motor incompatível com o plano gratuito: $engineVersion" }
  $env:OPENCODE_VERSION = "$engineVersion-kore.$version.9"
  Set-Location $cli
  bun run script/build.ts --single --skip-install --outdir=dist-kore
  if ($LASTEXITCODE -ne 0) { throw "Erro ao compilar a CLI do Kore" }
  $cliOutput = Join-Path $dist "cli"
  New-Item -ItemType Directory -Force -Path $cliOutput | Out-Null
  Copy-Item -LiteralPath "dist-kore\cli-windows-x64\bin\kore.exe" -Destination $cliOutput -Force
} finally {
  $env:OPENCODE_CHANNEL = $previousChannel
  $env:OPENCODE_VERSION = $previousVersion
  Pop-Location
}

# Verify bundled usque.exe presence and SHA-256 before building
$usqueBin = Join-Path $root "assets\usque.exe"
$usqueSha = Join-Path $root "assets\usque.sha256"
if (-not (Test-Path $usqueBin)) {
  throw "Binário usque.exe ausente no caminho esperado: $usqueBin (consulte assets\README.md)."
}
if (-not (Test-Path $usqueSha)) {
  throw "Arquivo de checksum ausente no caminho esperado: $usqueSha."
}
$expectedUsqueHash = ((Get-Content $usqueSha | Where-Object { $_.Trim() -and -not $_.Trim().StartsWith("#") } | Select-Object -First 1) -split '\s+')[0].Trim().ToLowerInvariant()
$actualUsqueHash = (Get-FileHash $usqueBin -Algorithm SHA256).Hash.ToLowerInvariant()
if (-not $expectedUsqueHash -or $actualUsqueHash -ne $expectedUsqueHash) {
  throw "SHA-256 divergente para ${usqueBin}: esperado=$expectedUsqueHash obtido=$actualUsqueHash"
}
Write-Output "USQUE_OK: $usqueBin ($actualUsqueHash)"

# Ensure and verify bundled aether.exe presence and SHA-256 before building
$aetherBin = Join-Path $root "assets\aether.exe"
$aetherSha = Join-Path $root "assets\aether.sha256"
if (-not (Test-Path $aetherBin)) {
  Invoke-Py @((Join-Path $root "scripts\release\prepare_aether.py"), "--platform", "windows")
}
if (-not (Test-Path $aetherBin)) {
  throw "Binário aether.exe ausente no caminho esperado: $aetherBin (consulte assets\README.md)."
}
if (-not (Test-Path $aetherSha)) {
  throw "Arquivo de checksum ausente no caminho esperado: $aetherSha."
}
$expectedAetherHash = ((Get-Content $aetherSha | Where-Object { $_.Trim() -and -not $_.Trim().StartsWith("#") } | Select-Object -First 1) -split '\s+')[0].Trim().ToLowerInvariant()
$actualAetherHash = (Get-FileHash $aetherBin -Algorithm SHA256).Hash.ToLowerInvariant()
if (-not $expectedAetherHash -or $actualAetherHash -ne $expectedAetherHash) {
  throw "SHA-256 divergente para ${aetherBin}: esperado=$expectedAetherHash obtido=$actualAetherHash"
}
Write-Output "AETHER_OK: $aetherBin ($actualAetherHash)"

# Compile Bun upstream bridge (kore-bridge.exe) when kore_shim/upstream-bridge.ts is present
$bridgeSrc = Join-Path $root "kore_shim\upstream-bridge.ts"
$bridgeOut = Join-Path $root "assets\kore-bridge.exe"
if (Test-Path $bridgeSrc) {
  bun build --compile $bridgeSrc --outfile $bridgeOut
  if ($LASTEXITCODE -ne 0) { throw "Erro ao compilar kore-bridge.exe com Bun" }
  Write-Output "BRIDGE_OK: $bridgeOut"
}

# Fail fast if required build/runtime dependencies are missing
Invoke-Py @("-c", "import sys, PyInstaller, psutil, PIL, curl_cffi; print('Python:', sys.version.split()[0], '| PyInstaller:', PyInstaller.__version__, '| curl_cffi:', getattr(curl_cffi, '__version__', 'ok'), '| Pillow:', PIL.__version__)")

Invoke-Py @("-m", "compileall", "-q", "src")
Invoke-Py @("-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", (Join-Path $root "dist"), "--workpath", (Join-Path $root "build\pyinstaller"), (Join-Path $root "packaging\pyinstaller\Kore.spec"))

$desktop = Join-Path $workspace "packages\desktop"
Invoke-Py @("-m","PyInstaller","--noconfirm","--onefile","--name","flow-ast","--distpath",$dist,"--specpath",(Join-Path $root "build"),"--workpath",(Join-Path $root "build/flow-ast"),(Join-Path $root "scripts/build/flow_ast.py"))
Copy-Item -LiteralPath (Join-Path $dist "flow-ast.exe") -Destination (Join-Path $desktop "resources") -Force
$workflows = Join-Path $desktop "resources\workflows"
if (!(Test-Path (Join-Path $workflows "engine.zip"))) {
  $source = Join-Path $root "build/workflow-source"
  if (!(Test-Path (Join-Path $source "packages/cli/dist/command-registry.js"))) {
    $inputPath = Join-Path (Split-Path -Parent $root) "n8n-master"
    if (!(Test-Path (Join-Path $inputPath "packages/cli/package.json"))) { throw "Coloque n8n-master 3.6.0 ao lado do Kore." }
    robocopy $inputPath $source /E /XD node_modules .git /NFL /NDL /NJH /NJS
    if ($LASTEXITCODE -ge 8) { throw "Erro ao preparar o n8n" }
    Push-Location $source
    try {
      npm exec --yes --package=pnpm@12.4.2 -- pnpm install --frozen-lockfile
      if ($LASTEXITCODE -ne 0) { throw "Falha ao instalar dependências do n8n." }
      npm exec --yes --package=pnpm@12.4.2 -- pnpm exec turbo run build --filter=n8n... --filter=n8n-editor-ui... --concurrency=3
      if ($LASTEXITCODE -ne 0) { throw "Falha ao compilar n8n." }
    } finally { Pop-Location }
  }
  Invoke-Py @("scripts/build/workflows.py")
}
Copy-Item -LiteralPath (Join-Path $root "scripts/build/link.cjs") -Destination $workflows -Force
$engine = Join-Path $desktop "resources\kore"
New-Item -ItemType Directory -Force -Path $engine | Out-Null
Copy-Item -LiteralPath (Join-Path $dist "KoreEngine.exe") -Destination (Join-Path $engine "Kore.exe") -Force

$previousOutput = $env:KORE_DESKTOP_OUTPUT
Push-Location $desktop
try {
  $env:OPENCODE_CHANNEL = "prod"
  $env:OPENCODE_VERSION = $version
  $env:KORE_DESKTOP_OUTPUT = Join-Path $dist "Desktop"
  bun run build
  if ($LASTEXITCODE -ne 0) { throw "Erro ao compilar o Kore Desktop" }
  bunx electron-builder --win nsis --x64 --publish never --config electron-builder.config.ts
  if ($LASTEXITCODE -ne 0) { throw "Erro ao criar o instalador do Kore Desktop" }
  $installer = Join-Path $env:KORE_DESKTOP_OUTPUT "Kore-Setup-x64.exe"
  foreach ($file in @("Kore.exe", "resources\app.asar", "resources\kore-cli.exe", "resources\kore\Kore.exe")) {
    if (-not (Test-Path (Join-Path $env:KORE_DESKTOP_OUTPUT "win-unpacked\$file"))) {
      throw "Arquivo ausente no Kore Desktop: $file"
    }
  }
  $exe = Join-Path $dist "KoreSetup.exe"
  Copy-Item -LiteralPath $installer -Destination $exe -Force
} finally {
  $env:KORE_DESKTOP_OUTPUT = $previousOutput
  $env:OPENCODE_CHANNEL = $previousChannel
  $env:OPENCODE_VERSION = $previousVersion
  Pop-Location
}
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLowerInvariant()
$size = (Get-Item $exe).Length
Write-Output "BUILD_OK: $exe ($size bytes)"
Write-Output "SHA256: $hash"
