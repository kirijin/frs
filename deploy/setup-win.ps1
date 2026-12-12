# setup-win.ps1 — Windows deploy for the free-model access stack (partial path:
# LEGACY (2026-12-12): superseded by frs.sh (env: ~/.config/frs/.env).
# gsb satellite + redact-proxy carrier; opencode-free-bridge is Linux/macOS only).
# Run from the stack folder: powershell -ExecutionPolicy Bypass -File setup-win.ps1
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ver   = 'v0.4.5'
$gsbDir = Join-Path $env:USERPROFILE '.gemini-stealth-bridge'
$stack  = Join-Path $env:USERPROFILE 'redact-proxy'
$py     = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
if (-not (Test-Path $py)) { throw "python not found at $py" }

Write-Output '== 1. gsb download + SHA256 verify'
$exe = Join-Path $gsbDir 'gsb_windows_amd64.exe'
Invoke-WebRequest -UseBasicParsing "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/$ver/gsb_windows_amd64.exe" -OutFile $exe
$sums = Join-Path $gsbDir 'SHA256SUMS'
Invoke-WebRequest -UseBasicParsing "https://github.com/azrinaldi/gemini-stealth-bridge/releases/download/$ver/SHA256SUMS" -OutFile $sums
$expected = ((Select-String -Path $sums -Pattern 'gsb_windows_amd64\.exe').Line -split '\s+')[0]
$actual = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
if ($expected -ne $actual) { throw "SHA256 mismatch: $expected != $actual" }
Write-Output ("  OK  gsb {0} downloaded (SHA256 verified)" -f $ver)

Write-Output '== 2. config.env (random pool key, kept if present)'
$conf = Join-Path $gsbDir 'config.env'
if (-not (Test-Path $conf)) {
  $key = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
  Set-Content -NoNewline -Encoding ASCII -Path $conf -Value "BRIDGE_HOST=127.0.0.1`nBRIDGE_PORT=20133`nBRIDGE_API_KEY=$key`nBRIDGE_WEB_UI=1"
  Write-Output '  OK  config.env created'
} else { Write-Output '  OK  config.env kept' }
$confKey = (Get-Content $conf | Where-Object { $_ -like 'BRIDGE_API_KEY=*' }) -replace 'BRIDGE_API_KEY=', ''

Write-Output '== 3. GSB_API_KEY into ~/.hermes/.env (must match config.env)'
$envf = Join-Path $env:USERPROFILE '.hermes\.env'
$lines = @(Get-Content $envf -ErrorAction SilentlyContinue | Where-Object { $_ -notlike 'GSB_API_KEY=*' })
$lines += "GSB_API_KEY=$confKey"
Set-Content -Encoding ASCII -Path $envf -Value $lines
Write-Output '  OK  GSB_API_KEY synced from config.env'

Write-Output '== 4. start gsb + health'
$gsbProc = Start-Process $exe -ArgumentList '--web' -WindowStyle Hidden -PassThru
$ok = $false
foreach ($i in 1..15) {
  Start-Sleep -Seconds 2
  try {
    $h = Invoke-RestMethod "http://127.0.0.1:20133/health" -TimeoutSec 3
    if ($h.status -eq 'ok') { $ok = $true; break }
  } catch {}
}
if ($ok) { Write-Output ("  OK  gsb healthy: accounts={0}" -f $h.accounts) } else { throw 'gsb /health failed' }

Write-Output '== 5. start redact-proxy carrier + roster'
$env:REDACT_LISTEN = '127.0.0.1:8130'
$carrier = Start-Process $py -ArgumentList (Join-Path $stack 'redactproxy.py') -WorkingDirectory $stack -WindowStyle Hidden -PassThru
$ok = $false
foreach ($i in 1..24) {
  Start-Sleep -Seconds 5
  try {
    $m = Invoke-RestMethod 'http://127.0.0.1:8130/v1/models' -TimeoutSec 5
    if ($m.data.Count -gt 0) { $ok = $true; break }
  } catch {}
}
if ($ok) { Write-Output ("  OK  carrier serves {0} models" -f $m.data.Count) } else { throw 'carrier /v1/models failed' }

Write-Output '== 6. scheduled tasks (service mechanism: auto-start at logon)'
schtasks /create /tn gsb-bridge /tr "$exe --web" /sc onlogon /f 2>&1 | Out-Null
schtasks /create /tn redact-proxy /tr "$py $(Join-Path $stack 'redactproxy.py')" /sc onlogon /f 2>&1 | Out-Null
schtasks /query /tn gsb-bridge 2>&1 | Out-Null
if ($LASTEXITCODE -eq 0) { Write-Output '  OK  scheduled tasks registered (onlogon)' } else { Write-Output '  WARN task registration needs admin — run processes manually or elevate' }

Write-Output '== done: stack processes running; run smoke: python redact-proxy\scripts\smoke.py'
