$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$srcExe = Join-Path $root "dist\KoreSetup.exe"
if (-not (Test-Path $srcExe)) {
    Write-Error "Artefato não encontrado: $srcExe"
    exit 1
}

$port = if ($env:KORE_DAEMON_PORT) { [int]$env:KORE_DAEMON_PORT } else { 41990 }
$base = "http://127.0.0.1:$port"
$verifyDir = Join-Path $env:TEMP "kore_verify"
New-Item -ItemType Directory -Path $verifyDir -Force | Out-Null
$copyExe = Join-Path $verifyDir "KoreSetup.exe"
Copy-Item $srcExe $copyExe -Force

$passed = 0
$failed = 0
$summary = New-Object System.Collections.Generic.List[string]

function Check([string]$Name, [bool]$Ok, [string]$Detail) {
    if ($Ok) {
        $script:passed++
        $script:summary.Add("[OK]    $Name -> $Detail")
    } else {
        $script:failed++
        $script:summary.Add("[FALHA] $Name -> $Detail")
    }
}

try {
    # 1. Run --selftest from %TEMP%\kore_verify (bypasses Low Mandatory Label inherited in workspace dir)
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $p = Start-Process -FilePath $copyExe -ArgumentList "--selftest" -PassThru
    $done = $p.WaitForExit(130000)
    $sw.Stop()
    if (-not $done) {
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        Check "exe_selftest" $false "timeout (>130s)"
    } else {
        Check "exe_selftest" ($p.ExitCode -eq 0) "exit=$($p.ExitCode) elapsed_ms=$($sw.ElapsedMilliseconds)"
    }

    # 2. Check selftest.log phase markers
    $stLog = Join-Path $env:LOCALAPPDATA "Kore\logs\selftest.log"
    $logTail = if (Test-Path $stLog) { (Get-Content $stLog -Tail 10) -join "`n" } else { "" }
    Check "selftest_log_phases" ($logTail -match "phase=done exit_code=0") "selftest.log=$stLog"

    # 3. Validate daemon auth / CORS / Host on $base
    $tokFile = Join-Path $env:LOCALAPPDATA "Kore\run\daemon.token"
    $tok = if (Test-Path $tokFile) { (Get-Content $tokFile -Raw).Trim() } else { "" }
    Check "daemon_token_present" ($tok.Length -ge 24) "len=$($tok.Length)"

    $cKoreNo = (& curl.exe -s -o NUL -w "%{http_code}" "$base/kore.js")
    Check "auth_korejs_no_token" ($cKoreNo -eq "403") "http=$cKoreNo"

    $cPostNo = (& curl.exe -s -X POST -H "Content-Type: application/json" -d "{}" -o NUL -w "%{http_code}" "$base/api/rotate")
    Check "auth_post_no_token" ($cPostNo -eq "403") "http=$cPostNo"

    $cEvilHost = (& curl.exe -s -H "Host: evil.com" -o NUL -w "%{http_code}" "$base/health")
    Check "host_evil_rejected" ($cEvilHost -eq "403") "http=$cEvilHost"

    $cHealthNo = (& curl.exe -s -o NUL -w "%{http_code}" "$base/health")
    Check "auth_health_no_token" ($cHealthNo -eq "403") "http=$cHealthNo"

    $cHealthOk = (& curl.exe -s -H "X-Kore-Token: $tok" -o NUL -w "%{http_code}" "$base/health")
    Check "auth_health_with_token" ($cHealthOk -eq "200") "http=$cHealthOk"

    $cKoreOk = (& curl.exe -s -o NUL -w "%{http_code}" "$base/kore.js?t=$tok")
    Check "auth_korejs_with_token" ($cKoreOk -eq "200") "http=$cKoreOk"

    $optOut = (& curl.exe -s -i -X OPTIONS -H "Origin: oc://app" -H "Access-Control-Request-Method: GET" -H "Access-Control-Request-Headers: x-kore-token" "$base/api/status") -join "`n"
    Check "cors_oc_origin" (($optOut -match "204") -and ($optOut -match "Access-Control-Allow-Origin:\s*oc://app")) "oc://app preflight"

    $cEvilOrig = (& curl.exe -s -H "Origin: https://evil.com" -o NUL -w "%{http_code}" "$base/api/status")
    Check "cors_evil_origin" ($cEvilOrig -eq "403") "http=$cEvilOrig"

    # 4. Validate /api/status and /api/gateway contract
    $stRaw = & curl.exe -s -m 20 "$base/api/status"
    $st = $stRaw | ConvertFrom-Json
    $hasAsarFields = ($null -ne $st.asar.patched) -and ($null -ne $st.asar.legacy_patch) -and ($null -ne $st.asar.integrity_locked) -and ($null -ne $st.asar.restored_by_guard) -and ($null -ne $st.asar.auto_repatch) -and ($null -ne $st.asar.opencode_version)
    Check "api_status_fields" ($st.ok -and $hasAsarFields) "version=$($st.version) patched=$($st.asar.patched) legacy_patch=$($st.asar.legacy_patch) opencode=$($st.asar.opencode_version) keeper=$($st.network.keeper_running)"

    $gwRaw = & curl.exe -s -m 10 "$base/api/gateway"
    $gw = $gwRaw | ConvertFrom-Json
    Check "api_gateway_impersonate" ([bool]$gw.impersonate_available) "impersonate_available=$($gw.impersonate_available)"
} finally {
    Remove-Item $verifyDir -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Output "=== Kore Verification Summary ($passed passed, $failed failed) ==="
foreach ($line in $summary) { Write-Output $line }
if ($failed -gt 0) { exit 1 }
exit 0
