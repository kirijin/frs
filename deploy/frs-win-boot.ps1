# Free-Redacted Stack - Windows bootstrap (irm frs.cache-node.online | iex)
# Downloads the installer from the pinned ref and runs it in-process
# (no file, so the default ExecutionPolicy never applies).
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ref = if ($env:FRS_REF) { $env:FRS_REF } else { 'main' }
$raw = 'https://raw.githubusercontent.com/kirijin/frs/' + $ref + '/deploy/frs-win.ps1'
$src = Invoke-RestMethod -Uri $raw
& ([scriptblock]::Create($src))
