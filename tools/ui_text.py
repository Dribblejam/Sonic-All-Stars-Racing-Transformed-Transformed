"""UI text (stz TEXT chunk) reading and adding strings.

TEXT chunk (cpu section, tools/ui_tiles.stz_sections()[3]): 16-byte chunk header {'TEXT', size, used, 0x44332211},
then the body: {0, 0, n, seeds_off, pairs_off}, n seeds (u32), n pairs {text hash, string offset}, then the strings
(NUL-terminated; offsets relative to the body). `used` = body length, `size` = header + used rounded up to 0x40.
Lookup is a perfect hash, read from the owner's files (`check` verifies every string of every _EN.stz obeys it):
pair index = (seeds[h % n] ^ h) % n. A single-entry bucket's seed is h ^ index; an empty bucket's seed is 0. n is the
string count or one more (the spare pair repeats an entry).

usage: python tools/ui_text.py check     -> rebuild every stz TEXT chunk (all languages) unchanged and verify all lookups"""
import os
import random
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import ui_tiles  # noqa: E402

MAGIC = 0x44332211


def _text_chunk(cpu):
    o = 0
    while o + 16 <= len(cpu):
        tag, size, used, magic = struct.unpack_from('<4s3I', cpu, o)
        if size == 0:
            break
        if tag == b'TEXT':
            return o, size, used
        o += size
    return None


def read_texts(stz):
    """{hash: bytes} of a stz's TEXT chunk (empty if it has none)."""
    cpu = bytes(ui_tiles.stz_sections(stz)[3])
    found = _text_chunk(cpu)
    if not found:
        return {}
    body = found[0] + 16
    _, _, n, seeds_off, pairs_off = struct.unpack_from('<5I', cpu, body)
    out = {}
    for k in range(n):
        h, off = struct.unpack_from('<2I', cpu, body + pairs_off + 8 * k)
        out[h] = cpu[body + off:cpu.index(b'\0', body + off)]
    return out


def lookup(cpu_body, h):
    _, _, n, seeds_off, pairs_off = struct.unpack_from('<5I', cpu_body, 0)
    seed = struct.unpack_from('<I', cpu_body, seeds_off + 4 * (h % n))[0]
    k = (seed ^ h) % n
    ph, off = struct.unpack_from('<2I', cpu_body, pairs_off + 8 * k)
    return cpu_body[off:cpu_body.index(b'\0', off)] if ph == h else None


def _place(hashes, n, tries):
    buckets = {}
    for h in hashes:
        buckets.setdefault(h % n, []).append(h)
    seeds, slot = [0] * n, [None] * n
    rng = random.Random(n)
    for b, hs in sorted(buckets.items(), key=lambda kv: -len(kv[1])):
        if len(hs) == 1:
            continue
        for _ in range(tries):
            seed = rng.getrandbits(32)
            ks = [(seed ^ h) % n for h in hs]
            if len(set(ks)) == len(ks) and all(slot[k] is None for k in ks):
                break
        else:
            return None
        seeds[b] = seed
        for h, k in zip(hs, ks):
            slot[k] = h
    free = [k for k in range(n) if slot[k] is None]
    for b, hs in buckets.items():
        if len(hs) == 1:
            k = free.pop()
            seeds[b], slot[k] = hs[0] ^ k, hs[0]
    for k in free:  # table larger than the string count: the spare slots repeat an entry (as the originals do)
        slot[k] = hashes[0]
    return seeds, slot


def build_body(texts):
    """TEXT body for {hash: bytes} (perfect hash rebuilt; strings in hash order). The table has one slot per string,
    or more when no seeds fit (some originals are one larger, the spare slot holding a duplicate entry)."""
    hashes = sorted(texts)
    for n in range(len(hashes), len(hashes) + 16):
        placed = _place(hashes, n, 1 << 16)
        if placed:
            break
    else:
        raise ValueError('no perfect hash for %d strings' % len(hashes))
    seeds, slot = placed
    seeds_off, pairs_off = 0x14, 0x14 + 4 * n
    strings, offs = b'', {}
    base = pairs_off + 8 * n
    for h in hashes:
        offs[h] = base + len(strings)
        strings += texts[h] + b'\0'
    body = struct.pack('<5I', 0, 0, n, seeds_off, pairs_off) + struct.pack('<%dI' % n, *seeds)
    body += b''.join(struct.pack('<2I', h, offs[h]) for h in slot) + strings
    for h in hashes:
        if lookup(body, h) != texts[h]:
            raise ValueError('rebuilt TEXT lookup failed for %08x' % h)
    return body


