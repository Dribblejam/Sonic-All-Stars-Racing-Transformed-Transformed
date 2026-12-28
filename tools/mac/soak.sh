#!/bin/bash
# Every track once on the Mac bench, three at a time: crash, hang, link failures, state / uniform records that disagreed, GL errors, and a picture each.
# usage: [ARGS="more options" MEASURE=s BIN=out/mac/mac_run] tools/mac/soak.sh OUTDIR [track folder names...]
cd "$(dirname "$0")/../.."; O=$1; shift; mkdir -p "$O"; export BIN=${BIN:-out/mac/mac_run} O
python3 - "$@" > "$O/list" <<'P'
import re, sys
sys.path.insert(0, 'tools')
from sumo_hash import sumo_hash
s = open('tools/saartplus_build.py').read()
g = lambda n: eval(re.search(n + r' = (\[.*?\])', s, re.S)[1])
for t in sys.argv[1:] or sorted(set(g('\nNEW_TRACKS') + g('\nVITA_REPLACED_TRACKS'))):
    print(t, '0x%08x' % sumo_hash({'allstarfinale': 'asnfinale'}.get(t, t)))
P
one() {
  TRACK=$2 bash tools/mac/race.sh "$O/$1" 130 --fps 60 --measure ${MEASURE:-14} --shots 8 ${ARGS:-} > /dev/null 2>&1; r=$?
  L=$O/$1/log.txt; n() { grep -acE "$1" "$L"; }
  echo "$1 exit $r, race $(n 'race running'), link failures $(n 'LINK FAILED'), records wrong $(n 'disagreed'), GL errors $(n 'GL error [1-9]'), uniform mismatches $(grep -aoE 'mismatches [0-9]+' "$L" | sort -u | tr '\n' ' '), $(grep -aoE '[0-9.]+ fps; a frame: [0-9.]+ M instr' "$L")"
}
export -f one
xargs -P 3 -L 1 bash -c 'one "$0" "$1"' < "$O/list" | tee "$O/result.txt"
