# frs-win.ps1 - Windows installer for the Free-Redacted Stack (Phase 1 MVP)
# Components: carrier (redact-proxy) + gsb (Gemini bridge). The opencode
# bridge is native-Windows-REFUSED (TLS gate unproven; use the -OpenCodeWSL
# path in a later phase). PowerShell 5.1+, no admin required.
#
# TRUST RESIDUAL (stated): stock Windows has no gpg, so this installer
# does NOT verify the tag signature - the pinned tag travels over TLS
# and the gsb download is SHA256-verified. Linux/macOS verify signatures
# on install and update; frsman update on Windows named-skips too.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File frs-win.ps1
#   env: FRS_REF = branch or tag (default main); FRS_REPO = owner/repo
param([switch]$DryRun, [switch]$Force)
$ErrorActionPreference = 'Continue'
# native stderr (pip/locale warnings) must not terminate - the
# discipline lives in the explicit $LASTEXITCODE gates + Fail below
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo   = if ($env:FRS_REPO) { $env:FRS_REPO } else { 'kirijin/frs' }
$Ref    = if ($env:FRS_REF)  { $env:FRS_REF }  else { 'v1.3.31' }
$Root   = Join-Path $env:USERPROFILE '.redact-proxy'
$ConfD  = Join-Path $env:USERPROFILE '.config\frs'
$EnvF   = Join-Path $ConfD '.env'
$GsbDir = Join-Path $env:USERPROFILE '.gemini-stealth-bridge'
$GsbVer = if ($env:FRS_GSB_VER) { $env:FRS_GSB_VER } else { 'v0.4.5' }

function Step([string]$m) { Write-Output ("== " + $m) }
function Ok([string]$m)   { Write-Output ("  OK  " + $m) }
function Warn([string]$m) { Write-Output ("  WARN  " + $m) }
function Fail([string]$m) { Write-Output ("  FAIL  " + $m); exit 1 }

# ---- 1. probe
Step "1. probe"
$wall = [Environment]::OSVersion.Version
if ($wall.Major -lt 10) { Fail "Windows 10+ required (measured on Win11); got $($wall.Major)" }
Ok ("Windows {0}.{1} build {2}" -f $wall.Major, $wall.Minor, $wall.Build)
if (-not $env:PROCESSOR_ARCHITECTURE) { Fail "PROCESSOR_ARCHITECTURE not set" }
$arch = 'amd64'
if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { $arch = 'arm64' }
Ok ("arch: " + $arch)
if (-not $DryRun) {
  $probe = $null
  try { $probe = Invoke-WebRequest -UseBasicParsing 'https://codeload.github.com' -TimeoutSec 15 } catch {}
  if (-not $probe) { Warn "egress probe: codeload.github.com unreachable - fetch will fail if the network blocks it" }
  else { Ok "egress: reachable" }
}
$existing = Test-Path (Join-Path $Root 'redactproxy.py')
if ($existing) { Warn "existing stack detected - staging over it (gates + rollback protect; .prev kept)" }

# ---- 2. python
Step "2. python 3.11+"
$py = $null
$cands = @()
try { $pyLauncher = Get-Command py -ErrorAction SilentlyContinue } catch { $pyLauncher = $null }
if ($pyLauncher) {
  $ver = & py -3 -c "import sys;print(sys.version.split()[0])" 2>$null
  if ($ver) { $cands += @{ exe = 'py'; args = '-3'; ver = $ver } }
}
$lp = Get-ChildItem (Join-Path $env:LOCALAPPDATA 'Programs\Python') -Directory -ErrorAction SilentlyContinue |
      Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'python.exe' }
foreach ($c in $lp) { if (Test-Path $c) { $cands += @{ exe = $c; args = ''; ver = '' } } }
$wpython = Get-Command python -ErrorAction SilentlyContinue
if ($wpython) { $cands += @{ exe = $wpython.Source; args = ''; ver = '' } }
$pyOk = $false
foreach ($c in $cands) {
  $argArr = @(); if ($c.args) { $argArr = $c.args.Split(' ') }
  $v = & $c.exe @argArr -c "import sys,urllib,json,sqlite3;print(sys.version.split()[0])" 2>$null
  if ($v -and $LASTEXITCODE -eq 0) {
    $major = [int]($v.Split('.')[0]); $minor = [int]($v.Split('.')[1])
    if ($major -ge 3 -and $minor -ge 11) { $py = $c.exe; $pyArgs = $c.args; $pyVer = $v; $pyOk = $true; break }
  }
}
if (-not $pyOk) { Fail "no python 3.11+ found. Install: winget install Python.Python.3.12 (or python.org). Measured path: %LOCALAPPDATA%\Programs\Python\Python312\python.exe" }
Ok ("python " + $pyVer + " at " + $py)

