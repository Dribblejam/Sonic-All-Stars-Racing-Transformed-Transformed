"""PC animations (SlAnimDataSumo, MINA blob) for the Android decoder.

The PC build stores rotations as format 3, "smallest three" in 6 bytes a key; the Android library's SumoAnimEvaluate (ELF
0x6a82d8) knows only format 4 (4 x F16) and 5 (4 x S16N, int16 / 16384), 8 bytes a key, with the key arrays addressed at a
fixed 8-byte stride (KeyFrameAccess / ReadKeys 0x6a751c: lsl #3). Found 2026-12-17 (Samba Studios' animated PC props and
characters: their PC rigs - pc_rig_swap - drew garbage, "dancing houses flipping out", characters missing).

Format 3 key, 48 bits big-endian: 1 unused bit, a, b, c (15 bits each, value / 32767 x sqrt(2) - 1 / sqrt(2)), then the index of
the dropped (largest) component in 2 bits; a, b, c are the other three in order, the dropped one is +sqrt(1 - a^2 - b^2 - c^2).
Fitted on Samba Studios' Vita / PC pairs of the same animations (tools: scratchpad rotfit*.py): every key with the Vita's F16.

MINA layout (SumoAnimEvaluate, KeyFrameAccess 0x6a7694): u16 counts at +0x1c..+0x22 (constant rotation / translation / scale /
float tracks) and +0x24..+0x2a (animated ones), the rotation format byte +0x2c, offsets relative to their own field at
+0x30..+0x3e (+0x30 the constant rotations, +0x3a the chunk table: 16-byte entries {first frame, frames, extent, offset}), chunks:
u16 first frame, frames, first-key arrays per type at +4 + 2 type, inner-key arrays at +0xc + 2 type, key masks +0x14, flags
+0x16..+0x1c, +0x1e (offsets in the chunk), +0x20 the chunk's length (a chunk's last keys are the next chunk's first).
Track descriptors from +0x40, 4 bytes each: the PC has one per rotation track too (0x30 = 48 bits), the Android none - dropped.
The PC's packed values and flags are written most significant bit first, the Android reads them low bit first: fix_bit_order
re-packs every field the game's decoder reads (traced in Unicorn - tools/anim_emu.py, the library from original/).
Verified 2026-12-17 against the Vita copies of the same animations (68 of 70 Samba pairs within 0.0004 in rotation, translation
and scale; the other two: a mis-paired wrestler and spawn's last two frames, 0.013, where the PC keeps other end keys).
"""
import math
import os
import struct

S2 = math.sqrt(2.0)
REL_FIELDS = (0x30, 0x32, 0x34, 0x36, 0x38, 0x3a, 0x3e)  # header offsets relative to their own field (SumoAnimEvaluate)
ALIGN = 16  # expansions padded so what follows keeps its alignment (chunks are 16-aligned)


def decode_key3(k6):
    n = int.from_bytes(k6, 'big')
    a, b, c, i = (n >> 32) & 0x7fff, (n >> 17) & 0x7fff, (n >> 2) & 0x7fff, n & 3
    v = [x / 32767.0 * S2 - 1.0 / S2 for x in (a, b, c)]
    d = math.sqrt(max(0.0, 1.0 - sum(x * x for x in v)))
    q = v[:i] + [d] + v[i:]
    return q  # x y z w


def encode_s16n(q):
    return struct.pack('<4h', *[max(-32768, min(32767, int(round(x * 16384.0)))) for x in q])


def _expand(blob, at, n):
    """n format-3 keys at blob[at:] -> bytes of n S16N keys."""
    return b''.join(encode_s16n(decode_key3(blob[at + 6 * k:at + 6 * k + 6])) for k in range(n))


