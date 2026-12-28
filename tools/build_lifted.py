"""Compile recomp/generated/*.c in parallel into build/lifted/liblifted.a.

usage: python tools/build_lifted.py [-O1] [--src recomp/generated] [--out build/lifted]
"""
import argparse
import concurrent.futures
import glob
import os
import subprocess
import sys
import time

CFLAGS = ["-std=c11", "-ffp-contract=off", "-fno-strict-aliasing", "-Wall", "-Wno-unused-function", "-Iruntime"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-O", dest="opt", default="1")
    ap.add_argument("--src", default=os.path.join("recomp", "generated"))
    ap.add_argument("--out", default=os.path.join("build", "lifted"))
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    srcs = sorted(glob.glob(os.path.join(args.src, "*.c")))
    t0 = time.time()

    def cc(src):
        obj = os.path.join(args.out, os.path.basename(src)[:-2] + ".o")
        r = subprocess.run(["clang", f"-O{args.opt}", *CFLAGS, f"-I{args.src}", "-c", src, "-o", obj],
                           capture_output=True, text=True)
        return src, obj, r.returncode, r.stderr

    objs, failed, warnings = [], [], 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count()) as ex:
        for src, obj, rc, err in ex.map(cc, srcs):
            warnings += err.count("warning:")
            if rc:
                failed.append((src, err))
            else:
                objs.append(obj)
    for src, err in failed[:3]:
        print(f"FAILED {src}\n{err[:3000]}")
    if failed:
        sys.exit(1)
    lib = os.path.join(args.out, "liblifted.a")
    if os.path.exists(lib):
        os.remove(lib)
    subprocess.run(["llvm-ar", "rcs", lib, *objs], check=True)
    print(f"compiled {len(objs)} files, {warnings} warnings, {time.time() - t0:.0f}s -> {lib}")


if __name__ == "__main__":
    main()
