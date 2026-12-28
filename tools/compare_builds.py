"""Two add-on builds file by file (name, CRC, size), for checking that a build-tool change altered nothing.
usage: .venv/bin/python tools/compare_builds.py old.zip new.zip"""
import sys
import zipfile

a, b = ({i.filename: (i.CRC, i.file_size) for i in zipfile.ZipFile(p).infolist()} for p in sys.argv[1:3])
diff = sorted(n for n in a.keys() | b.keys() if a.get(n) != b.get(n))
print('%d files, %d identical, %d different' % (len(a.keys() | b.keys()), len(a.keys() | b.keys()) - len(diff), len(diff)))
for n in diff:
    print(' ', n, a.get(n, 'missing'), '->', b.get(n, 'missing'))