def relo_body(body):
    """The TEXT chunk's relocation list (section 4 RELO chunk body): the chunk tag, then {1, body offset} per pointer
    (seeds pointer, pairs pointer, each pair's string pointer), then {0, 0}. SiffTextManager::GetString 0x74e038
    follows these pointers once the loader has fixed them up, so moving entries without this list breaks lookups
    (every difficulty button read 'EASY', 2026-10-24)."""
    _, _, n, seeds_off, pairs_off = struct.unpack_from('<5I', body, 0)
    out = b'TEXT' + struct.pack('<4I', 1, 0xc, 1, 0x10)
    out += b''.join(struct.pack('<2I', 1, pairs_off + 8 * k + 4) for k in range(n))
    return out + struct.pack('<2I', 0, 0)


def _relo_chunk(relo, tag=b'TEXT'):
    o = 0
    while o + 16 <= len(relo):
        t, size, used, magic = struct.unpack_from('<4s3I', relo, o)
        if t != b'RELO' or size == 0:
            break
        if relo[o + 16:o + 20] == tag:
            return o, size, used
        o += size
    return None


def set_texts(stz, new):
    """stz with {hash: bytes} added to (or replacing in) its TEXT chunk, the last chunk of the cpu section."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu = bytes(s[3])
    o, size, used = _text_chunk(cpu)
    if o + size != len(cpu):
        raise ValueError('TEXT is not the last cpu chunk')
    texts = read_texts(stz)
    texts.update(new)
    body = build_body(texts)
    size = (16 + len(body) + 0x3f) & ~0x3f
    chunk = struct.pack('<4s3I', b'TEXT', size, len(body), MAGIC) + body
    s[3] = bytearray(cpu[:o] + chunk + bytes(size - len(chunk)))
    relo = bytes(s[4])
    ro, rsize, rused = _relo_chunk(relo)
    rb = relo_body(body)
    rs = (16 + len(rb) + 0x3f) & ~0x3f
    rchunk = struct.pack('<4s3I', b'RELO', rs, len(rb), MAGIC) + rb
    s[4] = bytearray(relo[:ro] + rchunk + bytes(rs - len(rchunk)) + relo[ro + rsize:])
    return ui_tiles.stz_pack(s)


def main(argv):
    if argv[1:] == ['check']:
        import layout_learn
        z = layout_learn.obb()
        files = strings = skipped = 0
        for name in z.namelist():
            if not name.endswith('.stz'):
                continue
            stz = z.read(name)
            try:
                texts = read_texts(stz)
            except Exception:  # not a readable stz (some Android_* files)
                skipped += 1
                continue
            if not texts:
                continue
            cpu = bytes(ui_tiles.stz_sections(stz)[3])
            body = cpu[_text_chunk(cpu)[0] + 16:]
            bad = [h for h, t in texts.items() if lookup(body, h) != t]  # the original obeys the lookup
            relo = bytes(ui_tiles.stz_sections(stz)[4])
            ro, rsize, rused = _relo_chunk(relo)
            if relo[ro + 16:ro + 16 + rused] != relo_body(body):  # and its relocation list is the one we generate
                print('FAIL relocations', name)
                return 1
            out = set_texts(stz, {})
            o2 = bytes(ui_tiles.stz_sections(out)[4])
            b2 = bytes(ui_tiles.stz_sections(out)[3])
            r2 = _relo_chunk(o2)
            if bad or read_texts(out) != texts or o2[r2[0] + 16:r2[0] + 16 + r2[2]] != relo_body(b2[_text_chunk(b2)[0] + 16:]):
                print('FAIL', name, len(bad))
                return 1
            files, strings = files + 1, strings + len(texts)
        print('PASS: %d stz files, %d strings: original lookups + relocation lists, rebuilt tables (%d unreadable stz skipped)' % (files, strings, skipped))
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
