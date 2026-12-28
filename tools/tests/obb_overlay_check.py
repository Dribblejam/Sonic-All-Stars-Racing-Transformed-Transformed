"""Check runtime/obb_overlay.cpp: build a fake OBB and add-on zip, merge them with the C++ view, verify the result.
usage: python tools/tests/obb_overlay_check.py   (compiles runtime/tests/obb_overlay_test.cpp with clang++)"""
import os, subprocess, sys, tempfile, zipfile, random

root = os.path.join(os.path.dirname(__file__), '..', '..')
tmp = tempfile.mkdtemp()
exe = os.path.join(tmp, 'obb_overlay_test')
subprocess.check_call(['clang++', '-std=c++17', '-O1', '-o', exe, os.path.join(root, 'runtime/tests/obb_overlay_test.cpp'),
                       os.path.join(root, 'runtime/obb_overlay.cpp')])
rnd = random.Random(1)
obb_files = {'data/a.bin': rnd.randbytes(100000), 'data/b.txt': b'original b\n' * 50, 'data/c/d.sao': rnd.randbytes(5000),
             'data/stored.pck': rnd.randbytes(3000)}
add_files = {'data/b.txt': b'replaced b\n' * 70, 'data/new/aiai.etc.cpu.sao': rnd.randbytes(77777), 'data/new.dat': b'x'}
obb, add, out = (os.path.join(tmp, n) for n in ('main.obb', 'addon.zip', 'merged.obb'))
with zipfile.ZipFile(obb, 'w') as z:
    for n, d in obb_files.items():
        z.writestr(n, d, compress_type=zipfile.ZIP_STORED if n.endswith('.pck') else zipfile.ZIP_DEFLATED)
with zipfile.ZipFile(add, 'w', zipfile.ZIP_DEFLATED) as z:
    for n, d in add_files.items():
        z.writestr(n, d)
print(subprocess.check_output([exe, obb, add, out]).decode().strip())
expect = dict(obb_files)
expect.update(add_files)
with zipfile.ZipFile(out) as z:
    assert z.testzip() is None, 'CRC error'
    names = z.namelist()
    assert sorted(names) == sorted(expect), names
    assert len(names) == len(set(names)), 'duplicate names'
    for n, d in expect.items():
        assert z.read(n) == d, n
assert open(out, 'rb').read(os.path.getsize(obb) - 1000) == open(obb, 'rb').read(os.path.getsize(obb) - 1000)
print('OK: %d entries, add-on replaced data/b.txt and added 2 files; zipfile reads every entry with correct CRCs'
      % len(expect))
