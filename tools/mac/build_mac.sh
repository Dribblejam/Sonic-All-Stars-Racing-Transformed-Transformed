#!/bin/bash
# The Mac test bench (platform/desktop/mac_run.mm): same sources and flags as the app. usage: tools/mac/build_mac.sh [extra runtime flags]; output out/mac/mac_run (OUT=folder LCF='lifted code flags' LDF='link flags': a variant beside it)
set -eu
cd "$(dirname "$0")/../.."
O=${OUT:-out/mac}; mkdir -p $O/obj; export O
python3 - <<'P'
import os, re
O = os.environ['O']
s = open('platform/ios/ios_app.mm').read()
i = s.index('    const int ao_level ='); j = s.index('    guest::host_log(std::string("[ios] build ")')
open(O + '/mac_cfg.inc', 'w').write(s[i:j])
i = s.index('registerDefaults:@{') + 19; open(O + '/mac_defaults.inc', 'w').write(s[i:s.index('}];', i)])
P
F="-arch arm64 -mmacosx-version-min=14.0 -gline-tables-only -I$O -Iruntime -Irecomp/generated -Iplatform/common -Iplatform/ios"
cat > $O/mk <<M
CX = clang++ $F -std=c++17 -O3 -DNDEBUG ${*:-}
CC = clang $F ${LCF:-} -std=c11 -O2 -ffp-contract=off -fno-strict-aliasing -w
RT = \$(patsubst %.cpp,$O/obj/%.o,\$(wildcard runtime/*.cpp runtime/android/*.cpp platform/common/*.cpp) platform/desktop/host_vmem.cpp)
MM = $O/obj/mac_run.o $O/obj/ios_text.o
LF = \$(patsubst recomp/generated/%.c,$O/obj/%.o,\$(wildcard recomp/generated/*.c))
$O/mac_run: \$(RT) \$(MM) \$(LF)
	clang++ -arch arm64 -mmacosx-version-min=14.0 ${LDF:-} -o \$@ \$^ -framework Foundation -framework QuartzCore -framework Metal -framework CoreText -framework CoreGraphics -lz -lIOReport
$O/obj/%.o: %.cpp
	@mkdir -p \$(dir \$@)
	\$(CX) -MMD -c -o \$@ \$<
$O/obj/%.o: platform/desktop/%.mm $O/mac_cfg.inc
	\$(CX) -MMD -fobjc-arc -c -o \$@ \$<
$O/obj/%.o: platform/ios/%.mm
	\$(CX) -MMD -fobjc-arc -c -o \$@ \$<
$O/obj/%.o: recomp/generated/%.c
	\$(CC) -c -o \$@ \$<
-include \$(RT:.o=.d) \$(MM:.o=.d)
M
# (a folder copied from another OUT: its .d files name that one's objects, so a changed header rebuilt nothing - the scene in negative colours, 2026-12-26)
find $O/obj -name '*.d' | while read -r d; do head -1 "$d" | grep -q "^$O/" || rm -f "$d" "${d%.d}.o"; done
make -s -k -j8 -f $O/mk
