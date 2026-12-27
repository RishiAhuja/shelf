#!/bin/bash
# Build a standalone app and DMG for the architecture of this Mac.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"
source "$repo/scripts/packaging/bundle.sh"

mode="${1:-}"
if [[ "$mode" != "--unsigned" && "$mode" != "--notarize" ]]; then
    echo "Usage: $0 --unsigned | --notarize" >&2
    exit 2
fi
identity="-"
sign_flags=()
if [[ "$mode" == "--notarize" ]]; then
    identity="${SHELF_CODESIGN_IDENTITY:?Set a Developer ID Application certificate identity}"
    : "${SHELF_NOTARY_PROFILE:?Set an xcrun notarytool Keychain profile name}"
    sign_flags=(--options runtime --timestamp)
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export UV_PROJECT_ENVIRONMENT="$work/venv"
architecture="$(uname -m)"
version="$(sed -n 's/^version = "\([^"]*\)"/\1/p' pyproject.toml)"
output="${SHELF_RELEASE_DIR:-$repo/dist}"
mkdir -p "$output"
output="$(cd "$output" && pwd)"

echo "Building Shelf $version ($architecture)"
uv sync --locked --group release --no-default-groups --python 3.12 --managed-python
swift build --package-path app --scratch-path "$work/swift" -c release
binaries="$(swift build --package-path app --scratch-path "$work/swift" -c release --show-bin-path)"
mkdir "$work/image"
app="$work/image/Shelf.app"
make_bundle "$app" "$repo" "$binaries" release "$work"
# Debug symbols name the folders of the Mac that built the app.
strip -S "$app/Contents/MacOS/Shelf" "$app/Contents/MacOS/ShelfVision" \
    "$app/Contents/PlugIns/ShelfFinder.appex/Contents/MacOS/ShelfFinder"
"$work/venv/bin/python" "$repo/scripts/packaging/notices.py" "$app/Contents/Resources/ThirdPartyNotices"

python_flags=()
if [[ "$identity" != "-" ]]; then
    python_flags=(--codesign-identity "$identity")
fi
"$work/venv/bin/python" -m PyInstaller --noconfirm --onedir --windowed --name ShelfRuntime \
    --osx-bundle-identifier com.rishi.shelf.daemon \
    --paths "$repo" --add-data "$repo/shelfd/data:shelfd/data" \
    --distpath "$work/frozen" --workpath "$work/build" --specpath "$work" \
    ${python_flags[@]+"${python_flags[@]}"} "$repo/scripts/packaging/daemon_entry.py"

mkdir -p "$app/Contents/Helpers"
ditto "$work/frozen/ShelfRuntime.app" "$app/Contents/Helpers/ShelfRuntime.app"
codesign --force --sign "$identity" ${sign_flags[@]+"${sign_flags[@]}"} \
    --identifier com.rishi.shelf.daemon "$app/Contents/Helpers/ShelfRuntime.app"
codesign --force --sign "$identity" ${sign_flags[@]+"${sign_flags[@]}"} \
    --identifier com.rishi.shelf.vision "$app/Contents/MacOS/ShelfVision"
codesign --force --sign "$identity" ${sign_flags[@]+"${sign_flags[@]}"} \
    --entitlements "$repo/scripts/packaging/finder.entitlements" "$app/Contents/PlugIns/ShelfFinder.appex"
codesign --force --sign "$identity" ${sign_flags[@]+"${sign_flags[@]}"} "$app"
codesign --verify --deep --strict "$app"
"$work/venv/bin/python" "$repo/scripts/packaging/smoke.py" "$app"

ln -s /Applications "$work/image/Applications"
dmg_filename="Shelf-$version-$architecture.dmg"
dmg="$work/$dmg_filename"
hdiutil create -quiet -volname Shelf -fs HFS+ -srcfolder "$work/image" -format UDZO "$dmg"
if [[ "$mode" == "--notarize" ]]; then
    codesign --force --sign "$identity" --timestamp "$dmg"
    xcrun notarytool submit "$dmg" --keychain-profile "$SHELF_NOTARY_PROFILE" --wait
    xcrun stapler staple "$dmg"
    xcrun stapler validate "$dmg"
    spctl --assess --type open --context context:primary-signature "$dmg"
else
    dmg_filename="Shelf-$version-$architecture-test.dmg"
fi
final="$output/$dmg_filename"
mv "$dmg" "$final"
shasum -a 256 "$final" | sed "s|  .*/|  |" > "$final.sha256"
echo "Built $final"
du -sh "$app" "$final"
