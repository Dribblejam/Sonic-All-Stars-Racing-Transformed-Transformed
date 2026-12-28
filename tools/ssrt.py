"""The game's SSRT data tables (GameData\\*.dat: racers, economy, product, GP_n, WorldTour ...).

Layout (from the files; checked by an exact round trip in __main__):
  {'SSRT', u32 version, u32 header size, header words} + table {u32 name hash, char name[64], u32 nrows,
  nrows x u32 absolute row offset, gap bytes} + rows + string pool (string values are offsets into it);
  row = {u32 nfields, u32 row hash, char name[64], nfields x {u32 column hash, u32 type hash, u32 value}}.
Column and row hashes are the engine's lookup2 name hash (tools/sumo_hash.py).

usage: python tools/ssrt.py <OBB path of a .dat>     (round-trip check + row summary)
"""
import struct
import sys

STRING_TYPES = (0x259845b7, 0xb7459825)  # string fields (value = absolute file offset into the string pool)


class Row:
    def __init__(self, rhash, name, fields):
        self.hash, self.name, self.fields = rhash, name, fields  # fields: [[col, type, value], ...]

    def get(self, col):
        return next((f[2] for f in self.fields if f[0] == col), None)

    def set(self, col, value):
        for f in self.fields:
            if f[0] == col:
                f[2] = value if isinstance(value, tuple) else value & 0xffffffff  # ('pool', offset): a string
                return True
        return False

    def pack(self):
        nm = self.name[:63].ljust(64, b'\0')
        return struct.pack('<2I', len(self.fields), self.hash) + nm + b''.join(
            struct.pack('<3I', f[0], f[1], 0 if isinstance(f[2], tuple) else f[2]) for f in self.fields)


class Table:
    def __init__(self, thash, name, extra, rows):
        self.hash, self.name, self.extra, self.rows = thash, name, extra, rows