# ---- 3. TLS trust (measured requirement)
Step "3. certifi + SSL_CERT_FILE"
$pyArr = @(); if ($pyArgs) { $pyArr = $pyArgs.Split(' ') }
& $py @pyArr -m pip install --user --quiet certifi 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Fail ("certifi install failed (pip rc " + $LASTEXITCODE + ")") }
$cert = (& $py @pyArr -c "import certifi;print(certifi.where())" 2>&1 | Out-String).Trim()
$cert = $cert.Split("`n")[-1].Trim()
if ($cert -and (Test-Path $cert.Trim())) {
  $cert = $cert.Trim()
  setx SSL_CERT_FILE $cert | Out-Null
  $env:SSL_CERT_FILE = $cert
  Ok "SSL_CERT_FILE set (user env): $cert"
} else { Fail "certifi install failed - discovery 403s on some lanes without it (measured)" }

# ---- 4. fetch the stack
Step "4. fetch the stack (ref $Ref)"
$tarball = Join-Path $env:TEMP ('frs-stack-' + [guid]::NewGuid().ToString('N') + '.tar.gz')
$dl = $false
foreach ($rp in @("refs/heads/$Ref", "$Ref", "refs/tags/$Ref")) {
  $url = "https://codeload.github.com/$Repo/tar.gz/$rp"
  try {
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $tarball -ErrorAction Stop
    if ((Get-Item $tarball).Length -gt 1000) { $dl = $true; break }
  } catch { }
}
if (-not $dl) { Fail "stack fetch failed from $Repo@$Ref (branch and tag both failed)" }
$stage = Join-Path $env:TEMP ('frs-stage-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage | Out-Null
& tar.exe -xzf $tarball -C $stage --strip-components=1
if ($LASTEXITCODE -ne 0) { Fail "tar extract failed" }
Ok "stack fetched ($Ref)"
$stamp = $Ref
try { $stamp = (Invoke-RestMethod -Uri ("https://api.github.com/repos/" + $Repo + "/commits/" + $Ref) -TimeoutSec 20).sha } catch {}

# ---- 5. stage (flat at the stack root)
Step "5. stage"
New-Item -ItemType Directory -Path $Root -Force | Out-Null
foreach ($f in @('frsman.py','frs-notify.ps1','test_ordering.py','test_failover_guard.py','test_compaction.py','smoke.py','agentic-probe.py')) {
  $src = Join-Path $stage "stack\$f"
  if (Test-Path $src) { Copy-Item $src (Join-Path $Root $f) -Force }
}
# the carrier stages as .new: gates run before the swap, the old live copy
# sits in .prev until they pass (Linux/macOS parity - a gate failure must
# leave the previous version live, not the failing one)
$carrierSrc = Join-Path $stage 'stack\redactproxy.py'
if (Test-Path $carrierSrc) { Copy-Item $carrierSrc (Join-Path $Root 'redactproxy.py.new') -Force }
foreach ($f in @('catalog.json','routes.json','rules.json','key_shapes.json','policy.json')) {
  $src = Join-Path $stage "stack\templates\$f"
  $dst = Join-Path $Root $f
  if ((Test-Path $src) -and (-not (Test-Path $dst))) { Copy-Item $src $dst }   # virgin-only: never clobber live configs
  elseif (-not (Test-Path $dst)) { Fail "missing template: $f" }
}
New-Item -ItemType Directory -Path (Join-Path $Root 'scripts') -Force | Out-Null
$sm = Join-Path $stage "stack\smoke.py"
if (Test-Path $sm) { Copy-Item $sm (Join-Path $Root 'scripts\smoke.py') -Force }
Ok "staged at $Root (live configs never clobbered)"

# ---- 6. gates (the portable subset)
Step "6. gates"
& $py -m py_compile (Join-Path $Root 'redactproxy.py.new')
if ($LASTEXITCODE -ne 0) { Fail "staged proxy does not compile" }
$prev = $false
if (Test-Path (Join-Path $Root 'redactproxy.py')) {
  New-Item -ItemType Directory -Path (Join-Path $Root '.prev') -Force | Out-Null
  Copy-Item (Join-Path $Root 'redactproxy.py') (Join-Path $Root '.prev\redactproxy.py') -Force
  $prev = $true
}
Move-Item (Join-Path $Root 'redactproxy.py.new') (Join-Path $Root 'redactproxy.py') -Force
foreach ($t in @('test_ordering.py','test_failover_guard.py','test_compaction.py')) {
  $tf = Join-Path $Root $t
  if (Test-Path $tf) {
    Push-Location $Root
    & $py $tf 2>&1 | Out-Null
    $rc = $LASTEXITCODE
    Pop-Location
    if ($rc -ne 0) {
      if ($prev) { Copy-Item (Join-Path $Root '.prev\redactproxy.py') (Join-Path $Root 'redactproxy.py') -Force }
      Fail "$t regression failed - previous version restored"
    }
    Ok "$t passes"
  }
}
Ok "gates passed - previous version preserved via .prev"

# ---- 7. env_init (canonical keys)
Step "7. canonical env"
New-Item -ItemType Directory -Path $ConfD -Force | Out-Null
if (-not (Test-Path $EnvF)) {
  Set-Content -NoNewline -Encoding ASCII -Path $EnvF -Value ''
  Ok "canonical env created: $EnvF"
} else { Ok "canonical env kept: $EnvF" }
$stPath = Join-Path $ConfD 'state.json'
$st = $null
if (Test-Path $stPath) { try { $st = Get-Content $stPath -Raw | ConvertFrom-Json } catch { $st = $null } }
if ($null -eq $st) { $st = New-Object PSObject }
$st | Add-Member -MemberType NoteProperty -Name resolved_commit -Value $stamp -Force
$st | Add-Member -MemberType NoteProperty -Name repo -Value $Repo -Force
$st | Add-Member -MemberType NoteProperty -Name ref -Value $Ref -Force
$stTmp = $stPath + '.tmp'
$st | ConvertTo-Json -Depth 5 | Set-Content $stTmp -Encoding ascii
Move-Item $stTmp $stPath -Force
if (Test-Path $stPath) { Ok ("state stamped (resolved_commit " + $stamp.Substring(0, [Math]::Min(7, $stamp.Length)) + ")") } else { Warn "state stamp write failed" }
icacls $EnvF /inheritance:r /grant:r "${env:USERNAME}:F" | Out-Null
# key scan: API-ish keys from a legacy hermes dotenv when present (once)
$hermesEnv = Join-Path $env:USERPROFILE '.hermes\.env'
if ((Test-Path $hermesEnv) -and ((Get-Content $EnvF | Where-Object { $_ -match '=' }).Count -eq 0)) {
  $apiish = Get-Content $hermesEnv | Where-Object { $_ -match '^[A-Z][A-Z0-9_]*(API_KEY|_KEY)=.+$' }
  if ($apiish) { Add-Content -Encoding ASCII -Path $EnvF -Value $apiish; Ok ("keys imported from the legacy env: " + $apiish.Count) }
}

# ---- 8. tasks
Step "8. scheduled tasks"
$carrierCmd = Join-Path $Root 'frs-carrier.cmd'
Set-Content -Encoding ASCII -Path $carrierCmd -Value @"
@echo off
set REDACT_DOTENV=$EnvF
set REDACT_LISTEN=127.0.0.1:8130
"$py" "$Root\redactproxy.py"
"@
schtasks /create /tn frs-carrier /tr "`"$carrierCmd`"" /sc onlogon /f 2>&1 | Out-String | ForEach-Object { if ($_) { Write-Output ("  schtasks: " + $_.Trim()) } }
if ($LASTEXITCODE -ne 0) { Fail "schtasks create failed (frs-carrier)" }
schtasks /run /tn frs-carrier 2>&1 | Out-Null
$ok = $false
foreach ($i in 1..24) {
  Start-Sleep -Seconds 5
  try {
    $m = Invoke-RestMethod 'http://127.0.0.1:8130/v1/models' -TimeoutSec 5
    if ($m.data.Count -gt 0) { $ok = $true; break }
  } catch {}
}
if ($ok) { Ok ("carrier serving {0} models on :8130" -f $m.data.Count) } else { Fail "carrier /v1/models failed after start" }
$notifyPs = Join-Path $Root 'frs-notify.ps1'
if (Test-Path $notifyPs) {
  schtasks /create /tn frs-version-check /tr "powershell -ExecutionPolicy Bypass -File \`"$notifyPs\`"" /sc hourly /mo 6 /f 2>&1 | Out-Null
  if ($LASTEXITCODE -eq 0) { Ok "updateability notifier scheduled (frs-version-check, every 6h)" }
  else { Warn "notifier task registration failed - frsman check works manually" }
}

# ---- 9. gsb (optional component)
Step "9. gsb (Gemini bridge)"
$gsbExe = Join-Path $GsbDir ("gsb_windows_$arch.exe")
$haveGsb = Test-Path $gsbExe
if (-not $haveGsb) {
  New-Item -ItemType Directory -Path $GsbDir -Force | Out-Null
  $exe = Join-Path $GsbDir ("gsb_windows_$arch.exe.tmp")
  Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/$GsbVer/gsb_windows_$arch.exe" -OutFile $exe
  $sums = Join-Path $GsbDir 'SHA256SUMS'
  Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/$GsbVer/SHA256SUMS" -OutFile $sums
  $expected = ((Select-String -Path $sums -Pattern ('gsb_windows_' + $arch + '\.exe')).Line -split '\s+')[0]
  $actual = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
  if ($expected -ne $actual) { Fail "gsb SHA256 mismatch" }
  Move-Item $exe $gsbExe -Force
  Ok "gsb $GsbVer downloaded (SHA256 verified)"
}
$conf = Join-Path $GsbDir 'config.env'
if (-not (Test-Path $conf)) {
  $key = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
  Set-Content -NoNewline -Encoding ASCII -Path ($conf + '.tmp') -Value ("BRIDGE_HOST=127.0.0.1`nBRIDGE_PORT=20133`nBRIDGE_API_KEY=$key")
  Move-Item ($conf + '.tmp') $conf -Force
  Ok "config.env created (random pool key)"
} else { Ok "config.env kept" }
$confKey = ((Get-Content $conf) | Where-Object { $_ -like 'BRIDGE_API_KEY=*' }) -replace 'BRIDGE_API_KEY=', ''
$lines = @(Get-Content $EnvF -ErrorAction SilentlyContinue | Where-Object { $_ -notlike 'GSB_API_KEY=*' })
$lines += "GSB_API_KEY=$confKey"
Set-Content -Encoding ASCII -Path $EnvF -Value $lines
schtasks /create /tn frs-gsb /tr "`"$gsbExe`" --web" /sc onlogon /f 2>&1 | Out-Null
schtasks /run /tn frs-gsb 2>&1 | Out-Null
$ok = $false
foreach ($i in 1..15) {
  Start-Sleep -Seconds 2
  try {
    $h = Invoke-RestMethod 'http://127.0.0.1:20133/health' -TimeoutSec 3
    if ($h.status -eq 'ok') { $ok = $true; break }
  } catch {}
}
if ($ok) { Ok "gsb healthy (accounts: $($h.accounts))" } else { Warn "gsb /health not ok yet - run: gsb --login (interactive, one time)" }

# ---- 10. smoke
Step "10. smoke"
$env:REDACT_DOTENV = $EnvF
Push-Location $Root
& $py scripts\smoke.py 2>&1 | Select-Object -Last 6
Pop-Location

Write-Output ''
Write-Output '== done. Point any OpenAI client at http://127.0.0.1:8130/v1'
Write-Output '   gemini-web cookies: gsb --login (interactive, one time)'
Write-Output '   the tasks run at logon; to restart: schtasks /end /tn frs-carrier && schtasks /run /tn frs-carrier'
