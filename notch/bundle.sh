#!/usr/bin/env bash
# Build, sign, and verify Machina Notch before replacing the previous bundle.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
cd "$here"
swift build -c release

APP="build/MachinaNotch.app"
mkdir -p build
stage="$(mktemp -d "build/.notch-bundle.XXXXXX")"
next="$stage/MachinaNotch.app"
previous="$stage/previous.app"
cleanup() {
    if [[ -e "$previous" && ! -e "$APP" ]]; then
        mv "$previous" "$APP"
    fi
    rm -rf "$stage"
}
trap cleanup EXIT

mkdir -p "$next/Contents/MacOS" "$next/Contents/Resources"
cp ".build/release/MachinaNotch" "$next/Contents/MacOS/MachinaNotch"
cp "Info.plist" "$next/Contents/Info.plist"

if [[ -n "${MACHINA_NOTCH_SETUP_HOME:-}" ]]; then
    /usr/bin/plutil -insert MachinaHome -string "$MACHINA_NOTCH_SETUP_HOME" "$next/Contents/Info.plist"
    /usr/bin/plutil -insert MachinaEnvFile -string "$MACHINA_NOTCH_SETUP_ENV" "$next/Contents/Info.plist"
    /usr/bin/plutil -insert MachinaTokenFile -string "$MACHINA_NOTCH_SETUP_TOKEN" "$next/Contents/Info.plist"
    /usr/bin/plutil -insert MachinaLauncher -string "$MACHINA_NOTCH_SETUP_LAUNCHER" "$next/Contents/Info.plist"
fi

# A stable certificate is required. Never fall back to ad-hoc signing: an
# ad-hoc cdhash changes on every build and macOS treats each build as a new app.
identity="$("$here/signing.sh" ensure)" || {
    echo "Machina Notch needs a stable code-signing identity; the previous bundle was kept." >&2
    exit 1
}
if [[ -z "$identity" ]]; then
    echo "Machina Notch did not receive a signing identity; the previous bundle was kept." >&2
    exit 1
fi
# Unlock again immediately before the key is used. The dedicated keychain may
# have locked between resolution and signing.
"$here/signing.sh" unlock
codesign --force --sign "$identity" "$next"
codesign --verify --strict "$next"

requirement="$(codesign -dr - "$next" 2>&1 || true)"
if [[ "$requirement" == *cdhash* || "$requirement" != *certificate* ]]; then
    echo "Machina Notch was signed with an unstable designated requirement:" >&2
    echo "$requirement" >&2
    echo "The previous bundle was kept." >&2
    exit 1
fi

if [[ -e "$APP" ]]; then
    mv "$APP" "$previous"
fi
mv "$next" "$APP"
echo "$APP"
