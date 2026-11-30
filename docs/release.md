# Shelf release runbook

## Build a candidate

Use a Mac with Xcode command-line tools and `uv`. Build separately on native Apple Silicon and Intel runners for the architectures you plan to ship. The script reads the version from `pyproject.toml` and accepts `SHELF_BUILD_NUMBER` for the bundle build number.

```bash
uv sync --locked
uv run --locked --no-sync python -m unittest discover -s tests
./scripts/release.sh --unsigned
```

The test DMG under `dist/` is ad hoc signed for development. The standalone app includes the Swift app, image/PDF helper, and a frozen Python daemon with its dependencies. The build validates bundle signatures and starts the bundled daemon with isolated Downloads and a separate loopback port. The app needs no Python, Homebrew, Xcode, checkout, or cloud CLI for API-key-backed providers.

## Sign and notarize for distribution

Use a Developer ID Application identity and a configured `notarytool` Keychain profile. Put the names of those credentials in the build environment.

```bash
SHELF_CODESIGN_IDENTITY="Developer ID Application: Your Team (TEAMID)" \
SHELF_NOTARY_PROFILE="shelf-release" \
SHELF_BUILD_NUMBER=1 \
./scripts/release.sh --notarize
```

The release build signs nested code and the app with Hardened Runtime, signs the DMG, submits it to Apple, staples the ticket, checks Gatekeeper, and writes a SHA-256 checksum. See [Developer ID](https://developer.apple.com/developer-id/) and [Apple notarization](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution/).

## Refresh the README screenshots

Run `./scripts/screenshots/capture.sh` from an unlocked Mac session. It renders the shipping SwiftUI views with the synthetic library in `scripts/screenshots/Capture.swift`. Review the two PNGs in `docs/images/` before committing them.

## Verify before publishing

1. Download the notarized DMG into a clean macOS account on each supported architecture. Verify the checksum and drag Shelf into Applications.
2. Allow Downloads access. Confirm that a fresh install indexes a sample file inside Downloads without moving it, shows Local only in Settings, and makes no cloud calls.
3. Enable Open Shelf at login and test after signing out and back in. Try Settings and the main window from the menu bar, then check Quick Look and a searchable PDF.
4. Test each advertised provider with credentials for a test account. Use a synthetic workspace to exercise the connection check, benchmark, cost accounting, filing, Inbox confirmation, and Undo.
5. Test an upgrade over an earlier release and verify that notes, search results, Keychain access, and billing history carry over. For development checkouts, remove the legacy development installation with `./scripts/uninstall.sh` before installing the distribution copy. The development uninstaller retains user data.
6. Upload each validated DMG and checksum with its supported architecture and macOS version. Include the privacy and pricing caveats from the README in the release notes.

To uninstall the distribution copy, turn off **Open Shelf at login**, quit Shelf, and move Shelf.app from Applications to Trash. The index, notes, settings, and Keychain items are stored separately. Remove a saved API key from Settings before uninstalling if you want to disconnect that provider.
