#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
swiftc -swift-version 6 -parse-as-library Sources/MachinaNotch/{ActivityNotices,IslandGeometry,MakiWaveField,ResidentOutbox,ScreenRequest,VoiceReplyPolicy,VoiceShortcutBinding}.swift \
    Tests/{ActivityNoticesCheck,DesktopYieldCoverageCheck,IslandCadenceCheck,MakiOperatorFixCheck,NotchPolishCheck,ResidentOutboxCheck,ScreenRequestCheck,VoicePrivacyCheck,VoiceShortcutBindingCheck}.swift -o "$scratch/check"
"$scratch/check" "$scratch"
