# frs-notify.ps1 - the updateability notifier (scheduled-task surface)
# Runs frsman check --json, fires a Windows toast when a component has a
# new version, and writes update-available.json when no toast surface
# exists (headless/SSH). The Update button is deferred to v1.1 - the
# toast body points at frsman update.
param([string]$Python = "python")
$ErrorActionPreference = 'Stop'
$man = Join-Path $PSScriptRoot 'frsman.py'
if (-not (Test-Path $man)) { $man = Join-Path (Join-Path $env:USERPROFILE '.redact-proxy') 'frsman.py' }
$raw = & $Python $man check --json 2>$null
if (-not $raw) { exit 0 }
$res = $null
try { $res = $raw | ConvertFrom-Json } catch { exit 0 }
$new = @()
foreach ($c in @('carrier', 'opencode', 'gsb')) {
    if ($res.$c.new -eq $true) { $new += $c }
}
if (-not $new) { exit 0 }
$names = @{ carrier = 'the AI proxy'; opencode = 'the OpenCode bridge'; gsb = 'the Gemini bridge' }
$lines = foreach ($c in $new) { ("* " + $names[$c] + ": " + $res.$c.detail) }
$body = ($lines -join "`n") + "`n`nTo install: run frsman update in the stack folder."
$marker = Join-Path $env:USERPROFILE '.config\frs\update-available.json'
$toastOk = $false
try {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    # the toast carries the built-in Windows shield (Security imagery):
    # extracted from SystemIcons at notify time - no assets shipped
    Add-Type -AssemblyName System.Drawing
    $shieldPng = Join-Path $env:USERPROFILE '.redact-proxy\shield.png'
    if (-not (Test-Path $shieldPng)) {
        [System.Drawing.SystemIcons]::Shield.ToBitmap().Save($shieldPng, [System.Drawing.Imaging.ImageFormat]::Png)
    }
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    # the adaptive toast: raw XML (ToastGeneric is not in the PS 5.1 legacy enum),
    # the shield png via file:/// URI, the body XML-escaped
    $pngUri = 'file:///' + ($shieldPng -replace '\\', '/')
    $body = [System.Security.SecurityElement]::Escape(($lines -join '; '))
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml('<toast><visual><binding template="ToastGeneric"><image src="' + $pngUri + '" placement="appLogoOverride"/><text id="1">Free-Redacted Stack</text><text id="2">' + $body + '</text></binding></visual></toast>')
    $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\powershell.exe'
    $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
    $toastOk = $true
} catch { }
if (-not $toastOk) {
    New-Item -ItemType Directory -Path (Split-Path $marker) -Force | Out-Null
    Set-Content -Encoding UTF8 -Path $marker -Value ("new: " + ($new -join ', '))
    Write-Output ("no toast surface - marker written: " + $marker)
}
Write-Output ("notified: " + ($new -join ', '))