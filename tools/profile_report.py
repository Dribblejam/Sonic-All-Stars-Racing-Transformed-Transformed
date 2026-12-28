"""Report for the in-app sampling profiler (platform/ios/ios_profiler.mm, logs/profile.txt).

usage: python tools/profile_report.py <profile.txt> [--top 40] [--dsym DIR]

The PCs are host addresses in the app's main image; they are symbolized with atos against the build's dSYM
(out/dsym/<image UUID>/SAART.app.dSYM, kept by hand after each profiling build). The lifted C carries
`#line <guest addr> "guest"`, so atos reports a lifted function's samples with the guest instruction's address as the
line number. Output per thread: the busiest functions (lifted: guest address and demangled name from
analysis/ASN_functions.csv; host: the host symbol) and, for the top lifted ones, their busiest guest instructions.
"""
import argparse
import collections
import csv
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
IMAGE_BASE_CSV = 0x10000
SYSNAMES = {}  # PC -> name for PCs outside the app image (written by the phone)  # ASN_functions.csv addresses are file offsets; guest addresses are + 0x10000


def read_profile(path):
    head, threads, cur = None, collections.OrderedDict(), None
    for line in open(path):
        line = line.strip()
        if line.startswith("#"):
            head = line
        elif line.startswith("thread "):
            name, total = line[len("thread "):].rsplit(" ", 1)  # (names may hold spaces: "thread (SlRenderer)")
            name = name.replace(" ", "_")
            cur = threads[name] = {"total": int(total), "pcs": {}}
        elif line and cur is not None:
            parts = line.split(None, 2)
            cur["pcs"][int(parts[0], 16)] = int(parts[1])
            if len(parts) > 2:  # named on the phone (a system library): symbol+offset(library)
                SYSNAMES[int(parts[0], 16)] = re.sub(r"\+0x[0-9a-f]+", "", parts[2])
    m = re.search(r"image (\S+) load 0x([0-9a-f]+)", head or "")
    if not m:
        sys.exit("no image line in the profile")
    return m.group(1), int(m.group(2), 16), head, threads


def symbolize(dsym, load, pcs):
    dwarf = os.path.join(dsym, "Contents", "Resources", "DWARF", "SAART")
    with tempfile.NamedTemporaryFile("w", delete=False) as f:
        for pc in pcs:
            f.write("0x%x\n" % pc)
        name = f.name
    out = subprocess.run(["atos", "-o", dwarf, "-arch", "arm64", "-l", "0x%x" % load, "-f", name],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    os.unlink(name)
    res = {}
    for pc, line in zip(pcs, out):
        fn = line.split(" (in ")[0].strip()
        if pc in SYSNAMES:
            fn = SYSNAMES[pc]
        m = re.search(r"\(guest:(\d+)\)", line)
        res[pc] = (fn, int(m.group(1)) if m else None)
    return res


def demangled_names():
    names = {}
    for r in csv.DictReader(open(os.path.join(ROOT, "analysis", "ASN_functions.csv"))):
        names[int(r["addr"], 16) + IMAGE_BASE_CSV] = r.get("demangled") or r.get("name") or ""
    return names


def short(fn):
    """A host function without the namespaces that take the whole column."""
    return re.sub(r"guest::|\(anonymous namespace\)::|\(.*", "", fn)[:44] or fn[:44]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("profile")
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--dsym")
    a = ap.parse_args()
    uuid, load, head, threads = read_profile(a.profile)
    dsym = a.dsym or os.path.join(ROOT, "out", "dsym", uuid, "SAART.app.dSYM")
    if not os.path.isdir(dsym):
        sys.exit("dSYM for image %s not found (%s)" % (uuid, dsym))
    pcs = sorted({pc for t in threads.values() for pc in t["pcs"]})
    sym = symbolize(dsym, load, pcs)
    names = demangled_names()
    print(head)
    allfn = collections.Counter()
    for tname, t in threads.items():
        fns, lines = collections.Counter(), collections.defaultdict(collections.Counter)
        for pc, n in t["pcs"].items():
            fn, gl = sym.get(pc, ("?", None))
            fns[fn] += n
            allfn[fn] += n
            if gl is not None:
                lines[fn][gl] += n
        tot = sum(fns.values()) or 1
        print("\n== %s: %d running samples (%d shown below)" % (tname, t["total"], tot))
        for fn, n in fns.most_common(a.top):
            m = re.match(r"fn_([0-9a-f]{8})", fn)
            desc = names.get(int(m.group(1), 16), "") if m else ""
            top = ", ".join("0x%x %d%%" % (g, 100 * c // n) for g, c in lines[fn].most_common(3)) if fn in lines else ""
            print("%5.1f%%  %-28s %s%s" % (100.0 * n / tot, short(fn), desc[:70], ("   [" + top + "]") if top else ""))
    print("\n== all threads")
    tot = sum(allfn.values()) or 1
    for fn, n in allfn.most_common(a.top):
        m = re.match(r"fn_([0-9a-f]{8})", fn)
        print("%5.1f%%  %-28s %s" % (100.0 * n / tot, short(fn), names.get(int(m.group(1), 16), "")[:70] if m else ""))


if __name__ == "__main__":
    main()
