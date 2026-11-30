#!/bin/bash
# Render the production SwiftUI views using only the demo data in Capture.swift.
set -euo pipefail
repo="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
sources=()
while IFS= read -r path; do
    sources+=("$path")
done < <(find "$repo/app/Sources/Shelf" -name '*.swift' ! -name ShelfApp.swift | sort)
mkdir -p "$repo/docs/images"
swiftc -O -parse-as-library -swift-version 5 -module-cache-path "$work/modules" \
    "${sources[@]}" "$repo/scripts/screenshots/Capture.swift" -o "$work/capture"
"$work/capture" "$repo/docs/images"