def convert_mina(m):
    """A PC MINA blob (rotation format 3) -> the same animation with format 5 rotations, the Vita / Android header."""
    m = bytes(m)
    if m[:4] != b'MINA' or m[0x2c] != 3:
        return None
    h = lambda o: struct.unpack_from('<H', m, o)[0]
    # 1. the track descriptors (4 bytes each from +0x40, grouped: constant rotations, translations, scales, floats, then the animated
    # ones in the same order): the PC has one for every rotation track too (0x30 = 48 bits a key), the Android / Vita none (fixed 8-byte
    # keys) - both groups out; what follows up to the chunk table moves back, the table stays 16-aligned (verified on every Samba
    # Vita / PC pair: the rest of the region word for word, bar a few quantisation descriptors that differ with their own data)
    n_crot, n_rot = h(0x1c), h(0x24)
    d_crot = (0x40, 0x40 + 4 * n_crot)
    a0 = 0x40 + 4 * (h(0x1c) + h(0x1e) + h(0x20) + h(0x22))
    d_rot = (a0, a0 + 4 * n_rot)
    tab0 = 0x3a + h(0x3a)
    cut = 4 * (n_crot + n_rot)
    new_tab = (tab0 - cut + 15) & ~15
    m = m[:d_crot[0]] + m[d_crot[1]:d_rot[0]] + m[d_rot[1]:tab0] + bytes(new_tab - (tab0 - cut)) + m[tab0:]

    def mp0(p):  # a position in the PC header region -> after the cut
        if p >= tab0:
            return p - tab0 + new_tab
        return p - (4 * n_crot if p >= d_crot[1] else 0) - (4 * n_rot if p >= d_rot[1] else 0)
    out = bytearray(m)
    for f in (0x04, 0x08, 0x3c):  # (absolute positions)
        v = h(f)
        if v:
            struct.pack_into('<H', out, f, mp0(v))
    for f in REL_FIELDS:
        v = h(f)
        if v:
            struct.pack_into('<H', out, f, mp0(f + v) - f)
    ents0 = [list(struct.unpack_from('<4I', m, new_tab + 16 * k)) for k in range(h(0x1a))]
    for k, e in enumerate(ents0):
        struct.pack_into('<I', out, new_tab + 16 * k + 12, mp0(e[3]))
    m = bytes(out)
    h = lambda o: struct.unpack_from('<H', m, o)[0]
    n_crot, n_rot = h(0x1c), h(0x24)
    tab = 0x3a + h(0x3a)
    nch = h(0x1a)
    ents = [list(struct.unpack_from('<4I', m, tab + 16 * k)) for k in range(nch)]
    # segments of the blob (old start, old end, new bytes) in order; expansions padded to keep 8-byte alignment of what follows
    edits = []  # (old start, old length, new bytes)
    if n_crot and h(0x30):
        at = 0x30 + h(0x30)
        edits.append((at, 6 * n_crot, _expand(m, at, n_crot)))
    chunk_info = []
    for k, e in enumerate(ents):
        C = e[3]
        if n_rot:
            f0 = C + h(C + 4)
            edits.append((f0, 6 * n_rot, _expand(m, f0, n_rot)))
            i0, i1 = C + h(C + 0xc), C + h(C + 0xe)
            ni = (i1 - i0) // 6
            if ni:
                edits.append((i0, 6 * ni, _expand(m, i0, ni)))
        chunk_info.append(C)
    edits.sort()
    # old -> new position map: each edit grows its span by (len(new) - old len), padded up to a multiple of 8
    grow = []
    for at, ol, nb in edits:
        g = len(nb) - ol
        pad = (-g) % ALIGN
        grow.append((at + ol, g + pad, nb + bytes(pad)))

    def mp(p):  # an old position (start of something) -> new
        return p + sum(g for end, g, _ in grow if end <= p)
    out = bytearray()
    pos = 0
    for (at, ol, nb), (end, g, nbp) in zip(edits, grow):
        out += m[pos:at] + nbp
        pos = at + ol
    out += m[pos:]

    def put16(o, v):
        if not 0 <= v <= 0xffff:
            raise ValueError('MINA offset out of range')
        struct.pack_into('<H', out, o, v)
    # header offsets (relative to their own field) and the chunk table
    for f in REL_FIELDS:
        v = h(f)
        if v:
            put16(mp(f), mp(f + v) - mp(f))
    for f in (0x04, 0x08, 0x3c):  # (absolute positions: the constant data / first chunk)
        v = h(f)
        if v and v <= len(m):
            put16(f, mp(v))
    for k, e in enumerate(ents):
        o = mp(tab + 16 * k)
        C = e[3]
        struct.pack_into('<I', out, o + 12, mp(C))
        nC = mp(C)
        for f in list(range(4, 0x1e, 2)) + [0x1e]:
            v = h(C + f)
            put16(nC + f, mp(C + v) - nC)
        L = h(C + 0x20)
        put16(nC + 0x20, mp(C + L) - nC)
        # (entry +8: the chunk's length + the end of its trailing array at +0x1e - the extent read; same tail, new length / offset)
        e8 = e[2] - L - h(C + 0x1e)
        struct.pack_into('<I', out, o + 8, (mp(C + L) - nC) + struct.unpack_from('<H', out, nC + 0x1e)[0] + e8)
    out[0x2c] = 5
    return bytes(out)


