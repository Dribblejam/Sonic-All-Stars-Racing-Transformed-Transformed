#!/bin/sh
# Make the app icon from the owner's APK: res/mipmap/ic_launcher.png (the game's launcher art, 192x192) becomes
# a single-size 1024x1024 iOS app icon, and ic_launcher_monochrome.png (Android's themed icon) the "tinted"
# variant. Output: an asset catalog in the build folder (gitignored), never in the repo. Called by build_app.sh.
#
# usage: sh tools/ios/make_icon.sh [OUT_DIR]        (default OUT_DIR: build-ios)  -> OUT_DIR/AppIcon.xcassets
set -e
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
APK="$(ls "$REPO"/original/*.apk 2>/dev/null | head -1)"
OUT="${1:-$REPO/build-ios}"
CAT="$OUT/AppIcon.xcassets"
SET="$CAT/AppIcon.appiconset"

if [ ! -f "$APK" ]; then echo "make_icon: no .apk in original/; the app will have no icon"; exit 0; fi
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
unzip -q -o "$APK" res/mipmap/ic_launcher.png res/mipmap/ic_launcher_monochrome.png -d "$TMP" || true
if [ ! -f "$TMP/res/mipmap/ic_launcher.png" ]; then echo "make_icon: no res/mipmap/ic_launcher.png in the APK"; exit 0; fi

rm -rf "$CAT"
mkdir -p "$SET"
printf '{\n  "info" : { "author" : "xcode", "version" : 1 }\n}\n' > "$CAT/Contents.json"
sips -s format png -z 1024 1024 "$TMP/res/mipmap/ic_launcher.png" --out "$SET/icon.png" >/dev/null
TINTED=""
if [ -f "$TMP/res/mipmap/ic_launcher_monochrome.png" ]; then
  sips -s format png -z 1024 1024 "$TMP/res/mipmap/ic_launcher_monochrome.png" --out "$SET/tinted.png" >/dev/null
  TINTED=',
    { "appearances" : [ { "appearance" : "luminosity", "value" : "tinted" } ],
      "filename" : "tinted.png", "idiom" : "universal", "platform" : "ios", "size" : "1024x1024" }'
fi
cat > "$SET/Contents.json" <<EOF
{
  "images" : [
    { "filename" : "icon.png", "idiom" : "universal", "platform" : "ios", "size" : "1024x1024" }$TINTED
  ],
  "info" : { "author" : "xcode", "version" : 1 }
}
EOF
echo "make_icon: $SET"
