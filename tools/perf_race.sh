#!/bin/bash
# Metered auto-races (owner, 2026-12-22: "auto run performance/heat diagnostics"): one race per line of the run list, on the installed build.
# usage: tools/perf_race.sh <out dir> <samples of 30 s> <run>...    run = name:track folder:perf mode[:launch settings]
#   e.g. tools/perf_race.sh out/tmp/perf 5 shinobi:shinobi:2 "shinobi_s55:shinobi:1:-render_scale 0.55"
# The settings are launch arguments: they hold for that launch only, the owner's stored ones stay. Summary: tools/perf_report.py <out dir>
set -u
cd "$(dirname "$0")/.."
OUT=$1; N=$2; shift 2
for r in "$@"; do
    IFS=: read -r name track mode args <<< "$r"
    hash=$(cd ./tools && python3 -c "import sys; from sumo_hash import sumo_hash; print('%08x' % sumo_hash(sys.argv[1]))" "$track") || exit 1
    echo "== $name ($track $hash, mode $mode${args:+, $args})"
    TRACK=$hash PERF=$mode APPARGS="${args:-}" STOP_ON='[power] state' STOP_COUNT=$N bash tools/autorace.sh "$OUT/$name" 7 > "$OUT/$name.txt" 2>&1
    grep 'launch failed\|link lost\|stalled\|stopped early\|finished;\|timeout;' "$OUT/$name.txt" | cut -c1-150
    grep -q 'launch failed\|link lost' "$OUT/$name.txt" && exit 1
done
exit 0
