#!/bin/bash
# shot.sh NAME TRACK SECONDS : Rouge on a track, pictures each second
cd "${SASRT_REPO:?set SASRT_REPO to this folder}"; d=out/tmp/rouge/r_$1; rm -rf $d
BIN=out/mac2/mac_run SAART_SHOT_SIZE=1335x939 SAART_ADDON=$PWD/out/tmp/rouge/${ADDON:-addon$4}.zip SAART_TEST_RACER=${RACER:-0x6056df71} TRACK=$2 START_LAP=${LAP:-1} bash tools/mac/race.sh $d $3 --fps 60 --size 1335x939 --shots ${SHOTS:-1}
find $d -name '*.f32' -delete; grep -acE "LINK FAILED|GL error [1-9]|HANG" $d/log.txt
