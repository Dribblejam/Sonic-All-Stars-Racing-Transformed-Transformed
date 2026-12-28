"""Compare Wwise media quality, Vita vs mobile, per media id (read-only survey).

Reads both builds' AKPK packages (SoundBanks.pck: banks with embedded media in DIDX/DATA; Streams*.pck: loose WEMs),
parses each WEM's RIFF fmt chunk and writes a per-id table plus a summary.

usage: python tools/survey/audio_q.py [--out analysis/audio_quality.json]
"""
import collections
import json
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import layout_learn  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..', '..')
PACKS = ['SoundBanks', 'StreamsEng', 'StreamsMulti']
CODEC = {0x0002: 'ima_adpcm', 0xfffb: 'hevag', 0xfffc: 'atrac9', 0xfffe: 'pcm_ext', 0x0001: 'pcm',
         0xffff: 'vorbis'}


def akpk(buf):
    """{'banks': [(id, data)], 'streams': [(id, data)]}"""
    _, hsize, ver, lsz, bsz, ssz = struct.unpack_from('<4s5I', buf, 0)
    base = 28
    out = {}
    for nm, off, sz in (('banks', base + lsz, bsz), ('streams', base + lsz + bsz, ssz)):
        cnt = struct.unpack_from('<I', buf, off)[0]
        ents = []
        for k in range(cnt):
            fid, blk, fsz, start, lang = struct.unpack_from('<5I', buf, off + 4 + 20 * k)
            ents.append((fid, buf[start * blk:start * blk + fsz]))
        out[nm] = ents
    return out


def bank_media(data):
    """[(media id, wem bytes)] embedded in a BKHD bank."""
    p, didx, blob = 0, None, None
    while p + 8 <= len(data):
        tag, sz = data[p:p + 4], struct.unpack_from('<I', data, p + 4)[0]
        if tag == b'DIDX':
            didx = data[p + 8:p + 8 + sz]
        elif tag == b'DATA':
            blob = data[p + 8:p + 8 + sz]
        p += 8 + sz
    if not didx or blob is None:
        return []
    return [(mid, blob[o:o + s]) for mid, o, s in struct.iter_unpack('<3I', didx)]


def wem_info(w):
    if w[:4] != b'RIFF':
        return None
    p, fmt, dsz = 12, None, 0
    while p + 8 <= len(w):
        tag, sz = w[p:p + 4], struct.unpack_from('<I', w, p + 4)[0]
        if tag == b'fmt ':
            fmt = w[p + 8:p + 8 + sz]
        elif tag == b'data':
            dsz = sz
        p += 8 + sz + (sz & 1)
    if fmt is None:
        return None
    codec, ch, rate, avg, align, bits = struct.unpack_from('<HHIIHH', fmt, 0)
    i = {'codec': CODEC.get(codec, hex(codec)), 'ch': ch, 'rate': rate, 'kbps': round(avg * 8 / 1000, 1),
         'bytes': dsz}
    if avg:
        i['sec'] = round(dsz / avg, 3)
    return i


def collect(get):
    """{media id: info} over the packs; banks' embedded media marked 'in': 'bank'."""
    out = {}
    for pk in PACKS:
        a = akpk(get(pk))
        for bid, b in a['banks']:
            for mid, w in bank_media(b):
                i = wem_info(w)
                if i:
                    i['in'] = 'bank'
                    out.setdefault(mid, i)
        for sid, w in a['streams']:
            i = wem_info(w)
            if i:
                i['in'] = pk
                out[sid] = i  # a stream supersedes a bank's prefetch copy
    return out


def main():
    z = layout_learn.obb()
    mob = collect(lambda pk: z.read('data/common/data/sound/%s.pck' % pk))
    vit = collect(lambda pk: open(os.path.join(ROOT, 'vita_data', 'sound', pk + '.pck'), 'rb').read())
    rows, summ = {}, collections.Counter()
    for mid in sorted(set(mob) | set(vit)):
        m, v = mob.get(mid), vit.get(mid)
        rows['%08x' % mid] = {'mobile': m, 'vita': v}
        if m and v:
            summ['both'] += 1
            summ['rate %s' % ('vita higher' if v['rate'] > m['rate'] else 'same' if v['rate'] == m['rate']
                              else 'mobile higher')] += 1
            summ['ch %s' % ('vita more' if v['ch'] > m['ch'] else 'same' if v['ch'] == m['ch'] else 'mobile more')] += 1
            summ['pair %s/%d -> %s/%d (%s)' % (m['codec'], m['rate'], v['codec'], v['rate'], m['in'])] += 1
        else:
            summ['only %s (%s)' % ('mobile' if m else 'vita', (m or v)['in'])] += 1
    for side, d in (('mobile', mob), ('vita', vit)):
        for i in d.values():
            summ['%s %s %dHz %dch' % (side, i['codec'], i['rate'], i['ch'])] += 1
    out = sys.argv[sys.argv.index('--out') + 1] if '--out' in sys.argv else 'analysis/audio_quality.json'
    json.dump({'summary': dict(sorted(summ.items())), 'rows': rows}, open(out, 'w'), indent=1)
    for k, n in sorted(summ.items()):
        print('%6d  %s' % (n, k))


if __name__ == '__main__':
    main()
