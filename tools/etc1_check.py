"""Check the runtime's C++ ETC1 decoder (runtime/etc1.cpp, used when the host GPU lacks ETC1)
against tools/etc1.py: random blocks (both modes, all codewords, flip bits, non-multiple-of-4 sizes)
plus every ETC1 texture in a sample of OBB .stz files. Exit status 1 on any byte difference.

usage: python tools/etc1_check.py [--stz N]      (needs build/etc1_check.exe)
"""
import argparse
import os
import random
import struct
import subprocess
import sys
import tempfile
import zipfile
import glob

sys.path.insert(0, os.path.dirname(__file__))
import etc1  # noqa: E402
from obb_survey import stz_sections  # noqa: E402

EXE = os.path.join("build", "etc1_check.exe")


def run_cpp(data, w, h, tmp):
    src, dst = os.path.join(tmp, "in.etc1"), os.path.join(tmp, "out.rgb")
    open(src, "wb").write(data)
    subprocess.run([EXE, src, str(w), str(h), dst], check=True)
    return open(dst, "rb").read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stz", type=int, default=12, help="OBB .stz files to sample")
    args = ap.parse_args()
    rng = random.Random(1234)
    bad = 0
    with tempfile.TemporaryDirectory() as tmp:
        cases = [(64, 64), (13, 7), (4, 4), (30, 18)]
        for w, h in cases:
            n = ((w + 3) // 4) * ((h + 3) // 4)
            data = bytes(rng.getrandbits(8) for _ in range(n * 8))
            same = run_cpp(data, w, h, tmp) == etc1.decode(data, w, h)
            bad += not same
            print(f"random {w}x{h} ({n} blocks): {'match' if same else 'MISMATCH'}")
        obb = glob.glob(os.path.join("original", "obb", "*.obb"))[0]
        zf = zipfile.ZipFile(obb)
        stz = sorted((i for i in zf.infolist() if i.filename.endswith(".stz")), key=lambda i: i.filename)
        textures = 0
        for info in rng.sample(stz, min(args.stz, len(stz))):
            secs = stz_sections(zf.read(info))
            cpu, gpu = secs[3][0], secs[5][0]
            if cpu[:4] != b"PTEX":
                continue
            for t in range(struct.unpack_from("<I", cpu, 0x10)[0]):
                tw, th, bpp, typ, goff = struct.unpack_from("<5I", cpu, 0x1c + 0x20 * t)
                if bpp != 4 or tw * th > 512 * 512:  # ETC1 = 4 bpp; keep the Python side fast
                    continue
                data = gpu[goff:goff + tw * th // 2]
                if len(data) < tw * th // 2:
                    continue
                textures += 1
                if run_cpp(data, tw, th, tmp) != etc1.decode(data, tw, th):
                    bad += 1
                    print(f"MISMATCH {info.filename} texture {t} {tw}x{th}")
        print(f"OBB: {textures} ETC1 textures compared")
    print("ETC1 decoder check:", "PASS" if bad == 0 else f"FAIL ({bad})")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
