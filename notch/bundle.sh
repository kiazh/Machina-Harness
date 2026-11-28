#!/usr/bin/env bash
# Build, sign, and verify Machina Notch before replacing the previous bundle.
set -euo pipefail

cd "$(dirname "$0")"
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
cp "THIRD_PARTY_NOTICES.md" "$next/Contents/Resources/THIRD_PARTY_NOTICES.md"

if [[ -n "${MACHINA_NOTCH_SETUP_HOME:-}" ]]; then
    /usr/bin/plutil -insert MachinaHome -string "$MACHINA_NOTCH_SETUP_HOME" "$next/Contents/Info.plist"
    /usr/bin/plutil -insert MachinaEnvFile -string "$MACHINA_NOTCH_SETUP_ENV" "$next/Contents/Info.plist"
    /usr/bin/plutil -insert MachinaTokenFile -string "$MACHINA_NOTCH_SETUP_TOKEN" "$next/Contents/Info.plist"
    /usr/bin/plutil -insert MachinaLauncher -string "$MACHINA_NOTCH_SETUP_LAUNCHER" "$next/Contents/Info.plist"
fi

identity="${MACHINA_NOTCH_SIGN_IDENTITY:-}"
if [[ -z "$identity" ]]; then
    # Prefer a single eligible keychain identity so future builds keep the
    # same signing identity. Ambiguous or missing identities use ad hoc signing.
    identities="$(security find-identity -v -p codesigning 2>/dev/null || true)"
    identity="$(awk '/"(Apple Development|Developer ID Application):/ { id=$2; count++ }
                     END { if (count == 1) print id }' <<< "$identities")"
fi
codesign --force --sign "${identity:--}" "$next"
codesign --verify --strict "$next"

if [[ -e "$APP" ]]; then
    mv "$APP" "$previous"
fi
mv "$next" "$APP"
echo "$APP"
