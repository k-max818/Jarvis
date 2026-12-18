<#
.SYNOPSIS
    Start the Jarvis API server for the Expo app (phone + laptop) over Tailscale.

.DESCRIPTION
    Binds only to this PC's Tailscale address, so the server is reachable from
    your own Tailscale devices but not from the local or public Wi-Fi.
    Creates an API key on first run in %USERPROFILE%\.openjarvis\api-key.txt.

    Usage (from the repository root):
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1 -ShowKey
#>
[CmdletBinding()]
param(
    [int] $Port = 8000,
    [string] $Model = 'qwen3.5:2b',
    [switch] $ShowKey
)
$ErrorActionPreference = 'Stop'

$repo = Resolve-Path (Join-Path $PSScriptRoot '..\..')
$python = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "No .venv found at $repo. Run 'uv sync --extra desktop' first." }

$keyDir = Join-Path $env:USERPROFILE '.openjarvis'
$keyFile = Join-Path $keyDir 'api-key.txt'
if (-not (Test-Path $keyFile)) {
    New-Item -ItemType Directory -Force $keyDir | Out-Null
    $newKey = (& $python -c "import secrets;print('oj_'+secrets.token_urlsafe(32))").Trim()
    [IO.File]::WriteAllText($keyFile, $newKey)
    Write-Host "Created a new API key in $keyFile"
}
$key = [IO.File]::ReadAllText($keyFile).Trim()

$tsIp = (Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias 'Tailscale' -ErrorAction SilentlyContinue |
    Select-Object -First 1).IPAddress
if (-not $tsIp) { throw "Tailscale is not connected on this PC. Open Tailscale and sign in, then re-run." }

if ($ShowKey) {
    Write-Host "API key (paste into the app's Settings): $key"
}

$env:OPENJARVIS_API_KEY = $key
# Only the Expo web dev page needs CORS; the phone app does not.
$env:OPENJARVIS_CORS_ORIGINS = "http://localhost:8081,http://127.0.0.1:8081,http://${tsIp}:8081"

Write-Host "Jarvis server: http://${tsIp}:$Port  (Ctrl+C to stop)"
& $python -m openjarvis.cli serve --host $tsIp --port $Port -e ollama -m $Model -a simple
