#!/bin/bash
# Automated test race on the owner's iPhone (runtime/autorace.cpp): arms the app with Documents/autorace.txt, launches it with
# devicectl, waits for '[autorace] race over' in the session log (or a crash / the time limit) and pulls the log.
# The phone must be unlocked with the screen on (devicectl cannot launch onto a locked phone).
# TRACK=hash (sumo_hash of the track folder), PERF=1 / 2 (platform/ios/ios_power.mm: metered; 2 + effects off in turn), APPARGS="-render_scale 0.55" (settings
# for this launch only, the stored ones untouched)
# RACER=hash: the driver (sumo_hash, Rouge 0x602bdf46; default Sonic)
# START_LAP=n (2 by default - owner, 2026-12-23; 1 = a whole race)
# CAPTURE="x y z fx fy;...": a draw capture + light breakdown when the camera is within 20 units (Documents/logs/gltrace)
# usage: [STOP_ON=text [STOP_COUNT=n]] tools/autorace.sh [output dir] [minutes, default 15]   (STOP_ON: plain text the app counts in its log)
set -u
DEV="${SASRT_DEVICE:?set SASRT_DEVICE to your device id (xcrun devicectl list devices)}"
APP=local.saart.allstars
OUT=${1:-out/device_logs/auto_$(date +%m%d_%H%M%S)}
MINUTES=${2:-15}
mkdir -p "$OUT"
TMP=$(mktemp -d)
trap 'rm -rf "${TMP:?}"' EXIT
# (every devicectl call limited to 2 min: a copy from a sleeping phone hung for good, 2026-12-12; macOS has no timeout(1))
dc() { perl -e 'alarm 120; exec @ARGV' xcrun devicectl device "$@" >/dev/null 2>&1; }
pull() { rm -f "$2"; dc copy from --device $DEV --domain-type appDataContainer --domain-identifier $APP --source Documents/logs/session.txt \
    --destination "$2" && [ -s "$2" ]; }  # (a failed copy can leave an empty file)
retry() { for _ in 1 2 3; do "$@" && return 0; sleep 2; done; return 1; }

# the flag (its lines: texts the app counts in its log, STOP_ON's) and an empty status file in place before the launch
{ [ -n "${TRACK:-}" ] && echo "track=$TRACK"; [ -n "${RACER:-}" ] && echo "racer=$RACER"; [ -n "${PERF:-}" ] && echo "perf=$PERF"; echo "lap=${START_LAP:-2}"; [ -n "${CAPTURE:-}" ] && printf '%s\n' "$CAPTURE" | tr ';' '\n' | sed 's/^/capture=/'; printf '%s' "${STOP_ON:-}"; } > "$TMP/autorace.txt"
: > "$TMP/empty.txt"
retry dc copy to --device $DEV --domain-type appDataContainer --domain-identifier $APP --source "$TMP/autorace.txt" \
    --destination Documents/autorace.txt || { echo "could not copy the flag (phone connected?)"; exit 1; }
retry dc copy to --device $DEV --domain-type appDataContainer --domain-identifier $APP --source "$TMP/empty.txt" \
    --destination Documents/logs/autorace_status.txt || true
if ! xcrun devicectl device process launch --device $DEV --terminate-existing $APP ${APPARGS:+-- $APPARGS} > "$TMP/launch.txt" 2>&1; then
    echo "launch failed (phone locked?):"; tail -3 "$TMP/launch.txt"; exit 1
fi
echo "launched; waiting up to $MINUTES min for the race to finish"
# (polls only Documents/logs/autorace_status.txt - a few lines the app rewrites every 5 s: phase, race_over, frame, the watched counts.
# The whole growing log every 30 s wedged the phone link twice mid-race, 2026-12-12; the log is pulled once, at the end)
status_pull() { rm -f "$1"; dc copy from --device $DEV --domain-type appDataContainer --domain-identifier $APP \
    --source Documents/logs/autorace_status.txt --destination "$1" && [ -s "$1" ]; }
