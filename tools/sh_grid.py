"""Racer / prop lighting grid (SlShData, lighting.dat): read, look up, requantize.

Engine reading (SlRuntimeShData::SetData 0x6c5434, GetSampleIndex 0x6c5604, BuildShSample 0x6c5dbc,
GetUnQuantizedSample 0x6c55a4): data block {version 1, n, positive scale, negative scale, clamp, cell size, 1,
groups 3, 0, 0, 0, 1.0, A[n] displacements, B[n] keys, C[n + 1] samples of 12 signed bytes}. A position's cell is
floor(position / cell size) per axis; key = (x + 0x400) | (y + 0x200) << 11 | (z + 0x400) << 21; it is found at
h = (key ^ A[key % n]) % n when B[h] == key, else the default sample C[n] is used. BuildShSample blends the 8 cells
around a model's position. A sample is 3 x 4 bytes, one group per colour channel (x, y, z, constant), dequantized by
the positive or negative scale; the shaders light with dot((world normal, 1), group), at least 0.1.
"""
import math
import struct

HEAD = 0x30


def key(c):
    return ((c[0] + 0x400) & 0x7ff) | (((c[1] + 0x200) & 0x3ff) << 11) | (((c[2] + 0x400) & 0x7ff) << 21)


def cell_of(k):
    return (k & 0x7ff) - 0x400, ((k >> 11) & 0x3ff) - 0x200, (k >> 21) - 0x400