# The Android decoder's bit-field reads (SumoAnimEvaluate's helpers), as (hook address, base register, bit position register, width):
# the packed translation / scale / float values (DecompressValueBitPacked 0x6a8b88: mantissa, exponent, sign from the low bit up; the
# width the sum of the descriptor's three fields), the 3-bit per-key flags of EvaluateFrames_PackedFloatx3 and the 1-bit ones of
# EvaluateFrames_PackedFloatx1 and of the rotations (ReadKeys 0x6a751c). All read least significant bit first (bit k = byte k >> 3,
# bit k & 7); the PC writes the same streams most significant bit first (bit k = byte k >> 3, bit 7 - (k & 7), each field's top bit
# first) - found 2026-12-17 on Samba's PC animations: the same descriptors, die.anim's translations 0.002 0.957 0.119 decoded each its
# own way. The key masks (+0x14, LoadWordUnalignedBE) are the same on both.
_BIT_READS = None


def _bit_reads():
    from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R6, UC_ARM_REG_R7,
                                   UC_ARM_REG_R8, UC_ARM_REG_IP, UC_ARM_REG_LR)
    R = lambda *r: r
    return [
        (0x6a8be4, UC_ARM_REG_R1, UC_ARM_REG_R8, R(UC_ARM_REG_R7, UC_ARM_REG_R4, UC_ARM_REG_R3)),  # values: sign + exponent + mantissa bits
        (0x6a7804, UC_ARM_REG_LR, UC_ARM_REG_R0, 3),  # Floatx3 flags (first key)
        (0x6a7858, UC_ARM_REG_R6, UC_ARM_REG_IP, 3),  # Floatx3 flags (inner keys)
        (0x6a7a40, UC_ARM_REG_R0, UC_ARM_REG_R1, 1),  # Floatx1 flags
        (0x6a7a94, UC_ARM_REG_IP, UC_ARM_REG_R1, 1),
        (0x6a75cc, UC_ARM_REG_IP, UC_ARM_REG_R3, 1),  # rotation flags (ReadKeys)
    ]


_EMU = None


def _emu():
    global _EMU
    if _EMU is None:
        import os
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from unicorn import UC_HOOK_CODE
        from anim_emu import Emu
        em = Emu()
        em.fields = set()
        for addr, rb, rp, w in _bit_reads():
            def hook(mu, a, size, ud, rb=rb, rp=rp, w=w):
                width = sum(mu.reg_read(x) for x in w) if isinstance(w, tuple) else w
                if width:
                    em.fields.add((mu.reg_read(rb) - em.mina_at, mu.reg_read(rp), width))
            em.mu.hook_add(UC_HOOK_CODE, hook, begin=addr, end=addr)
        em.mina_at = em.DATA + 0x1000
        _EMU = em
    return _EMU


