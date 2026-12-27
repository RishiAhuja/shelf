#!/bin/bash
# Remove the checkout-backed development install. User files and index are retained.
set -euo pipefail
label="com.rishi.shelf"
app="$HOME/Applications/Shelf.app"
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
pkill -u "$(id -u)" -f "^$app/Contents/MacOS/Shelf( |$)" 2>/dev/null || true
pkill -u "$(id -u)" -f "^$app/Contents/PlugIns/ShelfFinder.appex/" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$label.plist"
rm -rf "$app"
echo "Removed the development build. Index and settings are still in ~/Library/Application Support/Shelf."
