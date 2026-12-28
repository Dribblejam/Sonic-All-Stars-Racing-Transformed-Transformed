"""Compare the resource chunks of the same scene in the Vita build (.mux.svt, resource version 34) and the Android
build (.etc.cpu.sao, version 39): per chunk type, count, versions, chunk sizes and GPU data. Type ids are matched to
names by hashing the class names of the Android library (tools/sumo_hash.py).

usage: python tools/scene_survey.py <vita pack path> <android OBB path> [<vita pack path> <android OBB path> ...]
       e.g. racers/sonic/sonic.mux.svt data/hd/data/characters/Sonic/Sonic.etc.cpu.sao
Output: a markdown table per pair on stdout.
"""
import collections
import csv
import os
import re
import struct
import sys
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import vita_pack  # noqa: E402
from sumo_hash import sumo_hash  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..')
VITA_DATA = os.path.join(ROOT, 'vita_data')


def type_names():
    """{hash: name} for class names in the Android library and resource-ish strings, in a few spellings."""
    names = set()
    with open(os.path.join(ROOT, 'analysis', 'ASN_functions.csv')) as f:
        for row in csv.reader(f):
            if len(row) > 4:
                m = re.match(r'(?:[\w<>, *]+ )?([A-Za-z_]\w*)::', row[4])
                if m:
                    names.add(m.group(1))
    lib = open(os.path.join(ROOT, 'original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so'), 'rb').read()
    for m in re.finditer(rb'[A-Za-z_][A-Za-z0-9_]{3,40}\0', lib):
        names.add(m.group()[:-1].decode())
    out = {}
    for n in names:
        for v in (n, n.lower(), n.upper()):
            out.setdefault(sumo_hash(v) & 0x0fffffff, v)  # type ids keep the low 28 bits
    return out


SUFFIX = re.compile(rb'[A-Za-z0-9_|:/\\ .\-]{3,}?\.([A-Za-z][A-Za-z0-9_]{1,24})(?:\[|\0)')


def inventory(cpu):
    inv = collections.OrderedDict()
    for o, t, v, size, gp, gs in vita_pack.scene_chunks(cpu):
        e = inv.setdefault(t, {'n': 0, 'versions': set(), 'size': 0, 'gpu': 0, 'first': o,
                               'suffix': collections.Counter()})
        m = SUFFIX.search(cpu, o + 32, o + min(size, 0x400))
        if m:
            e['suffix'][m.group(1).decode().lower()] += 1
        e['n'] += 1
        e['versions'].add(v)
        e['size'] += size
        e['gpu'] += gs
    return inv


def label(*es):
    c = collections.Counter()
    for e in es:
        if e:
            c.update(e['suffix'])
    return '.' + c.most_common(1)[0][0] if c else '?'


def main(argv):
    if len(argv) < 3 or len(argv) % 2 == 0:
        print(__doc__)
        return 1
    names = type_names()
    obb_dir = os.path.join(ROOT, 'original', 'obb')
    obb = zipfile.ZipFile(os.path.join(obb_dir, [f for f in os.listdir(obb_dir) if f.endswith('.obb')][0]))
    for vpath, apath in zip(argv[1::2], argv[2::2]):
        v = inventory(vita_pack.mux_streams(vita_pack.read_file(VITA_DATA, vpath))[0])
        a = inventory(obb.read(apath))
        print('## %s (Vita) vs %s (Android)\n' % (vpath, apath))
        print('| type | name | Vita n | Vita ver | Vita KB | Vita GPU KB | Android n | Android ver | Android KB | Android GPU KB |')
        print('|---|---|---:|---|---:|---:|---:|---|---:|---:|')
        for t in sorted(set(v) | set(a), key=lambda t: -(v.get(t, {}).get('size', 0) + a.get(t, {}).get('size', 0))):
            ve, ae = v.get(t), a.get(t)
            cell = lambda e, k: ('-' if not e else
                                 ','.join(str(x) for x in sorted(e[k])) if k == 'versions' else
                                 str(e[k]) if k == 'n' else '%.0f' % (e[k] / 1024))
            print('| %08x | %s | %s | %s | %s | %s | %s | %s | %s | %s |' % (
                t, names.get(t) or label(ve, ae), cell(ve, 'n'), cell(ve, 'versions'), cell(ve, 'size'), cell(ve, 'gpu'),
                cell(ae, 'n'), cell(ae, 'versions'), cell(ae, 'size'), cell(ae, 'gpu')))
        print()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
