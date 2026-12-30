"""The shader warm-up list shipped with the app (platform/ios/warm_seed.bin), merged from lists noted by races (saartplus_warm2_*.bin:
the Mac bench on every track, a phone's own). Program source hashes and draw states only: no game data. usage: warm_seed.py OUT LIST..."""
import struct, sys

HEAD = struct.Struct('<3I')
MAGIC = 0x314D5257


def read(path):
    d = open(path, 'rb').read()
    magic, size, n = HEAD.unpack_from(d)
    assert magic == MAGIC and len(d) == HEAD.size + n * size, path
    return size, [d[HEAD.size + i * size:HEAD.size + (i + 1) * size] for i in range(n)]


out, seen, size = sys.argv[1], {}, None
for p in sys.argv[2:]:
    s, keys = read(p)
    assert size in (None, s), p
    size = s
    new = 0
    for k in keys:
        k = k[:8] + b'\xff' * 4 + k[12:]  # (the framebuffer's name is of no use elsewhere: matched by its formats)
        new += k not in seen
        seen[k] = 1
    print('%-60s %5d, %d new' % (p[-60:], len(keys), new))
keys = sorted(seen, key=lambda k: (k[12:16], k[:8]))  # (one format together: each framebuffer switch is a render pass)
open(out, 'wb').write(HEAD.pack(MAGIC, size, len(keys)) + b''.join(keys))
print(len(keys), 'combinations,', len({k[:8] for k in keys}), 'programs ->', out)
