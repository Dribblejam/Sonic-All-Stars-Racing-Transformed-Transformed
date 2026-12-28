"""One add-on zip from the add-on and the tuning zip (owner, 2026-12-28: "make the single add on zip"): each entry's stored bytes copied as they are, the add-on's
in their order, then the tuning files. A file in both: data/hd/saartplus/ is the tuning zip's (the app looks there first), anything else the
add-on's (the game reads those from the merged add-on only, and its cars.xml has the custom racers). No zip64 records: the runtime and the game read 32-bit offsets.
usage: python3 tools/single_zip.py ADDON.zip TUNE.zip OUT.zip [OBB]"""
import os
import struct
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor

LIMIT = (1 << 32) - 1
zipfile.ZIP64_LIMIT = LIMIT
STAMP = 'data/hd/saartplus/tune_build.txt'  # (ios_files.mm: a zip with this in it is a single one, an older tuning zip is removed)


def main(addon, tune, out, obb=None):
    a, t = zipfile.ZipFile(addon), zipfile.ZipFile(tune)
    assert STAMP in t.namelist() and STAMP not in a.namelist()
    own = set(a.namelist())
    over = {n for n in t.namelist() if n.startswith('data/hd/saartplus/')}
    kept = own - over
    print('in both, the add-on\'s kept:', sorted(set(t.namelist()) & kept))
    want = {}
    with zipfile.ZipFile(out + '.part', 'w') as o:
        for z, skip in ((a, over), (t, kept)):
            with open(z.filename, 'rb') as f:
                for i in sorted(z.infolist(), key=lambda i: i.header_offset):
                    if i.filename in skip:
                        continue
                    f.seek(i.header_offset)
                    h = f.read(30)
                    assert h[:4] == b'PK\3\4' and not i.flag_bits & 8, i.filename
                    n, x = struct.unpack_from('<HH', h, 26)
                    left = 30 + n + x + i.compress_size
                    f.seek(i.header_offset)
                    i.header_offset = o.fp.tell()
                    while left:
                        b = f.read(min(left, 1 << 24))
                        assert b, i.filename
                        o.fp.write(b)
                        left -= len(b)
                    assert i.filename not in want
                    o.filelist.append(i)
                    o.NameToInfo[i.filename] = i
                    want[i.filename] = i.CRC
        o.start_dir = o.fp.tell()
        o._didModify = True
    names = sorted(want)

    def check(part):
        q = zipfile.ZipFile(out + '.part')
        for n in part:
            assert q.getinfo(n).CRC == want[n] and not q.getinfo(n).extra, n
            with q.open(n) as s:
                while s.read(1 << 22):
                    pass  # (the reader checks the CRC at the end)
        return len(part)
    with ThreadPoolExecutor(4) as ex:
        good = sum(ex.map(check, [names[k::4] for k in range(4)]))
    size = os.path.getsize(out + '.part')
    total = size + (os.path.getsize(obb) if obb else 0)
    assert good == len(want) and total < LIMIT, (good, len(want), total)
    os.replace(out + '.part', out)
    print('%s: %d files, all read back with a good checksum, %.2f GB; with the OBB %.2f of 4.29 GB' % (out, good, size / 1e9, total / 1e9))


if __name__ == '__main__':
    main(*sys.argv[1:])