start=$(date +%s)
status=timeout
last_frame=-1; still=0; last_phase=""
while [ $(( $(date +%s) - start )) -lt $(( MINUTES * 60 )) ]; do
    sleep 20
    if ! retry status_pull "$TMP/st.txt"; then
        fails=$((${fails:-0} + 1))
        echo "  $(( ($(date +%s) - start) / 60 )) min: status pull failed ($fails in a row) - the phone link may be stuck (owner's fix so far: reboot the phone)"
        [ "$fails" -ge 6 ] && { status="phone link lost"; break; }
        continue
    fi
    fails=0
    phase=$(awk '$1=="phase"{print $2}' "$TMP/st.txt"); frame=$(awk '$1=="frame"{print $2}' "$TMP/st.txt")
    count=$(awk '$1=="count"{print $2; exit}' "$TMP/st.txt")
    [ "$phase" != "$last_phase" ] && echo "  $(( ($(date +%s) - start) / 60 )) min: $phase" && last_phase=$phase
    if [ "$(awk '$1=="race_over"{print $2}' "$TMP/st.txt")" = 1 ]; then status=finished; break; fi
    if [ -n "${STOP_ON:-}" ] && [ "${count:-0}" -ge "${STOP_COUNT:-1}" ]; then
        status="stopped early: '$STOP_ON' logged $count time(s)"; break
    fi
    if [ "$frame" = "$last_frame" ]; then still=$((still + 1)); else still=0; last_frame=$frame; fi
    if [ $still -ge 4 ]; then status="stalled: no new frame for 80 s (hang, crash, or the app in the background - see Documents/logs)"; break; fi
done
# the app stopped (owner, 2026-12-12: "kill app and pull after race end"): found by its bundle path (SAART and SAART+ both run 'SAART'),
# then the whole log pulled
stop_app() {
    dc info apps --device $DEV --bundle-id $APP --json-output "$TMP/apps.json" || return 1
    dc info processes --device $DEV --json-output "$TMP/procs.json" || return 1
    local pid
    pid=$(python3 - "$TMP/apps.json" "$TMP/procs.json" <<'PY'
import json, sys
from urllib.parse import unquote
url = unquote(json.load(open(sys.argv[1]))['result']['apps'][0]['url']).replace('file://', '')
for p in json.load(open(sys.argv[2]))['result']['runningProcesses']:
    exe = unquote(p.get('executable', '')).replace('file://', '')
    if exe.startswith(url):
        print(p['processIdentifier'])
        break
PY
)
    [ -n "$pid" ] || { echo "app not running"; return 0; }
    dc process terminate --device $DEV --pid "$pid" && echo "app stopped (pid $pid)"
}
sleep 5
stop_app || echo "could not stop the app"
sleep 2
retry pull x "$OUT/session.txt"
shot() {   # (the race screenshots, runtime/autorace.cpp; absent if the race ended first)
    rm -f "$OUT/shot_$1.png" "$OUT/shot_$1.f32"
    dc copy from --device $DEV --domain-type appDataContainer --domain-identifier $APP --source Documents/logs/autorace_shot_$1.png \
        --destination "$OUT/shot_$1.png" || rm -f "$OUT/shot_$1.png"
    [ -f "$OUT/shot_$1.png" ] && dc copy from --device $DEV --domain-type appDataContainer --domain-identifier $APP \
        --source Documents/logs/autorace_shot_$1.png.f32 --destination "$OUT/shot_$1.f32"
}
if [ -z "${NOSHOTS:-}" ]; then   # (NOSHOTS=1: the log only, for heat runs)
for k in $(seq 1 4 42); do   # (four at a time)
    P=""; for j in $k $((k + 1)) $((k + 2)) $((k + 3)); do [ $j -le 42 ] && { shot $j & P="$P $!"; }; done; wait $P
done
for k in $(seq 1 20); do   # (the bridge burst)
    dc copy from --device $DEV --domain-type appDataContainer --domain-identifier $APP --source Documents/logs/autorace_bridge_$k.png \
        --destination "$OUT/bridge_$k.png" || rm -f "$OUT/bridge_$k.png"
done
for k in 1 2 3 4; do   # (Dragon Canyon's cave pictures)
    dc copy from --device $DEV --domain-type appDataContainer --domain-identifier $APP --source Documents/logs/autorace_cave_$k.png \
        --destination "$OUT/cave_$k.png" || rm -f "$OUT/cave_$k.png"
done
fi
ls "$OUT"/shot_*.png 2>/dev/null | wc -l | xargs -I{} echo "{} screenshots pulled"
echo "$status; log in $OUT/session.txt"
grep "\[autorace\]" "$OUT/session.txt" 2>/dev/null | head -20
