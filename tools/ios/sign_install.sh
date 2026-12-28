#!/bin/bash
# Sign build-ios/SASRTplus.ipa with the owner's FlareStore certificate and install it on the iPhone (owner, 2026-12-12: "automate the
# ipa install of each build ... we need to sign with flarestore not my apple id"). Done locally with Apple's codesign, as FlareStore's
# own signer (zsign) does on their server: the profile embedded, its entitlements applied, the app's bundle id kept; the frameworks
# signed first. The certificate lives outside every repository (~/SAART-signing: <name>.p12 + <name>.mobileprovision; password in
# SAART_P12_PASS) and is imported into a keychain of its own there, never the login keychain.
# devicectl updates the installed app in place (Documents kept); a signature it does not accept fails the install, nothing is removed.
# usage: tools/ios/sign_install.sh [ipa]        (no install: SIGN_ONLY=1)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
IPA="${1:-$REPO/build-ios/SASRTplus.ipa}"
DEV="${SASRT_DEVICE:?set SASRT_DEVICE to your device id (xcrun devicectl list devices)}"
SIGN_DIR="$HOME/SAART-signing"
PASS="${SAART_P12_PASS:?set SAART_P12_PASS to the password of your .p12}"
P12=$(ls "$SIGN_DIR"/*.p12 | head -1)
PROF=$(ls "$SIGN_DIR"/*.mobileprovision | head -1)
KC="$SIGN_DIR/signing.keychain-db"
KCPASS=saart-signing   # (the throwaway keychain's own password: it only ever holds this certificate)
WORK=$(mktemp -d)
trap 'rm -rf "${WORK:?}"' EXIT

# the identity's SHA-1 ("  1) <sha1> \"name\""; nothing when there is none - not the "0 valid identities found" line)
ident() { security find-identity -v -p codesigning "$KC" 2>/dev/null | grep -E '^ *[0-9]+\)' | head -1 | awk '{print $2}'; }
# the keychain, once
# (the FlareStore .p12 uses a PKCS#12 encryption macOS's importer rejects - 'MAC verification failed': re-packed by openssl in the
# older form first, the unencrypted copy only in the temporary folder)
if [ ! -f "$KC" ] || [ -z "$(ident)" ]; then
    rm -f "$KC"
    security create-keychain -p "$KCPASS" "$KC"
    security set-keychain-settings "$KC"   # (no auto-lock)
    security unlock-keychain -p "$KCPASS" "$KC"
    openssl pkcs12 -in "$P12" -passin pass:"$PASS" -legacy -nodes -out "$WORK/cert.pem" 2>/dev/null \
        || openssl pkcs12 -in "$P12" -passin pass:"$PASS" -nodes -out "$WORK/cert.pem"
    openssl pkcs12 -export -in "$WORK/cert.pem" -out "$WORK/cert.p12" -passout pass:"$KCPASS" -legacy 2>/dev/null \
        || openssl pkcs12 -export -in "$WORK/cert.pem" -out "$WORK/cert.p12" -passout pass:"$KCPASS" -keypbe PBE-SHA1-3DES -certpbe PBE-SHA1-3DES -macalg sha1
    rm -f "$WORK/cert.pem"
    security import "$WORK/cert.p12" -k "$KC" -P "$KCPASS" -T /usr/bin/codesign >/dev/null
    rm -f "$WORK/cert.p12"
    security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$KCPASS" "$KC" >/dev/null
fi
security unlock-keychain -p "$KCPASS" "$KC"
# (codesign --keychain: the user's keychain search list is left alone)
ID=$(ident)
[ -n "$ID" ] || { echo "no signing identity in $KC"; exit 1; }

security cms -D -i "$PROF" > "$WORK/profile.plist"
plutil -extract Entitlements xml1 -o "$WORK/ent.plist" "$WORK/profile.plist"
grep -q "$DEV" "$WORK/profile.plist" || { echo "the profile does not list this iPhone ($DEV)"; exit 1; }

cd "$WORK"
unzip -q "$IPA"
APP=$(ls -d Payload/*.app | head -1)
rm -rf "$APP/_CodeSignature"
cp "$PROF" "$APP/embedded.mobileprovision"
for fw in "$APP"/Frameworks/*; do
    [ -e "$fw" ] && codesign -f -s "$ID" --keychain "$KC" "$fw" >/dev/null 2>&1
done
codesign -f -s "$ID" --keychain "$KC" --entitlements ent.plist "$APP"
codesign --verify --deep --strict "$APP"
VER=$(plutil -extract CFBundleVersion raw "$APP/Info.plist")
echo "signed $VER with $(security find-identity -v -p codesigning "$KC" | grep -E '^ *[0-9]+\)' | head -1 | awk -F'"' '{print $2}')"
[ "${SIGN_ONLY:-0}" = 1 ] && { mkdir -p "$REPO/build-ios" && rm -rf "$REPO/build-ios/SAART-signed.app" && cp -R "$APP" "$REPO/build-ios/SAART-signed.app"; exit 0; }
perl -e 'alarm 600; exec @ARGV' xcrun devicectl device install app --device $DEV "$APP" > install.log 2>&1 || { echo "install failed:"; tail -5 install.log; exit 1; }
echo "installed $VER on the iPhone"
