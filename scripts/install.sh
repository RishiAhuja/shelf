#!/bin/bash
# Install a development build backed by this checkout. Use release.sh for end-user builds.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
source "$repo/scripts/packaging/bundle.sh"
app="$HOME/Applications/Shelf.app"
label="com.rishi.shelf"
service="gui/$(id -u)/$label"
plist="$HOME/Library/LaunchAgents/$label.plist"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

cd "$repo"
uv sync --locked
swift build --package-path app -c release
binaries="$(swift build --package-path app -c release --show-bin-path)"
built="$work/Shelf.app"
make_bundle "$built" "$repo" "$binaries" development "$work"
codesign --force --sign - --identifier "$label.vision" "$built/Contents/MacOS/ShelfVision"
codesign --force --sign - --entitlements "$repo/scripts/packaging/finder.entitlements" \
    "$built/Contents/PlugIns/ShelfFinder.appex"
codesign --force --sign - "$built"
codesign --verify --deep --strict "$built"

mkdir -p "$HOME/Applications" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/Shelf"
launchctl bootout "$service" 2>/dev/null || true
pkill -u "$(id -u)" -f "^$app/Contents/MacOS/Shelf( |$)" 2>/dev/null || true
pkill -u "$(id -u)" -f "^$app/Contents/PlugIns/ShelfFinder.appex/" 2>/dev/null || true
rm -rf "$app"
ditto "$built" "$app"

cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array><string>$app/Contents/MacOS/Shelf</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/Shelf/app.log</string>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/Shelf/app.log</string>
</dict></plist>
PLIST
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Shelf development build is running in the menu bar."