class Grid:
    def __init__(self, data):
        ver, n = struct.unpack_from('<2I', data, 0)
        if ver != 1 or len(data) != HEAD + 8 * n + 12 * (n + 1):
            raise ValueError('lighting.dat: version %d, n %d, %d bytes' % (ver, n, len(data)))
        self.head = bytearray(data[:HEAD])
        self.sp, self.sn, self.clamp, self.cell = struct.unpack_from('<4f', data, 8)
        A, B, C = HEAD, HEAD + 4 * n, HEAD + 8 * n
        self.cells = {}  # key -> 12 quantized bytes; a key stored twice keeps its first sample
        for i in range(n):
            k = struct.unpack_from('<I', data, B + 4 * i)[0]
            self.cells.setdefault(k, bytes(data[C + 12 * i:C + 12 * i + 12]))
        self.default = bytes(data[C + 12 * n:C + 12 * n + 12])

    def value(self, q):
        return [b * (self.sp if b >= 0 else self.sn) for b in struct.unpack('<12b', q)]

    def quantize(self, v):
        return struct.pack('<12b', *[max(-127, min(127, round(x / self.sp if x >= 0 else x / self.sn))) for x in v])

    def cell_at(self, pos):
        return tuple(math.floor(x / self.cell) for x in pos)

    def pack(self):
        """pack_table, retried with spare slots when a bucket finds no displacement (keys bunch into buckets of up to
        10; Seaside Hill's grid with ~5800 added cells, 2026-10-28): filler cells at the top of the key space (cell y
        511, ~2000 units up at cell 4, never sampled) holding the default sample."""
        for slack in (0.0, 0.01, 0.02, 0.04, 0.08):
            fill, extra = [], int(len(self.cells) * slack)
            x = 0
            while len(fill) < extra:
                k = key((x % 2047 - 1023, 511, x // 2047 - 1023))
                if k not in self.cells:
                    fill.append(k)
                x += 1
            for k in fill:
                self.cells[k] = self.default
            try:
                return self.pack_table()
            except RuntimeError:
                for k in fill:
                    del self.cells[k]
        raise RuntimeError('lighting grid: no displacement table even with 8% spare slots')

    def pack_table(self):
        """-> data block with a new displacement table for the current cells (hash and displace: buckets by key % n,
        largest first, each given the smallest displacement d that sends all its keys, (key ^ d) % n, to free
        slots). (Restored from 08d3b59 for added cells: saartplus_build.py SH_CALM_FILL.)"""
        keys = sorted(self.cells)
        n = len(keys)
        buckets = {}
        for k in keys:
            buckets.setdefault(k % n, []).append(k)
        order = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        import native  # (the same table from C, tools/native.py; None = displace_py)
        A, slot = native.displace(order, n) or self.displace_py(order, n)
        head = bytearray(self.head)
        struct.pack_into('<I', head, 4, n)
        return (bytes(head) + struct.pack('<%dI' % n, *A) + struct.pack('<%dI' % n, *slot) +
                b''.join(self.cells[k] for k in slot) + self.default)

    @staticmethod
    def displace_py(order, n):
        A, slot = [0] * n, [None] * n
        for b, ks in order:
            d = 0
            while True:
                hs = [(k ^ d) % n for k in ks]
                if len(set(hs)) == len(hs) and all(slot[h] is None for h in hs):
                    break
                d += 1
                if d > 1 << 20:
                    raise RuntimeError('no displacement for bucket %d' % b)
            A[b] = d
            for k, h in zip(ks, hs):
                slot[h] = k
        return A, slot


def lookup(data, pos):
    """The sample bytes the engine finds for a world position (one cell, no blending)."""
    n = struct.unpack_from('<I', data, 4)[0]
    cell = struct.unpack_from('<f', data, 20)[0]
    k = key([math.floor(x / cell) for x in pos])
    A, B, C = HEAD, HEAD + 4 * n, HEAD + 8 * n
    h = (k ^ struct.unpack_from('<I', data, A + 4 * (k % n))[0]) % n
    i = h if struct.unpack_from('<I', data, B + 4 * h)[0] == k else n
    return data[C + 12 * i:C + 12 * i + 12]


def balanced(v):
    """A sample without its horizontal terms (x, z of each channel): the same light on every side."""
    v = list(v)
    for c in range(3):
        v[4 * c] = v[4 * c + 2] = 0.0
    return v


class GiVolume:
    """A Vita SeGiInstanceVolume (resource 08178833): samples of 3 float4 (same basis as a lighting.dat sample) on a
    grid of `cell` spacing. SeGiInstanceVolume::OnCreatedObjectFromFile 0x3dd4e8: centre = floor(translation / cell)
    * cell (translation +0x130), sizes (+0x190) floored to whole cells, box = centre -+ size / 2;
    WorldPositionToGridIndex 0x3db498: i = floor((p - box min) / cell), nx = sx / cell + 1, nz = sz / cell + 1,
    iy < sy / cell, index = (iy * nz + iz) * nx + ix; samples: count +0x1b0, data at payload offset [+0x1c0]."""

    def __init__(self, payload):
        p = payload
        t = struct.unpack_from('<3f', p, 0x130)
        size = struct.unpack_from('<3f', p, 0x190)
        self.cell = cell = math.floor(struct.unpack_from('<f', p, 0x19c)[0])
        centre = [math.floor(x / cell) * cell for x in t]
        size = [math.floor(max(s, cell) / cell) * cell for s in size]
        self.min = [c - s / 2 for c, s in zip(centre, size)]
        self.nx, self.ny, self.nz = int(size[0] / cell) + 1, int(size[1] / cell), int(size[2] / cell) + 1
        count, off = struct.unpack_from('<I', p, 0x1b0)[0], struct.unpack_from('<I', p, 0x1c0)[0]
        if count != self.nx * self.ny * self.nz:
            raise ValueError('GI volume: %d samples for a %d x %d x %d grid' % (count, self.nx, self.ny, self.nz))
        self.samples = [struct.unpack_from('<12f', p, off + 48 * i) for i in range(count)]

    def index(self, i):
        ix, iy, iz = i
        if 0 <= ix < self.nx and 0 <= iy < self.ny and 0 <= iz < self.nz:
            return (iy * self.nz + iz) * self.nx + ix
        return None

    def sample(self, pos):
        """Trilinear over the 8 surrounding grid points (points outside the grid count as zero), or None outside."""
        f = [(p - m) / self.cell for p, m in zip(pos, self.min)]
        i0 = [math.floor(x) for x in f]
        if self.index(i0) is None:
            return None
        out = [0.0] * 12
        for dx in (0, 1):
            for dy in (0, 1):
                for dz in (0, 1):
                    w = 1.0
                    for a, d in zip(range(3), (dx, dy, dz)):
                        fr = f[a] - i0[a]
                        w *= fr if d else 1 - fr
                    j = self.index((i0[0] + dx, i0[1] + dy, i0[2] + dz))
                    if j is not None and w:
                        out = [o + w * s for o, s in zip(out, self.samples[j])]
        return out
