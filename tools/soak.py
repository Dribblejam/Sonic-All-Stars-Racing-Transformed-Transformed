"""Write a saart_run argument file (@FILE) for an M13 soak: the scripted test route into a World Tour race
(tools/route.py, save fixture build/fixtures/m10_save), then endless races: the mobile build auto-accelerates, and
every 150 frames the script alternates a click on REPLAY RACE (results screen) and on OKAY (the "Top Tip" dialog
on the loading screen). Clicks that land during a race hit empty track (no HUD button there at 1280x720).

usage: python tools/soak.py MINUTES OUT_ARGS_FILE SHOT_PREFIX
then:  build/saart_run.exe <lib.so> --run-dir DIR @OUT_ARGS_FILE --health CSV --stubs TXT ...
"""
import sys

from route import route


def main(minutes, out, shot_prefix):
    frames = int(minutes * 60 * 60)
    args = ["--frames", str(frames), "--timeout", str(int(minutes * 60 + 120))]
    args += route(1280, 720)
    toggle = 0
    for f in range(8400, frames, 150):
        args += ["--click", f"{f}:{'420,340' if toggle == 0 else '640,488'}"]
        toggle ^= 1
    for f in range(10800, frames + 1, 10800):
        args += ["--screenshot", f"{f}:{shot_prefix}_{f}.png"]
    with open(out, "w") as fh:
        fh.write("\n".join(args) + "\n")
    print(f"{out}: {len(args)} words, {frames} frames")


if __name__ == "__main__":
    main(float(sys.argv[1]), sys.argv[2], sys.argv[3])
