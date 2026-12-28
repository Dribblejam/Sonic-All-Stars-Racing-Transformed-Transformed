#!/bin/bash
# menu.sh NAME SECONDS TAPS : no race, taps through the menus
cd "${SASRT_REPO:?set SASRT_REPO to this folder}"; d=out/tmp/rouge/m_$1; rm -rf $d; F=$d/userdata/data/data/com.sega.sonic.transformed/files; mkdir -p $d/logs/gltrace $F; cp out/save_backups/iphoneduo_20261126_ryo/*.dat $F/
export SAART_ANGLE_DIR="/Applications/Discord.app/Contents/Frameworks/Electron Framework.framework/Versions/A/Libraries" SAART_SHOT_SIZE=1335x939 SAART_ADDON=$PWD/out/tmp/rouge/${ADDON:-addon}.zip SAART_TAPS="$3"
out/mac2/mac_run $d tools/mac/settings.txt --seconds $2 --fps 60 --size 1335x939 --shots 1 > $d/log.txt 2>&1; find $d -name '*.f32' -delete
