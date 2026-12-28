#!/bin/sh
# Builds tools/ext/libwemtx.dylib from tools/wem_transcode.c + LibAtrac9 + vgmstream's HEVAG table.
# tools/ext/ (not committed) holds the third-party sources:
#   git clone --depth 1 https://github.com/Thealexbarney/LibAtrac9 tools/ext/LibAtrac9          (MIT, owner-approved)
#   git clone --depth 1 --filter=blob:none --sparse https://github.com/vgmstream/vgmstream tools/ext/vgmstream
#   (cd tools/ext/vgmstream && git sparse-checkout set src/coding src/meta)                      (ISC)
set -e
cd "$(dirname "$0")/ext"
psv=vgmstream/src/coding/psv_decoder.c
{ echo "/* generated from $psv (vgmstream, ISC licence: see vgmstream/COPYING) */"
  sed -n '/^static const float hevag_coefs_f\[128\]\[4\] = {/,/^};/p' "$psv"; } > hevag_coefs.h
test "$(grep -c '^    {' hevag_coefs.h)" = 128
clang -O2 -shared -fPIC -o libwemtx.dylib -I. -ILibAtrac9/C/src ../wem_transcode.c LibAtrac9/C/src/*.c
echo built "$(pwd)/libwemtx.dylib"