def fields_read(m):
    """Every bit field (bit position in the blob, width) the Android decoder reads from MINA blob m (Android layout), at every frame
    of every chunk: each key is read as one end of some frame's bracket. Reads that run past the start of the next array are dropped:
    on a track's last key the decoder also reads the flags one key on (into the next array: crate_a_hit's translation flags into the
    scale flags) and does not use them."""
    em = _emu()
    em.fields = set()
    h = lambda o: struct.unpack_from('<H', m, o)[0]
    nb = max(h(0x16), 1)
    tab = 0x3a + h(0x3a)
    for k in range(h(0x1a)):
        first, frames = struct.unpack_from('<2I', m, tab + 16 * k)[:2]
        for f in range(first, first + frames + 1):
            em.evaluate(m, f, 0.0, nb, chunk=k)  # (SumoAnimEvaluate takes the animation's frame, not the chunk's)
    bases = sorted({b for b, _, _ in em.fields})
    nxt = {b: n for b, n in zip(bases, bases[1:])}
    return {(8 * b + p, w) for b, p, w in em.fields if b not in nxt or 8 * b + p + w <= 8 * nxt[b]}


def _get_msb(b, at, w):
    v = 0
    for k in range(at, at + w):
        v = (v << 1) | ((b[k >> 3] >> (7 - (k & 7))) & 1)
    return v


def _put_lsb(b, at, w, v):
    for k in range(at, at + w):
        bit = (v >> (k - at)) & 1
        b[k >> 3] = (b[k >> 3] & ~(1 << (k & 7))) | (bit << (k & 7))


def fix_bit_order(m):
    """A converted PC MINA blob (Android layout, PC bit streams) with every field the decoder reads re-packed low bit first."""
    out = bytearray(m)
    fields = sorted(fields_read(m))
    for (a, w), (b, _) in zip(fields, fields[1:]):
        if a + w > b:  # (two reads over the same bits: a layout misread - stop rather than scramble)
            raise ValueError('MINA bit fields overlap at bit %d' % b)
    for at, w in fields:
        if (at + w + 7) >> 3 > len(m) or at < 0:
            raise ValueError('MINA bit field outside the blob')
        _put_lsb(out, at, w, _get_msb(m, at, w))
    return bytes(out)


# fix_bit_order runs the game's decoder under Unicorn (~12 s an animation): its result cached on disk by the blob and this
# converter's code (owner, 2026-12-21: "builds are getting long" - profile: Skies of Arcadia's 98 PC animations, 1165 s of its 1188 s)
_ANIM_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'out', 'cache', 'pc_anim')
_ANIM_CODE = None


def _fix_bit_order_cached(blob):
    import hashlib
    global _ANIM_CODE
    if _ANIM_CODE is None:
        h = hashlib.sha1()
        for f in ('pc_anim.py', 'anim_emu.py'):
            fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), f)
            if os.path.exists(fp):
                h.update(open(fp, 'rb').read())
        _ANIM_CODE = h.hexdigest()[:12]
    key = hashlib.sha1(blob).hexdigest()[:24] + '_' + _ANIM_CODE
    path = os.path.join(_ANIM_CACHE, key + '.bin')
    if os.path.exists(path):
        return open(path, 'rb').read()
    out = fix_bit_order(blob)
    os.makedirs(_ANIM_CACHE, exist_ok=True)
    tmp = path + '.%d.tmp' % os.getpid()
    open(tmp, 'wb').write(out)
    os.replace(tmp, path)
    return out


def convert_anim(r):
    """An animation resource after vita_convert.header_swap ({hash, 1, ->name, ->MINA, skeleton ...}): its MINA blob converted when
    it holds PC format-3 rotations (the name, after the blob, moved and its pointer with it); else None."""
    p = bytes(r.payload)
    name_at, mina_at = struct.unpack_from('<2I', p, 8)
    if not (mina_at < name_at <= len(p)) or p[mina_at:mina_at + 4] != b'MINA' or p[mina_at + 0x2c] != 3:
        return None
    conv = convert_mina(p[mina_at:name_at])
    if conv is None:
        return None
    conv = _fix_bit_order_cached(conv)
    conv += bytes(-len(conv) % 16)
    q = bytearray(p[:mina_at] + conv + p[name_at:])
    struct.pack_into('<I', q, 8, mina_at + len(conv))
    return type(r)(r.type, r.version, r.header, bytes(q), list(r.fixups), r.gpu)
