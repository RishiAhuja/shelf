#!/bin/bash
# Stop Shelf and remove the app and LaunchAgent. Your files and the index are left alone.
LABEL="com.rishi.shelf"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
pkill -f "Shelf.app/Contents/MacOS/Shelf" 2>/dev/null || true
pkill -f "shelfd run" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
rm -rf "$HOME/Applications/Shelf.app"
echo "Removed Shelf. Index and settings remain in ~/Library/Application Support/Shelf."
