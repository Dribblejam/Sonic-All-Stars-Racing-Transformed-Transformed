#!/bin/bash
# Apple's Power Profiler on a running metered race (tools/perf_race.sh): waits for the race, then records. usage: power_trace.sh <out.trace> [seconds]
D="${SASRT_DEVICE:?set SASRT_DEVICE to your device id (xcrun devicectl list devices)}"; T=$(mktemp)
sleep 45  # (the launch and loading; the old status file is emptied by autorace.sh)
for _ in $(seq 1 30); do
    xcrun devicectl --timeout 20 device copy from --device $D --domain-type appDataContainer --domain-identifier local.saart.allstars --source Documents/logs/autorace_status.txt --destination "$T" >/dev/null 2>&1
    grep -q 'phase racing' "$T" && break
    sleep 4
done
sleep 15
PID=$(xcrun devicectl --timeout 30 device info processes --device $D 2>/dev/null | awk '/SAART.app\/SAART/{print $1; exit}')
[ -n "$PID" ] || { echo 'game not running'; exit 1; }
xcrun xctrace record --template 'Power Profiler' --device $D --attach "$PID" --time-limit "${2:-60}s" --output "$1" --no-prompt 2>&1 | tail -4
