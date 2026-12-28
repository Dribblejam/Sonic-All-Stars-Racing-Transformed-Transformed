#!/bin/bash
# One automatic race on the Mac test bench. usage: [BIN=out/mac/mac_run] TRACK=0x<hash> tools/mac/race.sh OUTDIR [seconds] [mac_run options]; settings: tools/mac/settings.txt
set -eu
cd "$(dirname "$0")/../.."
O=$1; S=${2:-150}; shift; [ $# -gt 0 ] && shift
mkdir -p "$O/userdata" "$O/logs/gltrace"; F="$O/userdata/data/data/com.sega.sonic.transformed/files"; mkdir -p "$F"
# (the owner's save, a copy: without one the game starts its first-run tutorial)
[ -n "${KEEP:-}" ] || cp "${SAVE:-out/save_backups/iphoneduo_20261126_ryo}"/*.dat "$F/"
rm -f "$O/logs/autorace_status.txt"
{ echo "track=${TRACK:-0}"; echo "lap=${START_LAP:-2}"; } > "$O/autorace.txt"
export SAART_ANGLE_DIR="${SAART_ANGLE_DIR:-/Applications/Discord.app/Contents/Frameworks/Electron Framework.framework/Versions/A/Libraries}"
exec "${BIN:-out/mac/mac_run}" "$O" tools/mac/settings.txt --seconds "$S" "$@" > "$O/log.txt" 2>&1