def parse(d):
    """(head, tables, pool): head = (version, header size, header words), pool = bytes after the last row."""
    magic, ver, hs = struct.unpack_from('<4sII', d, 0)
    assert magic == b'SSRT', magic
    hwords = struct.unpack_from('<%dI' % ((hs - 12) // 4), d, 12)
    o = hs
    th = struct.unpack_from('<I', d, o)[0]
    name = d[o + 4:o + 68].split(b'\0')[0]
    nrows = struct.unpack_from('<I', d, o + 68)[0]
    offs = struct.unpack_from('<%dI' % nrows, d, o + 72)
    rows, end = [], 0
    for ro in offs:
        n, rh = struct.unpack_from('<2I', d, ro)
        nm = d[ro + 8:ro + 72].split(b'\0')[0]
        rows.append(Row(rh, nm, [list(struct.unpack_from('<3I', d, ro + 72 + 12 * k)) for k in range(n)]))
        end = max(end, ro + 72 + 12 * n)
    gap = d[o + 72 + 4 * nrows:offs[0]] if offs else b''
    for r in rows:  # string fields -> pool-relative (re-based by pack)
        for f in r.fields:
            if f[1] in STRING_TYPES and f[2] >= end:
                f[2] = ('pool', f[2] - end)
    return (ver, hs, hwords), [Table(th, name, gap, rows)], d[end:]


def pack(head, tables, pool):
    """Inverse of parse (one table; rows laid out back to back after the index and the gap bytes)."""
    ver, hs, hwords = head
    t = tables[0]
    out = bytearray(struct.pack('<4sII', b'SSRT', ver, hs) + struct.pack('<%dI' % len(hwords), *hwords))
    out += struct.pack('<I', t.hash) + t.name.ljust(64, b'\0') + struct.pack('<I', len(t.rows))
    index_at = len(out)
    out += bytes(4 * len(t.rows)) + t.extra
    starts = []
    for k, r in enumerate(t.rows):
        struct.pack_into('<I', out, index_at + 4 * k, len(out))
        starts.append(len(out))
        out += r.pack()
    pool_at = len(out)
    for st, r in zip(starts, t.rows):
        for j, f in enumerate(r.fields):
            if isinstance(f[2], tuple):
                struct.pack_into('<I', out, st + 72 + 12 * j + 8, pool_at + f[2][1])
    return bytes(out + pool)


def parse_all(d):
    """Every table of a multi-table file (header words = offsets of tables 2..n, 0 = none).
    -> (head, [(Table, pool)]): each table's pool is the bytes after its rows up to the next table (its strings);
    string fields are ('pool', offset in that table's pool)."""
    magic, ver, hs = struct.unpack_from('<4sII', d, 0)
    assert magic == b'SSRT', magic
    hwords = struct.unpack_from('<%dI' % ((hs - 12) // 4), d, 12)
    starts = [hs] + [w for w in hwords if w]
    out = []
    for k, o in enumerate(starts):
        nxt = starts[k + 1] if k + 1 < len(starts) else len(d)
        th = struct.unpack_from('<I', d, o)[0]
        name = d[o + 4:o + 68].split(b'\0')[0]
        nrows = struct.unpack_from('<I', d, o + 68)[0]
        offs = struct.unpack_from('<%dI' % nrows, d, o + 72)
        rows, end = [], o + 72 + 4 * nrows
        for ro in offs:
            n, rh = struct.unpack_from('<2I', d, ro)
            nm = d[ro + 8:ro + 72].split(b'\0')[0]
            rows.append(Row(rh, nm, [list(struct.unpack_from('<3I', d, ro + 72 + 12 * j)) for j in range(n)]))
            end = max(end, ro + 72 + 12 * n)
        if list(offs) != sorted(offs) or (offs and any(offs[j + 1] != offs[j] + 72 + 12 * len(rows[j].fields)
                                                      for j in range(len(offs) - 1))):
            raise ValueError('table %s: rows not back to back' % name)
        gap = d[o + 72 + 4 * nrows:offs[0]] if offs else b''
        for r in rows:
            for f in r.fields:
                if f[1] in STRING_TYPES:
                    if not end <= f[2] < nxt:
                        raise ValueError('table %s: string outside its pool' % name)
                    f[2] = ('pool', f[2] - end)
        out.append((Table(th, name, gap, rows), d[end:nxt]))
    return (ver, hs, hwords), out


def pack_all(head, tables):
    """Inverse of parse_all: tables back to back, header words = new table offsets, strings re-based."""
    ver, hs, hwords = head
    out = bytearray(struct.pack('<4sII', b'SSRT', ver, hs) + bytes(hs - 12))
    offsets = []
    for t, pool in tables:
        o = len(out)
        offsets.append(o)
        out += struct.pack('<I', t.hash) + t.name.ljust(64, b'\0') + struct.pack('<I', len(t.rows))
        index_at = len(out)
        out += bytes(4 * len(t.rows)) + t.extra
        starts = []
        for k, r in enumerate(t.rows):
            struct.pack_into('<I', out, index_at + 4 * k, len(out))
            starts.append(len(out))
            out += r.pack()
        pool_at = len(out)
        for st, r in zip(starts, t.rows):
            for j, f in enumerate(r.fields):
                if isinstance(f[2], tuple):
                    struct.pack_into('<I', out, st + 72 + 12 * j + 8, pool_at + f[2][1])
        out += pool
    words = list(hwords)
    k = 0
    for i, w in enumerate(words):  # nonzero header words are the offsets of tables 2..n, in order
        if w:
            k += 1
            words[i] = offsets[k]
    struct.pack_into('<%dI' % len(words), out, 12, *words)
    return bytes(out)


def pool_string(pool, rel):
    return pool[rel:pool.index(b'\0', rel)]


def clone_family(table, pool, old, new, hash_fn):
    """Copies the rows named old / old_* as new / new_*: row hashes, field values equal to the hash of any copied
    row's old name (or of old itself), and string fields equal to old are rewritten. Returns (rows, new pool)."""
    fam = [r for r in table.rows if r.name == old.encode() or r.name.startswith(old.encode() + b'_')]
    rename = {hash_fn(r.name.decode()): hash_fn(new + r.name.decode()[len(old):]) for r in fam}
    rename[hash_fn(old)] = hash_fn(new)
    pool = bytearray(pool)
    new_str = None
    out = []
    for r in fam:
        name = new + r.name.decode()[len(old):]
        fields = []
        for c, t, v in r.fields:
            if isinstance(v, tuple):
                if pool_string(pool, v[1]) == old.encode():
                    if new_str is None:
                        new_str = len(pool)
                        pool += new.encode() + b'\0'
                    v = ('pool', new_str)
            elif v in rename:
                v = rename[v]
            fields.append([c, t, v])
        out.append(Row(hash_fn(name), name.encode(), fields))
    return out, bytes(pool)


if __name__ == '__main__':
    import os
    sys.path.insert(0, os.path.dirname(__file__))
    import layout_learn
    z = layout_learn.obb()
    d = z.read(sys.argv[1])
    head, tables, pool = parse(d)
    print('round trip identical:', pack(head, tables, pool) == d, '| header words', [hex(x) for x in head[2]])
    for t in tables:
        print('table %s: %d rows, e.g. %s' % (t.name.decode(), len(t.rows), [r.name.decode() for r in t.rows[:8]]))


def with_tables(head, tables):
    """A head for pack_all after tables were added or removed: table count, header size 8 + 4 n rounded up to 16
    (WorldTour.dat 3 -> 32, Versus_Tuning 9 -> 48, HotLapWT_Tuning 11 -> 64), one offset word per table after the first."""
    n = len(tables)
    hs = (8 + 4 * n + 15) & ~15
    words = (hs - 12) // 4
    return (n, hs, tuple([1] * (n - 1) + [0] * (words - (n - 1))))
