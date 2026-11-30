#!/bin/bash
# Build Shelf.app, install it to ~/Applications, and keep it running with a LaunchAgent.
# Re-run after code changes. Uninstall with scripts/uninstall.sh.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HOME/Applications/Shelf.app"
LABEL="com.rishi.shelf"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

echo "==> Python environment"
cd "$REPO" && uv sync -q

echo "==> Building the app"
cd "$REPO/app" && swift build -c release 2>&1 | tail -1
BIN_DIR="$(swift build -c release --show-bin-path)"

ICON_WORK="$(mktemp -d)"
trap 'rm -rf "$ICON_WORK"' EXIT
ICON_SET="$ICON_WORK/Shelf.iconset"
mkdir "$ICON_SET"
for SIZE in 16 32 128 256 512; do
    sips -z "$SIZE" "$SIZE" "$REPO/app/Icon/icon_1024.png" --out "$ICON_SET/icon_${SIZE}x${SIZE}.png" >/dev/null
    DOUBLE=$((SIZE * 2))
    sips -z "$DOUBLE" "$DOUBLE" "$REPO/app/Icon/icon_1024.png" \
        --out "$ICON_SET/icon_${SIZE}x${SIZE}@2x.png" >/dev/null
done
iconutil -c icns "$ICON_SET" -o "$ICON_WORK/Shelf.icns"

echo "==> Assembling $APP"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
pkill -f "$APP/Contents/MacOS/Shelf" 2>/dev/null || true
pkill -f "shelfd run" 2>/dev/null || true
sleep 1
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN_DIR/Shelf" "$BIN_DIR/ShelfVision" "$APP/Contents/MacOS/"
cp "$ICON_WORK/Shelf.icns" "$APP/Contents/Resources/Shelf.icns"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Shelf</string>
  <key>CFBundleDisplayName</key><string>Shelf</string>
  <key>CFBundleIdentifier</key><string>$LABEL</string>
  <key>CFBundleExecutable</key><string>Shelf</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleIconFile</key><string>Shelf.icns</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>15.0</string>
  <key>LSUIElement</key><true/>
  <key>NSDownloadsFolderUsageDescription</key><string>Shelf files your new downloads into folders and indexes them for search.</string>
  <key>ShelfRepoPath</key><string>$REPO</string>
</dict></plist>
EOF
codesign --force --sign - --identifier "$LABEL.vision" "$APP/Contents/MacOS/ShelfVision" >/dev/null
codesign --force --sign - --identifier "$LABEL" "$APP" >/dev/null

echo "==> LaunchAgent (starts at login, restarts if it crashes)"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/Shelf"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$APP/Contents/MacOS/Shelf</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/Shelf/app.log</string>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/Shelf/app.log</string>
</dict></plist>
EOF
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "==> Done. Shelf is in the menu bar (tray icon)."
