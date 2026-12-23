#!/bin/sh
# Builds the desktop app for this computer (macOS or Linux; Windows uses build.ps1).
# Result: desktop/dist/Slippi Replay Hub.app on macOS, desktop/dist/Slippi Replay Hub/ elsewhere.
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
.venv/bin/pyinstaller --noconfirm --clean SlippiReplayHub.spec
echo "Built: $(pwd)/dist"
