<#
.SYNOPSIS
    Start Jarvis Desktop: say "Hey Jarvis", ask, hear the answer.

.DESCRIPTION
    Needs the Jarvis server running (deploy\windows\jarvis-phone-server.ps1).
    Shows a tray icon: gray idle, blue listening, indigo thinking, purple
    speaking, red error. Right-click it to mute or quit.

    Usage (from the repository root):
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-desktop.ps1
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-desktop.ps1 -Console
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-desktop.ps1 -Threshold 0.7
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-desktop.ps1 -Mic "Microphone Array"
      powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-desktop.ps1 -VoiceThreshold 0.6
#>
[CmdletBinding()]
param(
    [double] $Threshold = 0.5,
    [string] $Voice = 'bm_george',
    [string] $Mic,
    [string] $Model,
    [double] $VoiceThreshold = 0,
    [switch] $NoVoiceCheck,
    [switch] $Console
)
$ErrorActionPreference = 'Stop'

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$python = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "No .venv found. Run 'uv sync --extra desktop --extra voice --extra wake' first." }

$jarvisArgs = @((Join-Path $repo 'desktop_agent\jarvis_desktop.py'), '--threshold', $Threshold, '--voice', $Voice)
if ($Mic) { $jarvisArgs += @('--mic', $Mic) }
if ($Model) { $jarvisArgs += @('--model', $Model) }
if ($VoiceThreshold) { $jarvisArgs += @('--voice-threshold', $VoiceThreshold) }
if ($NoVoiceCheck) { $jarvisArgs += '--no-voice-check' }
if ($Console) { $jarvisArgs += '--no-tray' }
& $python @jarvisArgs
