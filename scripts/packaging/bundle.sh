#!/bin/bash

# Shared bundle assembly for the internal installer and the standalone release.
make_bundle() {
    local app="$1" repo="$2" binaries="$3" mode="$4" work="$5"
    local icon_set="$work/Shelf.iconset" size twice version
    version="$(sed -n 's/^version = "\([^"]*\)"/\1/p' "$repo/pyproject.toml")"
    mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$icon_set"
    for size in 16 32 128 256 512; do
        twice=$((size * 2))
        sips -z "$size" "$size" "$repo/app/Icon/icon_1024.png" --out "$icon_set/icon_${size}x${size}.png" >/dev/null
        sips -z "$twice" "$twice" "$repo/app/Icon/icon_1024.png" --out "$icon_set/icon_${size}x${size}@2x.png" >/dev/null
    done
    iconutil -c icns "$icon_set" -o "$app/Contents/Resources/Shelf.icns"
    cp "$binaries/Shelf" "$binaries/ShelfVision" "$app/Contents/MacOS/"
    cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Shelf</string>
  <key>CFBundleDisplayName</key><string>Shelf</string>
  <key>CFBundleIdentifier</key><string>com.rishi.shelf</string>
  <key>CFBundleExecutable</key><string>Shelf</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleIconFile</key><string>Shelf.icns</string>
  <key>CFBundleShortVersionString</key><string>$version</string>
  <key>CFBundleVersion</key><string>${SHELF_BUILD_NUMBER:-1}</string>
  <key>LSMinimumSystemVersion</key><string>15.0</string>
  <key>LSUIElement</key><true/>
  <key>NSDownloadsFolderUsageDescription</key><string>Shelf needs access to index downloads and file them when you enable automatic filing.</string>
</dict></plist>
PLIST
    local finder="$app/Contents/PlugIns/ShelfFinder.appex"
    mkdir -p "$finder/Contents/MacOS"
    cp "$binaries/ShelfFinder" "$finder/Contents/MacOS/"
    cat > "$finder/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>ShelfFinder</string>
  <key>CFBundleDisplayName</key><string>Shelf</string>
  <key>CFBundleIdentifier</key><string>com.rishi.shelf.finder</string>
  <key>CFBundleExecutable</key><string>ShelfFinder</string>
  <key>CFBundlePackageType</key><string>XPC!</string>
  <key>CFBundleShortVersionString</key><string>$version</string>
  <key>CFBundleVersion</key><string>${SHELF_BUILD_NUMBER:-1}</string>
  <key>LSMinimumSystemVersion</key><string>15.0</string>
  <key>LSUIElement</key><true/>
  <key>NSExtension</key><dict>
    <key>NSExtensionPointIdentifier</key><string>com.apple.FinderSync</string>
    <key>NSExtensionPrincipalClass</key><string>ShelfFinder</string>
  </dict>
</dict></plist>
PLIST
    plutil -lint "$finder/Contents/Info.plist" >/dev/null
    if [[ "$mode" == "development" ]]; then
        plutil -insert ShelfRepoPath -string "$repo" "$app/Contents/Info.plist"
    fi
    plutil -lint "$app/Contents/Info.plist" >/dev/null
}
