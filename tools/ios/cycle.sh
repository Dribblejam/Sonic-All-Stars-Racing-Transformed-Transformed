#!/bin/bash
# One test cycle on the owner's iPhone (owner, 2026-12-12: "automate the ipa install of each build also so its all one nice cycle"):
#   1. the app built (tools/ios/build_app.sh) - skipped with NO_BUILD=1;
#   2. the add-on and tuning zips copied to Documents/original/ when they differ from the phone's (cmp-verified);
#   3. the .ipa signed with the owner's FlareStore certificate and installed (tools/ios/sign_install.sh), also copied to Documents;
#   4. the automated race (tools/autorace.sh): the app launched, the race driven, the app stopped, the log pulled.
# The phone must be unlocked with the screen on (auto-lock Never).
# usage: [NO_BUILD=1] [STOP_ON=text [STOP_COUNT=n]] tools/ios/cycle.sh [log dir] [race minutes]   (STOP_ON: tools/autorace.sh early stop)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"
DEV="${SASRT_DEVICE:?set SASRT_DEVICE to your device id (xcrun devicectl list devices)}"
APPID=local.saart.allstars
TMP=$(mktemp -d)
trap 'rm -rf "${TMP:?}"' EXIT
dc() { perl -e 'alarm 600; exec @ARGV' xcrun devicectl device "$@" >/dev/null 2>&1; }
# copy to the phone and read back until identical (3 tries)
put() {
    for _ in 1 2 3; do
        dc copy to --device $DEV --domain-type appDataContainer --domain-identifier $APPID --source "$1" --destination "$2" &&
        dc copy from --device $DEV --domain-type appDataContainer --domain-identifier $APPID --source "$2" --destination "$TMP/back" &&
        cmp -s "$1" "$TMP/back" && { rm -f "$TMP/back"; echo "  $2: copied, identical"; return 0; }
    done
    echo "  $2: COPY FAILED"; return 1
}

if [ "${NO_BUILD:-0}" != 1 ]; then
    echo "== 1. app build"
    bash tools/ios/build_app.sh > "$TMP/build.log" 2>&1 || { grep -m5 "error:" "$TMP/build.log"; exit 1; }
fi
VER=$(unzip -p build-ios/SASRTplus.ipa 'Payload/*.app/Info.plist' | plutil -extract CFBundleVersion raw -)
echo "== app $VER"

echo "== 2. add-on zips (copied only when the phone's differ)"
for z in SAARTplus.zip SAARTplus_tune.zip; do
    [ -f "out/$z" ] || continue
    sum=$(shasum "out/$z" | cut -c1-40)
    if [ "$(cat "out/.$z.on_phone" 2>/dev/null)" = "$sum" ]; then echo "  $z: unchanged"; continue; fi
    put "out/$z" "Documents/original/$z" && echo "$sum" > "out/.$z.on_phone"
done

echo "== 3. sign (FlareStore certificate) and install"
tools/ios/sign_install.sh
put build-ios/SASRTplus.ipa Documents/SASRTplus.ipa || true

echo "== 4. automated race"
tools/autorace.sh "${1:-out/device_logs/auto_$(date +%m%d_%H%M%S)}" "${2:-15}"
