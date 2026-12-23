# Builds the desktop app on Windows. Result: desktop\dist\Slippi Replay Hub\Slippi Replay Hub.exe
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.venv\Scripts\pip install -q -r requirements.txt
.venv\Scripts\pyinstaller --noconfirm --clean SlippiReplayHub.spec
Write-Host "Built: $PSScriptRoot\dist"
