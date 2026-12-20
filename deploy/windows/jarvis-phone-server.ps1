<#
.SYNOPSIS
    Start Jarvis (API + web app + voice) on one HTTPS address over Tailscale.

.DESCRIPTION
    The server listens only on 127.0.0.1:8000. `tailscale serve` publishes it to
    your own Tailscale devices as https://<this-pc>.<tailnet>.ts.net, which gives
    the phone and laptop one address for the app, the API, the mic and the voice.
    Nothing is exposed on the local or public Wi-Fi.

    Creates an API key on first run in %USERPROFILE%\.openjarvis\api-key.txt.
    Builds the web app into the server if mobile\ has dependencies installed.

    Usage (from the repository root):
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1 -ShowKey
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1 -SkipWebBuild
#>
[CmdletBinding()]
param(
    [int] $Port = 8000,
    [string] $Model = 'qwen3-vl:4b-instruct',
    [switch] $ShowKey,
    [switch] $SkipWebBuild
)
$ErrorActionPreference = 'Stop'

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$python = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "No .venv found at $repo. Run 'uv sync --extra desktop --extra voice' first." }

$keyDir = Join-Path $env:USERPROFILE '.openjarvis'
$keyFile = Join-Path $keyDir 'api-key.txt'
if (-not (Test-Path $keyFile)) {
    New-Item -ItemType Directory -Force $keyDir | Out-Null
    $newKey = (& $python -c "import secrets;print('oj_'+secrets.token_urlsafe(32))").Trim()
    [IO.File]::WriteAllText($keyFile, $newKey)
    Write-Host "Created a new API key in $keyFile"
}
$key = [IO.File]::ReadAllText($keyFile).Trim()

# Kokoro uses espeak-ng for words outside its dictionary.
$espeak = Join-Path $env:ProgramFiles 'eSpeak NG'
if ((Test-Path $espeak) -and ($env:Path -notlike "*$espeak*")) { $env:Path = "$env:Path;$espeak" }

# Build the Expo web app into the folder the server serves (git-ignored).
$mobile = Join-Path $repo 'mobile'
$static = Join-Path $repo 'src\openjarvis\server\static'
if (-not $SkipWebBuild -and (Test-Path (Join-Path $mobile 'node_modules'))) {
    Write-Host "Building the web app..."
    Push-Location $mobile
    try {
        & npx expo export --platform web --output-dir $static --clear
        if ($LASTEXITCODE -ne 0) { throw "Web build failed (exit $LASTEXITCODE)." }
    } finally { Pop-Location }
}

# Publish 127.0.0.1:$Port as https://<this-pc>.<tailnet>.ts.net (tailnet only).
$ts = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
$url = $null
if (Test-Path $ts) {
    & $ts serve --bg $Port | Out-Null
    $dns = ((& $ts status --json | ConvertFrom-Json).Self.DNSName).TrimEnd('.')
    if ($dns) { $url = "https://$dns" }
}

if ($ShowKey) { Write-Host "API key (paste into the app's Settings): $key" }

$env:OPENJARVIS_API_KEY = $key
# Only the Expo dev server (npx expo start) needs CORS; the served app is same-origin.
$env:OPENJARVIS_CORS_ORIGINS = 'http://localhost:8081,http://127.0.0.1:8081'
# Phone app commands (open, find, summarize, memory) run through Jarvis Desktop's brain.
$env:JARVIS_DESKTOP_AGENT = Join-Path $repo 'desktop_agent'

if ($url) { Write-Host "Jarvis: $url  (phone + laptop, Tailscale on)" }
Write-Host "Local:  http://127.0.0.1:$Port  (Ctrl+C to stop)"
$env:JARVIS_MODEL = $Model  # the phone's laptop-control route uses this model too
& $python -m openjarvis.cli serve --host 127.0.0.1 --port $Port -e ollama -m $Model -a simple
