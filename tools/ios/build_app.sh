#!/bin/sh
# Build the iOS app (arm64, iOS 17+) on a Mac and package an unsigned SASRTplus.ipa for Sideloadly / AltStore.
# Needs: Xcode, CMake >= 3.20, Python 3 with capstone + pyelftools, ANGLE from tools/ios/build_angle.sh,
# and the owner's files in original/ (used only to generate the lifted C; nothing from them goes in the .ipa).
#
# usage: sh tools/ios/build_app.sh            -> build-ios/SASRTplus.ipa
set -e
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"

if [ ! -f original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so ]; then
  echo "original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so not found (copy your original/ folder here)"; exit 1
fi
if ! ls recomp/generated/*.c >/dev/null 2>&1; then
  echo "== generating lifted C (python3 tools/lift.py all)"
  python3 tools/lift.py all
fi

echo "== app icon (from the .apk in original/, into build-ios/)"
sh tools/ios/make_icon.sh build-ios

echo "== configuring (Xcode project in build-ios/)"
cmake -S . -B build-ios -G Xcode \
  -DCMAKE_SYSTEM_NAME=iOS \
  -DCMAKE_OSX_ARCHITECTURES=arm64 \
  -DCMAKE_OSX_DEPLOYMENT_TARGET=17.0 \
  -DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO

echo "== building (the lifted code takes a while the first time)"
cmake --build build-ios --config Release --target SAART -- -sdk iphoneos -quiet

APP="$(find build-ios -path '*Release-iphoneos/SAART.app' -type d | head -1)"
if [ -z "$APP" ]; then echo "SAART.app not found under build-ios"; exit 1; fi
# the game must not be bundled: refuse to package if anything from original/ ended up in the app
if find "$APP" -name '*.obb' -o -name '*.apk' -o -name 'libASN_App_Android_10_Unity.so' | grep -q .; then
  echo "refusing to package: game files found inside $APP"; exit 1
fi
echo "== packaging"
rm -rf build-ios/Payload build-ios/SASRTplus.ipa
mkdir -p build-ios/Payload
cp -R "$APP" build-ios/Payload/
(cd build-ios && zip -qry SASRTplus.ipa Payload)
rm -rf build-ios/Payload
ls -lh build-ios/SASRTplus.ipa
echo "Install it with Sideloadly or AltStore (see analysis/m14_ios.md)."
