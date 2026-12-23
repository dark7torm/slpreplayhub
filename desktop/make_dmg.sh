#!/bin/sh
# Packs the built macOS app into a disk image: open it and drag the app onto Applications.
# Run after build.sh. Result: desktop/dist/Slippi-Replay-Hub-mac.dmg
set -e
cd "$(dirname "$0")/dist"
APP="Slippi Replay Hub.app"
OUT="Slippi-Replay-Hub-mac.dmg"
[ -d "$APP" ] || { echo "Build the app first (desktop/build.sh)"; exit 1; }

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
ditto --norsrc --noextattr --noacl "$APP" "$STAGE/$APP"     # a clean copy: no Finder or iCloud attributes
xattr -cr "$STAGE/$APP"
# One consistent ad-hoc signature over the whole bundle, so macOS reports it as unverified
# (which Open Anyway gets past) rather than as damaged.
codesign --force --deep --sign - "$STAGE/$APP"
codesign --verify --deep "$STAGE/$APP"
ln -s /Applications "$STAGE/Applications"
rm -f "$OUT"
hdiutil create -volname "Slippi Replay Hub" -srcfolder "$STAGE" -fs HFS+ -format UDZO -ov "$OUT" >/dev/null
echo "Built: $(pwd)/$OUT"
