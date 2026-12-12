# fixup-win.ps1 — register the stack as scheduled tasks (survives SSH session
# LEGACY (2026-12-12): superseded by frs.sh (env: ~/.config/frs/.env).
# end, unlike sshd child processes) and start them.
$ErrorActionPreference = 'Continue'
$py  = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
$gsb = Join-Path $env:USERPROFILE '.gemini-stealth-bridge\gsb_windows_amd64.exe'
$stack = Join-Path $env:USERPROFILE 'redact-proxy'

# certifi at user-env level so task-launched processes get CA trust
$cert = (& $py -c 'import certifi; print(certifi.where())').Trim()
setx SSL_CERT_FILE $cert | Out-Null
Write-Output "  OK  SSL_CERT_FILE (user env) = $cert"

schtasks /create /tn gsb-bridge /tr "`"$gsb`" --web" /sc onlogon /f 2>&1 | Out-Null
if ($LASTEXITCODE -eq 0) { Write-Output '  OK  task gsb-bridge registered' } else { Write-Output '  FAIL gsb-bridge registration' }
schtasks /create /tn redact-proxy /tr "`"$py`" `"$stack\redactproxy.py`"" /sc onlogon /f 2>&1 | Out-Null
if ($LASTEXITCODE -eq 0) { Write-Output '  OK  task redact-proxy registered' } else { Write-Output '  FAIL redact-proxy registration' }

schtasks /run /tn gsb-bridge | Out-Null
schtasks /run /tn redact-proxy | Out-Null
Write-Output '  OK  both tasks started'
