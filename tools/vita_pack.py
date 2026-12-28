"""Read the Vita build's pack archives (data/<Name>.toc + <Name>.M00...), the engine's SlFileSystemPackFile format.

The .toc is "munged" unless it starts with the plain magic: byte i ^= nibble-swap(key[i & 1023]), the 1024-byte key
being SlPackFileUnmunge's table in the Android library (read from original/ at run time; nothing is copied into the
repo). Layout (from SlFileSystemPackFile in the Android library, ELF addresses):
  GetNumPackFilesFromTOC (0x6b85bc): header >= 0x1c bytes, +0x10 = number of pack parts (.M00, .M01, ...)
  GetTOCEntryByIndex (0x6b84f8):     entries of 0x18 bytes at header + [+0x14]
  Entry (inferred from the data, consistent across all three TOCs):
    u32 name hash, u32 is_dir, u32 parent index for dirs (root: -1; 0 in file entries, so paths are built
    top-down from the dirs' child ranges),
    dir: u32 first child index, u32 child count  /  file: u32 offset in the pack, u32 size,
    u32 name offset into the string table at header + [+0x18]

Also: read_file() (a file from the packs), mux_streams() (MuxFDMR v1 container), scene_chunks() (scene resources).

usage: python tools/vita_pack.py dump <dir with .toc files> [name]   (hex of the unmunged header and first entries)
       python tools/vita_pack.py list <dir with .toc files> <out dir>   (one <Name>.txt per TOC: offset size path)
"""
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(__file__))
from elfmap import ElfMap  # noqa: E402

KEY_ELF = 0x861530        # SlPackFileUnmunge's table (adr pc-relative in 0x6b91b8)
MAGIC_GOT_SLOT = 0x432c   # MaybeUnmungeTOCData: memcmp(toc, *GOT[slot], 16)
GOT = 0x932ee8


_KEY_MAGIC = None


def key_and_magic():
    """(cached: parsing the ELF took ~2.6 s, and it ran on every read_file - 2026-10-31, builds too long)"""
    global _KEY_MAGIC
    if _KEY_MAGIC is None:
        _KEY_MAGIC = _key_and_magic()
    return _KEY_MAGIC


def _key_and_magic():
    m = ElfMap()
    key = m.read(KEY_ELF, 1024)
    magic = m.read(m.u32(GOT + MAGIC_GOT_SLOT), 16)
    return key, magic


def unmunge(data, key):
    out = bytearray(data)
    for i in range(len(out)):
        k = key[i & 1023]
        out[i] ^= ((k << 4) | (k >> 4)) & 0xff
    return bytes(out)


def load_toc(path, key, magic):
    raw = open(path, 'rb').read()
    return unmunge(raw, key) if raw[:16] == magic else raw  # the 16 bytes mark a munged TOC (MaybeUnmungeTOCData)


def entries(toc, parts=False):
    """[(path, is_dir, offset, size)] for every entry, paths joined from the parent chain; parts: + the pack part the file
    is in (entry word 2: 0 = .M00, 1 = .M01; the PC's GameAssets has two, 2026-11-03)."""
    hdr = struct.unpack_from('<8I', toc, 0)
    eoff, soff = hdr[5], hdr[6]
    n = (soff - eoff) // 0x18
    raw = [struct.unpack_from('<6I', toc, eoff + 0x18 * i) for i in range(n)]

    def name(i):
        o = soff + raw[i][5]
        return toc[o:toc.index(b'\0', o)].decode('latin-1')
    paths = {0: ''}
    for i in range(n):   # parents precede their children
        if raw[i][1] == 1 and i in paths:
            for c in range(raw[i][3], raw[i][3] + raw[i][4]):
                paths[c] = (paths[i] + '/' + name(c)).lstrip('/')

    def path(i):
        return paths.get(i, '?/' + name(i))
    if parts:
        return [(path(i), raw[i][1] == 1, raw[i][3], raw[i][4], raw[i][2]) for i in range(n)]
    return [(path(i), raw[i][1] == 1, raw[i][3], raw[i][4]) for i in range(n)]


_INDEX = {}  # data dir -> (the .toc files' (name, size, mtime), {path: (pack, offset, size)})


def find(data_dir, path):
    """(pack file name, offset, size) of a file in the data dir's packs, or None. Every TOC is read and unmunged once per
    data dir (it was on every call), again only when a .toc file changes; the first pack (sorted) holding a path wins,
    as before."""
    tocs = tuple((f, os.path.getsize(os.path.join(data_dir, f)), int(os.path.getmtime(os.path.join(data_dir, f))))
                 for f in sorted(os.listdir(data_dir)) if f.endswith('.toc'))
    hit = _INDEX.get(data_dir)
    if hit is None or hit[0] != tocs:
        key, magic = key_and_magic()
        idx = {}
        for f, _, _ in tocs:
            for p, is_dir, off, size, part in entries(load_toc(os.path.join(data_dir, f), key, magic), parts=True):
                if not is_dir and p not in idx:
                    idx[p] = ('%s.M%02d' % (f[:-4], part), off, size)
        hit = _INDEX[data_dir] = (tocs, idx)
    return hit[1].get(path)


def read_file(data_dir, path):
    """A file's bytes from the packs."""
    hit = find(data_dir, path)
    if not hit:
        raise FileNotFoundError(path)
    pack, off, size = hit
    with open(os.path.join(data_dir, pack), 'rb') as f:
        f.seek(off)
        return f.read(size)


