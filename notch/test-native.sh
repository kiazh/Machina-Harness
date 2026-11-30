#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
swiftc -swift-version 6 -parse-as-library Sources/MachinaNotch/{ActivityNotices,IslandGeometry,ResidentOutbox,ScreenRequest,VoiceShortcutBinding}.swift \
    Tests/{ActivityNoticesCheck,DesktopYieldCoverageCheck,ResidentOutboxCheck,ScreenRequestCheck,VoiceShortcutBindingCheck}.swift -o "$scratch/check"
"$scratch/check" "$scratch"
