D="${SASRT_DEVICE:?set SASRT_DEVICE to your device id (xcrun devicectl list devices)}"; B=local.saart.allstars
closed(){ xcrun devicectl --timeout 30 device info processes --device $D > out/tmp/ss/procs.txt 2>&1 || { echo "cannot list processes"; return 1; }; ! grep -qi 'SAART.app' out/tmp/ss/procs.txt; }
put(){ for i in 1 2 3 4; do closed || { echo "game open or phone unreachable - $1 not copied"; return 1; }; xcrun devicectl --timeout $3 device copy to --device $D --domain-type appDataContainer --domain-identifier $B --source $1 --destination $2 > out/tmp/ss/put.txt 2>&1 && { echo "copied $1"; return 0; }; echo "retry $1: $(tail -1 out/tmp/ss/put.txt | cut -c1-120)"; sleep 3; done; return 1; }
# (owner, 2026-12-22: "Always interrupt gameplay to install a new build": SAART+ closed first, found by its own bundle path)
stop_app(){ xcrun devicectl --timeout 30 device info apps --device $D --bundle-id $B --json-output out/tmp/ss/apps.json >/dev/null 2>&1 || return 1
  xcrun devicectl --timeout 30 device info processes --device $D --json-output out/tmp/ss/procs.json >/dev/null 2>&1 || return 1
  P=$(python3 -c "
import json; from urllib.parse import unquote as u
a=u(json.load(open('out/tmp/ss/apps.json'))['result']['apps'][0]['url'])
print(next((p['processIdentifier'] for p in json.load(open('out/tmp/ss/procs.json'))['result']['runningProcesses'] if u(p.get('executable','')).startswith(a)),''))")
  [ -z "$P" ] || { xcrun devicectl --timeout 30 device process terminate --device $D --pid $P >/dev/null 2>&1; echo "closed the running game"; sleep 3; }; }
closed || stop_app
closed || { echo "game open or phone unreachable - stopped"; exit 1; }
put out/tmp/cc/addon_send.zip Documents/original/SAARTplus.zip 1800 && put out/SAARTplus_tune.zip Documents/original/SAARTplus_tune.zip 900 && echo ZIPS COPIED
xcrun devicectl --timeout 60 device info files --device $D --domain-type appDataContainer --domain-identifier $B --subdirectory Documents/original 2>/dev/null | grep -i saartplus
