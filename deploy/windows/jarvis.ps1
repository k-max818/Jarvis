<#
.SYNOPSIS
    One-click Jarvis: start the server if it is down, then Jarvis Desktop, without console windows.

.DESCRIPTION
    This is what the Jarvis icon on the desktop runs. If Jarvis is already running
    it brings the display to the front. Errors go to %USERPROFILE%\.openjarvis\logs.
    Quitting from the tray icon leaves the server running for the phone.

    Usage (from the repository root):
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis.ps1
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis.ps1 -Install   # put the icon on the desktop
#>
[CmdletBinding()]
param([switch] $Install)
$ErrorActionPreference = 'Stop'

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$logs = Join-Path $env:USERPROFILE '.openjarvis\logs'
$shell = New-Object -ComObject WScript.Shell

if ($Install) {
    $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Jarvis.lnk'))
    $link.TargetPath = Join-Path $PSHOME 'powershell.exe'
    $link.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSCommandPath`""
    $link.WorkingDirectory = $repo
    $link.IconLocation = Join-Path $repo 'frontend\src-tauri\icons\icon.ico'
    $link.WindowStyle = 7  # minimized, so no console flashes up
    $link.Description = 'Jarvis voice assistant'
    $link.Save()
    Write-Host "Created $($link.FullName)"
    return
}

function Test-Url([string] $Url) {
    try { (Invoke-WebRequest $Url -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200 } catch { $false }
}

function Start-Hidden([string] $Script, [string] $Log, [string] $More = '') {
    New-Item -ItemType Directory -Force $logs | Out-Null
    # Only errors are logged: normal output includes what the user said.
    Start-Process powershell.exe -WindowStyle Hidden -PassThru -WorkingDirectory $repo `
        -RedirectStandardError (Join-Path $logs $Log) `
        -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $PSScriptRoot $Script)`" $More"
}

function Wait-Url([string] $Url, $Process, [string] $What, [string] $Log) {
    $deadline = (Get-Date).AddMinutes(3)
    while (-not (Test-Url $Url)) {
        if ($Process.HasExited -or (Get-Date) -gt $deadline) {
            $shell.Popup("$What did not start. Details: $(Join-Path $logs $Log)", 0, 'Jarvis', 16) | Out-Null
            exit 1
        }
        Start-Sleep -Milliseconds 500
    }
}

# A second double-click while Jarvis is still starting must not start another copy.
$first = $false
$mutex = New-Object Threading.Mutex($true, 'Local\JarvisLauncher', [ref] $first)
if (-not $first) { return }

if (-not (Test-Url 'http://127.0.0.1:8000/health')) {
    $server = Start-Hidden 'jarvis-phone-server.ps1' 'server-errors.log' '-SkipWebBuild'
    $shell.Popup('Jarvis is starting. This can take a minute or two.', 6, 'Jarvis', 64) | Out-Null
    Wait-Url 'http://127.0.0.1:8000/health' $server 'The Jarvis server' 'server-errors.log'
}
if (Test-Url 'http://127.0.0.1:8010/') {
    # Already running: the second copy brings the display forward and exits.
    & (Join-Path $repo '.venv\Scripts\python.exe') (Join-Path $repo 'desktop_agent\jarvis_desktop.py')
} else {
    $desktop = Start-Hidden 'jarvis-desktop.ps1' 'desktop-errors.log'
    Wait-Url 'http://127.0.0.1:8010/' $desktop 'Jarvis Desktop' 'desktop-errors.log'
}
$mutex.ReleaseMutex()
