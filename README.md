# SASRT+

An unofficial, personal fan project: Sonic & All-Stars Racing Transformed (Android, 32-bit ARM) statically recompiled to run natively on 64-bit iOS,
with reworked rendering and tools that convert content from the owner's console and PC copies.

**No game files are included, and none will be provided.** The code reads everything from copies of the game you own. Online services are not supported.

## What is here
- `tools/` - the ARM to C lifter, its tests against Unicorn, and the content and texture converters
- `runtime/` - loader, memory, threads, imports, OpenGL ES bridge, shadows, AO, upscaling
- `platform/` - the iOS app and a desktop test bench
- `third_party/mfg` - third-party code under its own licence (see its LICENSE)

## State of this copy
This is a snapshot of a working private project. Lists extracted from the game are left out (`analysis/README.md`), and two of them have no generating script here
yet, so it does not build from a fresh clone as it is. Comments that point to `NOTES.md` or `analysis/*.md` refer to private notes that are not included.

Building needs a Mac with Xcode, CMake 3.20+, Python 3 with `capstone`, `pyelftools` and `unicorn`, ANGLE (`tools/ios/build_angle.sh`), and your own game
files in `original/`. The steps are in `tools/ios/build_app.sh`. Phone scripts read `SASRT_DEVICE` (your device id) and `SAART_P12_PASS`.
The project was called SAART+ before; the code and file names still say so.

## Legal
Not affiliated with or endorsed by SEGA or Sumo Digital. All names and trademarks belong to their owners.
