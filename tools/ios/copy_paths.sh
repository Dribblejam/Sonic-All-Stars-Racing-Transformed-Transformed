#!/bin/bash
# Copy the recorded trailer drives (Documents/paths, runtime/trailer.cpp) between the two apps on the iPhone.
# usage: tools/ios/copy_paths.sh to-original | to-plus      (from SAART+ to SAART | from SAART to SAART+)
set -euo pipefail
D="${SASRT_DEVICE:?set SASRT_DEVICE to your device id (xcrun devicectl list devices)}"; P=local.saart.allstars; O=local.saart.recomp
case "${1:-}" in to-original) F=$P; T=$O;; to-plus) F=$O; T=$P;; *) sed -n 2,3p "$0"; exit 2;; esac
W=$(mktemp -d); trap 'rm -rf "${W:?}"' EXIT
xcrun devicectl --timeout 60 device copy from --device $D --domain-type appDataContainer --domain-identifier $F --source Documents/paths --destination "$W/paths" >/dev/null
n=0
while IFS= read -r f; do
    xcrun devicectl --timeout 60 device copy to --device $D --domain-type appDataContainer --domain-identifier $T --source "$f" --destination "Documents/paths/$(basename "$f")" >/dev/null
    echo "copied $(basename "$f")"; n=$((n + 1))
done < <(find "$W" -name '*.path')
echo "$n drives copied"
