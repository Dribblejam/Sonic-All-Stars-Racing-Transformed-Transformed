"""PC music (Wwise Vorbis WEM, bank version 72) -> standard Ogg Vorbis, no re-encoding: setup header rebuilt with the aoTuV 603 codebooks of
tools/ext/vgmstream, packets given back their type / window bits (the layout: vgmstream vorbis_custom_utils_wwise.c). to_ogg(wem) -> bytes."""
import os, re, struct
H = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ext', 'vgmstream', 'src', 'coding', 'libs', 'vorbis_codebooks_wwise.h')


def codebooks():
    s = open(H).read()
    arr = {n: bytes(int(x, 16) for x in re.findall(r'0x[0-9a-fA-F]{2}', b)) for n, b in re.findall(r'uint8_t (vcb_\w+)\[\] = \{(.*?)\};', s, re.S)}
    t = s[s.index('vcb_list_aotuv603[]'):]
    return {int(a, 16): arr[n] for a, _z, n in re.findall(r'\{(0x\w+),\s*(0x\w+),\s*(\w+)\}', t[:t.index('};')])}


class R:
    def __init__(s, b): s.v, s.p = int.from_bytes(b, 'little'), 0
    def __call__(s, n): x = (s.v >> s.p) & ((1 << n) - 1); s.p += n; return x


class W:
    def __init__(s): s.v, s.p = 0, 0
    def __call__(s, n, x): s.v |= x << s.p; s.p += n; return x
    def out(s): return s.v.to_bytes((s.p + 7) // 8, 'little')


def quantvals(e, d):
    v = 1
    while (v + 1) ** d <= e: v += 1
    return v


def book(o, b):
    i = R(b); o(24, 0x564342); d = o(16, i(4)); e = o(24, i(14))
    if o(1, i(1)):
        o(5, i(5)); c = 0
        while c < e: n = (e - c).bit_length(); c += o(n, i(n))
    else:
        l = i(3); sp = o(1, i(1))
        for _ in range(e):
            if not sp or o(1, i(1)): o(5, i(l))
    if o(4, i(1)):
        o(32, i(32)); o(32, i(32)); n = o(4, i(4)) + 1; o(1, i(1))
        for _ in range(quantvals(e, d)): o(n, i(n))
    assert i.p // 8 + 1 == len(b), 'codebook size'


def setup(b, ch, cbs):
    i, o = R(b), W(); c = lambda n: o(n, i(n))
    for x in b'\x05vorbis': o(8, x)
    for _ in range(c(8) + 1): book(o, cbs[i(10)])
    o(6, 0); o(16, 0)
    for _ in range(c(6) + 1):
        o(16, 1); part = [c(4) for _ in range(c(5))]; dim = []
        for _ in range(max(part) + 1):
            dim.append(c(3) + 1); s = c(2)
            if s: c(8)
            for _ in range(1 << s): c(8)
        c(2); r = c(4)
        for q in part:
            for _ in range(dim[q]): c(r)
    for _ in range(c(6) + 1):
        o(16, i(2)); c(24); c(24); c(24); n = c(6) + 1; c(8); cas = []
        for _ in range(n): lo = c(3); cas.append(lo + 8 * (c(5) if c(1) else 0))
        for x in cas:
            for k in range(8):
                if x >> k & 1: c(8)
    for _ in range(c(6) + 1):
        o(16, 0); sub = c(4) + 1 if c(1) else 1
        if c(1):
            for _ in range(c(8) + 1): n = (ch - 1).bit_length(); c(n); c(n)
        assert c(2) == 0
        if sub > 1:
            for _ in range(ch): c(4)
        for _ in range(sub): c(8); c(8); c(8)
    n = c(6) + 1; flags = []
    for _ in range(n): flags.append(c(1)); o(32, 0); c(8)
    o(1, 1); return o.out(), flags, (n - 1).bit_length()


def _crc_table():
    t = []
    for i in range(256):
        r = i << 24
        for _ in range(8): r = ((r << 1) ^ 0x04c11db7 if r & 0x80000000 else r << 1) & 0xffffffff
        t.append(r)
    return t


T = _crc_table()


def page(pk, gran, seq, flag):
    seg = bytes([255] * (len(pk) // 255) + [len(pk) % 255]); assert len(seg) < 256
    h = bytearray(b'OggS\0' + bytes([flag]) + struct.pack('<qIIIB', gran, 1, seq, 0, len(seg)) + seg + pk); r = 0
    for x in h: r = ((r << 8) & 0xffffffff) ^ T[(r >> 24) ^ x]
    h[22:26] = struct.pack('<I', r); return bytes(h)


def to_ogg(w, cbs=None):
    cbs = cbs or codebooks(); p = 12; c = {}
    while p + 8 <= len(w): z = struct.unpack_from('<I', w, p + 4)[0]; c[w[p:p + 4]] = p + 8, z; p += 8 + z + (z & 1)
    f = c[b'fmt '][0]; ch, rate = struct.unpack_from('<HI', w, f + 2); x = f + 0x18; total = struct.unpack_from('<I', w, x)[0]
    seek, audio = struct.unpack_from('<II', w, x + 0x10); b1, b0 = w[x + 0x28], w[x + 0x29]; d, n = c[b'data']
    z = struct.unpack_from('<H', w, d + seek)[0]; st, flags, mb = setup(w[d + seek + 2:d + seek + 2 + z], ch, cbs)
    small, big = sorted((b1, b0)); assert small != big, 'standard packets'
    out = [page(b'\x01vorbis' + struct.pack('<IBIiiiBB', 0, ch, rate, 0, 0, 0, small | big << 4, 1), 0, 0, 2),
           page(b'\x03vorbis' + struct.pack('<II', 0, 0) + b'\x01', 0, 1, 0), None]
    q = d + audio; pk = []
    while q + 2 <= d + n:
        z = struct.unpack_from('<H', w, q)[0]
        if z: pk.append(w[q + 2:q + 2 + z])
        q += 2 + z
    prev = gran = last = 0; seq = 2; out.pop()
    # (the setup packet is longer than one page: 255 segments at most each)
    seg = [255] * (len(st) // 255) + [len(st) % 255]; at = 0
    while seg:
        s, seg = seg[:255], seg[255:]; body = st[at:at + sum(s)]; at += sum(s)
        h = bytearray(b'OggS\0' + bytes([0 if at == sum(s) else 1]) + struct.pack('<qIIIB', 0 if not seg else -1, 1, seq, 0, len(s)) + bytes(s) + body); r = 0
        for v in h: r = ((r << 8) & 0xffffffff) ^ T[(r >> 24) ^ v]
        h[22:26] = struct.pack('<I', r); out.append(bytes(h)); seq += 1
    for k, a in enumerate(pk):
        m = a[0] & ((1 << mb) - 1); o = W(); o(1, 0); o(mb, m)
        if flags[m]: o(1, prev); o(1, flags[pk[k + 1][0] & ((1 << mb) - 1)] if k + 1 < len(pk) else 0)
        o(8 - mb, a[0] >> mb); o(8 * len(a) - 8, int.from_bytes(a[1:], 'little')); prev = flags[m]
        size = 1 << (big if flags[m] else small); gran += (last + size) // 4 if last else 0; last = size
        end = k + 1 == len(pk); out.append(page(o.out(), min(gran, total), seq, 4 if end else 0)); seq += 1
    return b''.join(out), total, rate