def mux_streams(d):
    """Demultiplex and inflate a MuxFDMR version 1 file (Vita) into its streams [cpu, gpu, ...].

    SlDemux::ProcessHeader (0x6ac238) / ProcessBuffer (0x6ac70c), the version 2 reader; version 1 is the same minus the
    per-chunk group bytes (header 0x14 + streams + chunk sizes). The payload is cut into blocks of <+0xc>*1 KB, dealt
    round robin to <+0x10> lanes; each lane carries one chunk at a time and takes the next chunk (in order) when its
    own ends. In version 1 all chunks are released at once. Chunk = an independent zlib stream holding one slice of its
    stream: a stream of n chunks is cut into n slices of ceil(size / n) rounded up to 1 << shift.
    """
    # version 2 (the iOS packs, owner's v1.7 .ipa): 4 more header bytes before the streams and one group byte per
    # chunk after the chunk sizes (padded to 4); with every group 0 all chunks are released at once, as in version 1
    if d[:8] not in (b'MuxFDMR\x01', b'MuxFDMR\x02'):
        raise ValueError('not a MuxFDMR version 1/2 file: %r' % d[:8])
    v2 = d[7] == 2
    hs = struct.unpack_from('<I', d, 8)[0]
    block = struct.unpack_from('<H', d, 0xc)[0] << 10
    lanes, nstreams, nchunks = d[0x10], d[0x11], d[0x12]
    p, streams = 0x18 if v2 else 0x14, []
    for _ in range(nstreams):
        size, n, typ, _pad, shift = struct.unpack_from('<IBBBB', d, p)
        streams.append((size, n))
        p += 8
    csz = struct.unpack_from('<%dI' % nchunks, d, p)
    end = p + 4 * nchunks + ((nchunks + 3) & ~3 if v2 else 0)
    if end != hs or sum(csz) != len(d) - hs:
        raise ValueError('unexpected MuxFDMR header')
    if v2 and any(d[p + 4 * nchunks:hs]):
        raise ValueError('MuxFDMR v2 with chunk groups: not handled')
    chunks = [bytearray() for _ in range(nchunks)]
    lane, used, nxt, pos, cur = [None] * lanes, [0] * lanes, 0, hs, 0
    while pos < len(d):
        if lane[cur] is None:
            if nxt >= nchunks:
                cur = (cur + 1) % lanes
                continue
            lane[cur], used[cur], nxt = nxt, 0, nxt + 1
        c = lane[cur]
        n = min(block, csz[c] - used[cur], len(d) - pos)
        chunks[c] += d[pos:pos + n]
        pos += n
        used[cur] += n
        if used[cur] >= csz[c]:
            lane[cur] = None
        cur = (cur + 1) % lanes
    out, k = [], 0
    for size, n in streams:
        buf = b''.join(zlib.decompress(bytes(chunks[k + i])) for i in range(n))
        if len(buf) != size:
            raise ValueError('stream inflated to %d bytes, header says %d' % (len(buf), size))
        out.append(buf)
        k += n
    return out


def scene_chunks(cpu):
    """Resource chunks of a scene's CPU stream (Vita .mux.svt stream 0, Android .cpu.sao): a chain of
    {u32 type hash, u32 version, u32 size (with this header), u32 used, u32 gpu size, ...}; each chunk's GPU data follows
    the previous one's in the GPU stream. Yields (offset, type, version, size, gpu offset, gpu size)."""
    o = gp = 0
    while o + 32 <= len(cpu):
        t, v, size, _used, gsize = struct.unpack_from('<5I', cpu, o)
        if size == 0 or size % 4:
            raise ValueError('bad chunk at 0x%x' % o)
        yield o, t, v, size, gp, gsize
        gp += gsize
        o += size


def main(argv):
    if len(argv) >= 4 and argv[1] == 'list':
        key, magic = key_and_magic()
        d, out = argv[2], argv[3]
        os.makedirs(out, exist_ok=True)
        for f in sorted(os.listdir(d)):
            if not f.endswith('.toc'):
                continue
            ents = [e for e in entries(load_toc(os.path.join(d, f), key, magic)) if not e[1]]
            with open(os.path.join(out, f[:-4] + '.txt'), 'w') as fo:
                for p, _, off, size in sorted(ents, key=lambda e: e[0]):
                    fo.write(f'{off:010x} {size:9d} {p}\n')
            print(f'{f}: {len(ents)} files, {sum(e[3] for e in ents) / 1e6:.1f} MB')
        return 0
    if len(argv) < 3 or argv[1] != 'dump':
        print(__doc__)
        return 1
    key, magic = key_and_magic()
    print('plain magic:', magic.hex(), repr(magic))
    d = argv[2]
    names = [argv[3]] if len(argv) > 3 else sorted(f[:-4] for f in os.listdir(d) if f.endswith('.toc'))
    for n in names:
        toc = load_toc(os.path.join(d, n + '.toc'), key, magic)
        hdr = struct.unpack_from('<8I', toc, 0)
        print(f'== {n}.toc ({len(toc)} bytes) header words:', ' '.join(f'{x:08x}' for x in hdr))
        print('   first 128 bytes:', toc[:128].hex())
        eoff = hdr[5]
        for i in range(4):
            e = toc[eoff + 0x18 * i: eoff + 0x18 * (i + 1)]
            print(f'   entry {i}:', ' '.join(f'{x:08x}' for x in struct.unpack('<6I', e)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
