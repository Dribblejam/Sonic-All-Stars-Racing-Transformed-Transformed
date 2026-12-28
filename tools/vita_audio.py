"""SAART+ audio: the Vita's Wwise packages, converted to codecs the mobile Wwise decodes (analysis/audio.md).

The Vita media (HEVAG 24 kHz in banks, ATRAC9 48 kHz streams) are higher quality than mobile's (IMA ADPCM 11-22 kHz in
banks, 16 kHz mono voices). Same Wwise version (bank 72) and the same bank/event ids, so the Vita banks are used:
  - media embedded in banks -> 16-bit PCM (lossless vs the Vita decode; BANK_CODEC = 'ima' falls back to ADPCM)
  - streamed media (and their in-bank prefetch) -> Wwise IMA ADPCM at the source rate and channel count
  - HIRC sources (Sound, Music Track) get the new codec plugin id and the new in-bank offsets/sizes
  - mobile-only content is kept: banks AS_Dragon, Ryo_Transforms, Cvo_Dragon (+ their streams), and the 23 mobile UI
    events (ASN_UI_FE, ASN_UI_Ingame, AS_Global) the Vita banks lack, merged in with their objects and media
Decoding: tools/ext/libwemtx.dylib (tools/wem_transcode.c, tools/build_wem_transcode.sh). Converted media are cached
in out/audio_cache (keyed by the source bytes); packages are written to out/audio/<name>.pck.

usage: python tools/vita_audio.py build [--jobs=N]   write out/audio/*.pck
       python tools/vita_audio.py verify             structural check of out/audio
       python tools/vita_audio.py check [N]          round trip and Vita-vs-mobile comparison on N sounds per codec
"""
import array
import collections
import ctypes
import hashlib
import math
import multiprocessing
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_lib = None


def lib():
    global _lib
    if _lib is None:
        _lib = ctypes.CDLL(os.path.join(HERE, 'ext', 'libwemtx.dylib'))
        _lib.wem_transcode.restype = ctypes.c_long
        _lib.wem_transcode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
                                       ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
        _lib.wem_transcode_bound.restype = ctypes.c_size_t
        _lib.wem_transcode_bound.argtypes = [ctypes.c_size_t]
        _lib.wem_ima_decode.restype = ctypes.c_size_t
        _lib.wem_ima_decode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_void_p]
    return _lib


def transcode(wem, want_pcm=False):
    """Vita WEM bytes -> (mobile WEM bytes, source PCM array('h') or None). Raises on failure."""
    L = lib()
    cap = L.wem_transcode_bound(len(wem))
    out = ctypes.create_string_buffer(cap)
    pcm, pcm_cap, frames = None, 0, ctypes.c_size_t(0)
    if want_pcm:
        pcm_cap = len(wem) * 16 + 4096
        pcm = (ctypes.c_int16 * pcm_cap)()
    n = L.wem_transcode(wem, len(wem), out, cap, pcm, pcm_cap, ctypes.byref(frames))
    if n < 0:
        raise ValueError('wem_transcode error %d' % n)
    src = None
    if want_pcm:
        ch = struct.unpack_from('<H', riff_chunks(wem)[b'fmt '], 2)[0]
        src = array.array('h', bytes(pcm)[:frames.value * ch * 2])
    return out.raw[:n], src


def riff_chunks(w):
    p, o = 12, {}
    while p + 8 <= len(w):
        t, s = w[p:p + 4], struct.unpack_from('<I', w, p + 4)[0]
        o.setdefault(t, w[p + 8:p + 8 + s])
        p += 8 + s + (s & 1)
    return o


def ima_decode(wem):
    """Mobile-format IMA WEM -> (rate, channels, PCM array('h'))."""
    c = riff_chunks(wem)
    _, ch, rate = struct.unpack_from('<HHI', c[b'fmt '], 0)
    d = c[b'data']
    blocks = len(d) // (0x24 * ch)
    pcm = (ctypes.c_int16 * (blocks * 64 * ch + 1))()
    n = lib().wem_ima_decode(d, len(d), ch, pcm)
    return rate, ch, array.array('h', bytes(pcm)[:n * ch * 2])


def mono(pcm, ch):
    return pcm if ch == 1 else array.array('h', [(pcm[i] + pcm[i + 1]) // 2 for i in range(0, len(pcm) - 1, 2)])


def resample(x, r_from, r_to):
    if r_from == r_to:
        return list(x)
    n = int(len(x) * r_to / r_from)
    k = r_from / r_to
    # box filter over the step (crude anti-alias), then linear pick
    w = max(1, int(round(k)))
    acc = [0] * (len(x) + 1)
    for i, v in enumerate(x):
        acc[i + 1] = acc[i] + v
    sm = [(acc[min(len(x), i + w)] - acc[i]) / w for i in range(len(x))]
    return [sm[min(len(sm) - 1, int(j * k))] for j in range(n)]


def snr(ref, test):
    n = min(len(ref), len(test))
    s = sum(v * v for v in ref[:n]) or 1
    e = sum((ref[i] - test[i]) ** 2 for i in range(n)) or 1e-9
    return 10 * math.log10(s / e)


def best_corr(a, b, lags=40):
    n = min(len(a), len(b)) - lags
    if n <= 100:
        return 0.0, 0
    best = (0.0, 0)
    for lag in range(-lags, lags + 1):
        sab = saa = sbb = 0.0
        for i in range(lags, n, 3):
            x, y = a[i], b[i + lag]
            sab += x * y
            saa += x * x
            sbb += y * y
        c = sab / math.sqrt(saa * sbb) if saa and sbb else 0.0
        if c > best[0]:
            best = (c, lag)
    return best


def check(n_per):
    sys.path.insert(0, os.path.join(HERE, 'survey'))
    import audio_q
    import layout_learn
    z = layout_learn.obb()
    root = os.path.join(HERE, '..')

    def media(get):
        out = {}
        for pk in audio_q.PACKS:
            a = audio_q.akpk(get(pk))
            for _, b in a['banks']:
                for mid, w in audio_q.bank_media(b):
                    out.setdefault(mid, w)
            for sid, w in a['streams']:
                out[sid] = w
        return out
    mob = media(lambda pk: z.read('data/common/data/sound/%s.pck' % pk))
    vit = media(lambda pk: open(os.path.join(root, 'vita_data', 'sound', pk + '.pck'), 'rb').read())
    by_codec = {}
    for mid in sorted(set(mob) & set(vit)):
        cv = struct.unpack_from('<H', riff_chunks(vit[mid])[b'fmt '])[0]
        if struct.unpack_from('<H', riff_chunks(mob[mid])[b'fmt '])[0] == 2:
            by_codec.setdefault(cv, []).append(mid)
    for cv, ids in sorted(by_codec.items()):
        step = max(1, len(ids) // n_per)
        for mid in ids[::step][:n_per]:
            out, src = transcode(vit[mid], want_pcm=True)
            rate, ch, rt = ima_decode(out)
            mr, mch, mp = ima_decode(mob[mid])
            a = resample(mono(src, ch), rate, mr)
            c, lag = best_corr(a, list(mono(mp, mch)))
            print('%08x %s %dHz %dch %.2fs  roundtrip SNR %.1f dB | mobile %dHz %dch %.2fs  corr %.3f lag %d' % (
                mid, {0xfffb: 'hevag', 0xfffc: 'atrac9'}.get(cv, hex(cv)), rate, ch, len(src) / ch / rate,
                snr(src, rt), mr, mch, len(mp) / mch / mr, c, lag))


# ---------------------------------------------------------------------------------------------------------- build

ROOT = os.path.join(HERE, '..')
PACKS = ['SoundBanks', 'StreamsEng', 'StreamsFra', 'StreamsGer', 'StreamsIta', 'StreamsSpa', 'StreamsMulti']
OBB_DIR = 'data/common/data/sound/'
BANK_CODEC = 'pcm'  # media embedded in banks: 'pcm' (16-bit) or 'ima'
PLUGIN = {'pcm': 0x00010001, 'ima': 0x00020001}
VITA_CODEC_PLUGINS = (0x000c0001, 0x000d0001)  # ATRAC9, HEVAG
MOBILE_ONLY_BANKS = {0x04e6933d: 'AS_Dragon', 0x0bd682ff: 'Ryo_Transforms', 0x257ae45d: 'Cvo_Dragon'}
MERGE_BANKS = {0xa9d96366: 'ASN_UI_FE', 0xd2b098d2: 'ASN_UI_Ingame', 0xba6572a1: 'AS_Global'}
ALIGN = 16
CACHE = os.path.join(ROOT, 'out', 'audio_cache')


def read_pck(buf):
    """AKPK v1 -> {'langs': {id: name}, 'langmap': bytes, 'banks': [(id, lang, data)], 'streams': [...]}"""
    magic, hsize, ver, lsz, bsz, ssz, esz = struct.unpack_from('<4s6I', buf, 0)
    assert magic == b'AKPK' and ver == 1, (magic, ver)
    lm = buf[28:28 + lsz]
    langs = {}
    for k in range(struct.unpack_from('<I', lm)[0]):
        off, lid = struct.unpack_from('<II', lm, 4 + 8 * k)
        s = lm[off:]
        if len(s) > 1 and s[1] == 0:  # UTF-16 names (mobile StreamsMulti)
            e = 0
            while e + 1 < len(s) and s[e:e + 2] != b'\0\0':
                e += 2
            langs[lid] = s[:e].decode('utf-16le')
        else:
            langs[lid] = s[:s.find(b'\0')].decode()
    out = {'langs': langs, 'langmap': lm}
    p = 28 + lsz
    for nm, sz in (('banks', bsz), ('streams', ssz)):
        ents = []
        for k in range(struct.unpack_from('<I', buf, p)[0]):
            fid, blk, fsz, start, lang = struct.unpack_from('<5I', buf, p + 4 + 20 * k)
            ents.append((fid, lang, buf[start * blk:start * blk + fsz]))
        out[nm] = ents
        p += sz
    return out


def write_pck(langmap, banks, streams):
    """AKPK v1 with the given language map; entries [(id, lang, data)] sorted by (id, lang), 16-byte aligned."""
    def lut(ents, first):
        b, pos, blobs = [struct.pack('<I', len(ents))], first, []
        for fid, lang, data in ents:
            b.append(struct.pack('<5I', fid, ALIGN, len(data), pos // ALIGN, lang))
            blobs.append((pos, data))
            pos += (len(data) + ALIGN - 1) // ALIGN * ALIGN
        return b''.join(b), blobs, pos
    banks = sorted(banks, key=lambda e: (e[0], e[1]))
    streams = sorted(streams, key=lambda e: (e[0], e[1]))
    lsz, bsz, ssz, esz = len(langmap), 4 + 20 * len(banks), 4 + 20 * len(streams), 4
    hdr_end = 28 + lsz + bsz + ssz + esz
    first = (hdr_end + ALIGN - 1) // ALIGN * ALIGN
    blut, bblobs, pos = lut(banks, first)
    slut, sblobs, end = lut(streams, pos)
    out = bytearray(end)
    struct.pack_into('<4s6I', out, 0, b'AKPK', 20 + lsz + bsz + ssz + esz, 1, lsz, bsz, ssz, esz)
    out[28:hdr_end] = langmap + blut + slut + struct.pack('<I', 0)
    for p, d in bblobs + sblobs:
        out[p:p + len(d)] = d
    return bytes(out)


def bank_chunks(b):
    p, out = 0, []
    while p + 8 <= len(b):
        tag, sz = b[p:p + 4], struct.unpack_from('<I', b, p + 4)[0]
        out.append([tag, b[p + 8:p + 8 + sz]])
        p += 8 + sz
    return out


def hirc_objects(h):
    """[(type, id, body)] in bank order (body = after the id)."""
    n, p, out = struct.unpack_from('<I', h)[0], 4, []
    for _ in range(n):
        t, sz, oid = struct.unpack_from('<BII', h, p)
        out.append((t, oid, h[p + 9:p + 5 + sz]))
        p += 5 + sz
    return out


def hirc_bytes(objs):
    return struct.pack('<I', len(objs)) + b''.join(struct.pack('<BII', t, 4 + len(b), oid) + b for t, oid, b in objs)


def sources(t, body):
    """[(offset of the AkBankSourceData in body, plugin, stream type, source id)] for Sound (2) / Music Track (11)."""
    if t == 2:
        offs, p = [0], None
    elif t == 11:
        n = struct.unpack_from('<I', body)[0]
        offs, p = [], 4
        for _ in range(n):
            offs.append(p)
            plug, st = struct.unpack_from('<II', body, p)
            p += 8 + 8 + (8 if st != 1 else 0) + 1
            if plug & 0xf == 2:  # source plugin: parameter block
                p += 4 + struct.unpack_from('<I', body, p)[0]
    else:
        return []
    out = []
    for o in offs:
        plug, st, src = struct.unpack_from('<III', body, o)
        out.append((o, plug, st, src))
    return out


def wem_fmt(w):
    c = riff_chunks(w)
    return struct.unpack_from('<HHII', c[b'fmt '], 0)  # codec, channels, rate, avg bytes/s


def pcm_wem(src_wem, pcm, ch):
    """16-bit PCM WEM in the 24-byte fmt layout mobile's ADPCM WEMs use (tag 0xfffe), cue/LIST/smpl kept."""
    c = riff_chunks(src_wem)
    _, _, rate, _ = struct.unpack_from('<HHII', c[b'fmt '], 0)
    mask = struct.unpack_from('<I', c[b'fmt '], 0x14)[0]
    fmt = struct.pack('<HHIIHHHHI', 0xfffe, ch, rate, rate * 2 * ch, 2 * ch, 16, 6, 16, mask)
    body = b'fmt ' + struct.pack('<I', 24) + fmt
    for tag in (b'cue ', b'LIST', b'smpl'):
        if tag in c:
            d = c[tag]
            body += tag + struct.pack('<I', len(d)) + d + (b'\0' if len(d) & 1 else b'')
    junk = (64 - (12 + len(body) + 8 + 8) % 64) % 64
    body += b'JUNK' + struct.pack('<I', junk) + bytes(junk)
    data = pcm.tobytes()
    body += b'data' + struct.pack('<I', len(data)) + data
    return b'RIFF' + struct.pack('<I', 4 + len(body)) + b'WAVE' + body


def _convert_job(job):
    key, kind, wem = job
    path = os.path.join(CACHE, '%s.%s' % (key, kind))
    if os.path.exists(path):
        return key, kind, None
    if kind == 'pcm':
        _, src = transcode(wem, want_pcm=True)
        out = pcm_wem(wem, src, wem_fmt(wem)[1])
    else:
        out, _ = transcode(wem)
    tmp = path + '.tmp%d' % os.getpid()
    with open(tmp, 'wb') as f:
        f.write(out)
    os.replace(tmp, path)
    return key, kind, len(out)


def media_key(wem):
    return hashlib.sha1(wem).hexdigest()[:20]


class Converter:
    """Collects (wem, kind) requests, converts them in parallel (cached), then serves the results."""
    def __init__(self, jobs):
        self.jobs, self.want = jobs, {}

    def request(self, wem, kind):
        k = media_key(wem)
        self.want[(k, kind)] = wem
        return k

    def run(self):
        os.makedirs(CACHE, exist_ok=True)
        todo = [(k, kind, w) for (k, kind), w in self.want.items()
                if not os.path.exists(os.path.join(CACHE, '%s.%s' % (k, kind)))]
        print('media to convert: %d (%d cached)' % (len(todo), len(self.want) - len(todo)), flush=True)
        if todo:
            with multiprocessing.Pool(self.jobs) as pool:
                for i, _ in enumerate(pool.imap_unordered(_convert_job, todo, chunksize=4)):
                    if (i + 1) % 500 == 0:
                        print('  converted %d / %d' % (i + 1, len(todo)), flush=True)

    def get(self, wem, kind):
        with open(os.path.join(CACHE, '%s.%s' % (media_key(wem), kind)), 'rb') as f:
            return f.read()


def is_vita_media(w):
    return w[:4] == b'RIFF' and wem_fmt(w)[0] in (0xfffb, 0xfffc)


def prefetch_bytes(stream_new, old_prefetch, stream_old):
    """In-bank prefetch for a converted stream: the same play time as the Vita's prefetch, whole ADPCM blocks."""
    c_old, c_new = riff_chunks(stream_old), riff_chunks(stream_new)
    hdr_old = stream_old.find(b'data') + 8
    hdr_new = stream_new.find(b'data') + 8
    avg_old = struct.unpack_from('<I', c_old[b'fmt '], 8)[0]
    _, ch, _, avg_new = struct.unpack_from('<HHII', c_new[b'fmt '], 0)
    secs = max(0, len(old_prefetch) - hdr_old) / avg_old
    blk = 0x24 * ch
    n = hdr_new + int(math.ceil(secs * avg_new / blk)) * blk
    return stream_new[:min(n, len(stream_new))]


def rebuild_bank(bank, conv, stream_media, extra_objs=(), extra_media=None, report=None):
    """Vita bank -> mobile codecs. stream_media: {source id: Vita stream wem} for prefetch sources.
    extra_objs: [(type, id, body, anchor id)] mobile objects inserted before anchor (None = at the end);
    extra_media: {media id: mobile wem} added to DIDX/DATA as they are."""
    ch = bank_chunks(bank)
    tags = [t for t, _ in ch]
    d = dict((t, b) for t, b in ch)
    didx = list(struct.iter_unpack('<3I', d.get(b'DIDX', b'')))
    data = d.get(b'DATA', b'')
    objs = hirc_objects(d[b'HIRC']) if b'HIRC' in d else []
    st_of = {}
    for t, oid, body in objs + [(t, i, b) for t, i, b, _ in extra_objs]:
        for _, plug, st, src in sources(t, body):
            if plug in VITA_CODEC_PLUGINS:
                st_of[src] = st
    media = []  # (id, new wem, codec kind or None)
    for mid, off, sz in didx:
        w = data[off:off + sz]
        if is_vita_media(w):
            if st_of.get(mid) == 2:
                full = stream_media[mid]
                media.append((mid, prefetch_bytes(conv.get(full, 'ima'), w, full), 'ima'))
            else:
                media.append((mid, conv.get(w, BANK_CODEC), BANK_CODEC))
        else:
            media.append((mid, w, None))
        if report is not None:
            report['bank media ' + (media[-1][2] or 'kept')] += 1
    have = {m for m, _, _ in media}
    for mid, w in (extra_media or {}).items():
        if mid not in have:
            media.append((mid, w, None))
    # new DATA + DIDX
    blob, entries = bytearray(), []
    for mid, w, _ in media:
        blob += bytes((-len(blob)) % ALIGN)
        entries.append((mid, len(blob), len(w)))
        blob += w
    # HIRC: insert extras, then patch sources
    if extra_objs:
        index = {oid: k for k, (_, oid, _) in enumerate(objs)}
        before = collections.defaultdict(list)
        tail = []
        for t, oid, body, anchor in extra_objs:
            (before[index[anchor]] if anchor in index else tail).append((t, oid, body))
        merged = []
        for k, o in enumerate(objs):
            merged += before.get(k, [])
            merged.append(o)
        objs = merged + tail
    # layout: HIRC media offsets count from the bank file start; patching does not change the HIRC size
    sizes = {b'DIDX': 12 * len(entries), b'DATA': len(blob), b'HIRC': len(hirc_bytes(objs)) if b'HIRC' in d else 0}
    pos, data_start = 0, 0
    for t in tags:
        if t == b'DATA':
            data_start = pos + 8
        pos += 8 + sizes.get(t, len(d[t]))
    loc = {mid: (off, sz) for mid, off, sz in entries}
    kind = {mid: k for mid, _, k in media}
    patched = []
    for t, oid, body in objs:
        if t == 12:
            body = fill_music_switch(body, report)
        if t == 9:
            body = flatten_car_offload(body, report)
        if oid in VOLUME_DB:
            body = add_volume(body, VOLUME_DB[oid], report)
        srcs = sources(t, body)
        if srcs:
            body = bytearray(body)
            for o, plug, st, src in srcs:
                if plug & 0xf != 1:  # source plugins (tone/silence) have no media
                    continue
                if plug in VITA_CODEC_PLUGINS:
                    struct.pack_into('<I', body, o, PLUGIN['ima' if st == 1 else kind.get(src) or 'ima'])
                if st != 1:
                    assert src in loc, ('embedded source without media', hex(oid), hex(src))
                    struct.pack_into('<II', body, o + 16, data_start + loc[src][0], loc[src][1])
                if report is not None:
                    report['sources patched st%d' % st] += 1
            body = bytes(body)
        patched.append((t, oid, body))
    new_ch = []
    for t in tags:
        new_ch.append([t, b''.join(struct.pack('<3I', *e) for e in entries) if t == b'DIDX' else bytes(blob)
                       if t == b'DATA' else hirc_bytes(patched) if t == b'HIRC' else d[t]])
    return b''.join(t + struct.pack('<I', len(b)) + b for t, b in new_ch)


# Music switch fallback (owner, 2026-10-25: Starlight Carnival had no music). The Vita's track music is a music switch
# on the vehicle mode: Car 0x3a97a3bd, boat 0x6afe622f, plane 0x06d5c49d, intro 0x4315c729, AllStar 0xf1614b26 and
# Basic_Looping 0x98775c2e (association list {u32 state, u32 child} at the end of the object). Mobile's music was a
# basic loop and the mobile game asks for Basic_Looping; Starlight Carnival's switch has no Basic_Looping child (0 =
# silence). An empty Basic_Looping now plays the Car child.
MUSIC_CAR, MUSIC_BASIC = 0x3a97a3bd, 0x98775c2e
MUSIC_FALLBACK_STATES = (MUSIC_BASIC,)


def fill_music_switch(body, report=None):
    car = body.rfind(struct.pack('<I', MUSIC_CAR))
    if car < 0 or car + 8 > len(body):
        return body
    child = body[car + 4:car + 8]
    if child == b'\0\0\0\0':
        return body
    out = bytearray(body)
    for st in MUSIC_FALLBACK_STATES:
        k = out.rfind(struct.pack('<I', st) + b'\0\0\0\0')
        if k >= 0:
            out[k + 4:k + 8] = child
            if report is not None:
                report['music switch: empty Basic_Looping -> the Car music'] += 1
    return bytes(out)


# Car engine: the Vita's engine layers each carry a volume curve on CarEngineLoad that FALLS as the load rises (the
# off-throttle / engine-braking sound, loudest at low load) next to the rising one. Mobile drifts by holding brake
# (the load drops while the throttle stays on), so with the Vita banks drifting sounded like accelerating and braking
# at once (owner, 2026-10-26). Sumo removed exactly these from the mobile banks: mobile has 32 CarEngineLoad curves,
# all rising, the Vita 38 falling of 114 (boats keep their falling curves on both, so they are left alone). Each
# falling CarEngineLoad volume curve of a layer container is made flat at its full-load end (no attenuation change
# with load), leaving the rising curves and the Vita samples as they are.
CAR_ENGINE_LOAD = 0x1863a177  # FNV-1 of 'carengineload'


def flatten_car_offload(body, report=None):
    key = struct.pack('<I', CAR_ENGINE_LOAD)
    out, i = None, body.find(key)
    while i >= 0:
        if i + 15 <= len(body):
            param, _ = struct.unpack_from('<II', body, i + 4)
            sc, n = body[i + 12], struct.unpack_from('<H', body, i + 13)[0]
            if param == 0 and sc <= 4 and 2 <= n <= 16 and i + 15 + 12 * n <= len(body):
                pts = [struct.unpack_from('<ffI', body, i + 15 + 12 * k) for k in range(n)]
                xs = [p[0] for p in pts]
                if xs == sorted(xs) and pts[-1][1] < pts[0][1]:
                    out = out or bytearray(body)
                    for k, (x, y, interp) in enumerate(pts):
                        struct.pack_into('<ffI', out, i + 15 + 12 * k, x, 0.0, interp)
                    if report is not None:
                        report['car engine: off-throttle (falling) load curves flattened, as mobile'] += 1
        i = body.find(key, i + 1)
    return bytes(out) if out is not None else body


# Volume changes (dB, added to the object's Volume property) by object id. The drift sounds (owner, 2026-11-17: "the
# loudest in the game ... overpowering almost all other audio"): audiodat.dat names the events Play_DriftingSkid /
# Play_DriftingLoop / Play_BrakingSkid (FNV-1 ids in ASN_Global_Vehicles' bank 0x1a32f102). The skids' actor-mixer
# 0x2a505cfa holds exactly the drift skid (0x25cf0d4e), braking skid (0x334f325e) and a Vita-only extra layer (0x384dba01,
# a second action of Play_DriftingSkid that mobile's bank lacks); the drift loop is 0x10408f10 (switch container; its
# mixer 0x312a25fc has 3 other children). Their media is hot: -9..-13 dBFS RMS, peaks at 0 dB.
# (-6 first: owner, 2026-11-17 "worked but a little too quiet now")
VOLUME_DB = {0x2a505cfa: -3.0, 0x10408f10: -3.0}


def add_volume(body, db, report=None):
    """+db on the Volume property (id 0) of a container / actor-mixer whose NodeBaseParams start the body (no effects):
    fx override u8, fx count u8, bus u32, parent u32, priority u8 x2, prop count u8, ids, values (f32)."""
    if body[1] != 0:
        raise SystemExit('add_volume: object with effects (layout not handled)')
    at = 12
    n = body[at]
    ids = list(body[at + 1:at + 1 + n])
    vals = list(struct.unpack_from('<%df' % n, body, at + 1 + n))
    if 0 in ids:
        vals[ids.index(0)] += db
    else:
        ids, vals = [0] + ids, [db] + vals
    out = body[:at] + bytes([len(ids)] + ids) + struct.pack('<%df' % len(vals), *vals) + body[at + 1 + n + 4 * n:]
    if report is not None:
        report['volume changed by hand (VOLUME_DB)'] += 1
    return out


def mobile_extras(mob_bank, vita_bank):
    """Mobile objects (with anchors) and embedded media a Vita bank lacks."""
    mo = hirc_objects(bank_chunks_dict(mob_bank)[b'HIRC'])
    vids = {oid for _, oid, _ in hirc_objects(bank_chunks_dict(vita_bank)[b'HIRC'])}
    extra, pending = [], []
    for t, oid, body in mo:
        if oid in vids:
            for p in pending:
                extra.append(p + (oid,))
            pending = []
        else:
            pending.append((t, oid, body))
    extra += [p + (None,) for p in pending]
    want = {src for t, _, body, _ in extra for _, _, st, src in sources(t, body) if st != 1}
    d = bank_chunks_dict(mob_bank)
    data = d.get(b'DATA', b'')
    media = {mid: data[o:o + s] for mid, o, s in struct.iter_unpack('<3I', d.get(b'DIDX', b'')) if mid in want}
    streamed = {src for t, _, body, _ in extra for _, _, st, src in sources(t, body) if st == 1}
    return extra, media, streamed


def bank_chunks_dict(b):
    return dict((t, d) for t, d in bank_chunks(b))


def streamed_sources(bank):
    d = bank_chunks_dict(bank)
    if b'HIRC' not in d:
        return set()
    return {src for t, _, body in hirc_objects(d[b'HIRC']) for _, _, st, src in sources(t, body) if st == 1}


def build(jobs):
    sys.path.insert(0, HERE)
    import layout_learn
    z = layout_learn.obb()
    vita = {pk: read_pck(open(os.path.join(ROOT, 'vita_data', 'sound', pk + '.pck'), 'rb').read()) for pk in PACKS}
    mob = {pk: read_pck(z.read(OBB_DIR + pk + '.pck')) for pk in PACKS}
    report = collections.Counter()
    conv = Converter(jobs)
    # every Vita stream (all packs) -> ima; every Vita bank's embedded media -> BANK_CODEC (prefetch -> from stream)
    vstream = {}
    for pk in PACKS:
        for sid, lang, w in vita[pk]['streams']:
            vstream.setdefault(sid, w)
            if is_vita_media(w):
                conv.request(w, 'ima')
    for pk in PACKS:
        for bid, lang, b in vita[pk]['banks']:
            d = bank_chunks_dict(b)
            pre = set()
            if b'HIRC' in d:
                pre = {src for t, _, body in hirc_objects(d[b'HIRC']) for _, _, st, src in sources(t, body) if st == 2}
            data = d.get(b'DATA', b'')
            for mid, o, s in struct.iter_unpack('<3I', d.get(b'DIDX', b'')):
                w = data[o:o + s]
                if is_vita_media(w) and mid not in pre:
                    conv.request(w, BANK_CODEC)
    conv.run()
    # mobile banks by id (the sfx copy, else any)
    mob_banks = {}
    for pk in PACKS:
        for bid, lang, b in mob[pk]['banks']:
            if mob[pk]['langs'].get(lang) == 'sfx' or bid not in mob_banks:
                mob_banks[bid] = b
    outdir = os.path.join(ROOT, 'out', 'audio')
    os.makedirs(outdir, exist_ok=True)
    out_banks, need_streams = {}, set()
    for pk in PACKS:
        V, M = vita[pk], mob[pk]
        vlang = {name: lid for lid, name in V['langs'].items()}
        banks = out_banks[pk] = []
        for bid, lang, b in V['banks']:
            extra, emedia = [], {}
            if bid in MERGE_BANKS and bid in mob_banks:
                extra, emedia, estreamed = mobile_extras(mob_banks[bid], b)
                report['merged mobile objects (%s)' % MERGE_BANKS[bid]] += len(extra)
                need_streams |= estreamed
            banks.append((bid, lang, rebuild_bank(b, conv, vstream, extra, emedia, report)))
        for bid, lang, b in M['banks']:  # mobile-only banks, in the languages this package has
            if bid in MOBILE_ONLY_BANKS and M['langs'].get(lang) in vlang:
                banks.append((bid, vlang[M['langs'][lang]], b))
                need_streams |= streamed_sources(b)
                report['mobile-only bank %s (%s)' % (MOBILE_ONLY_BANKS[bid], pk)] += 1
    for pk in PACKS:
        V, M = vita[pk], mob[pk]
        vlang = {name: lid for lid, name in V['langs'].items()}
        streams, have = [], set()
        for sid, lang, w in V['streams']:
            streams.append((sid, lang, conv.get(w, 'ima') if is_vita_media(w) else w))
            have.add((sid, lang))
        for sid, lang, w in M['streams']:  # mobile streams the kept mobile content plays
            l2 = vlang.get(M['langs'].get(lang))
            if sid in need_streams and l2 is not None and (sid, l2) not in have:
                streams.append((sid, l2, w))
                have.add((sid, l2))
                report['mobile streams kept (%s)' % pk] += 1
        out = write_pck(V['langmap'], out_banks[pk], streams)
        with open(os.path.join(outdir, pk + '.pck'), 'wb') as f:
            f.write(out)
        print('%-12s %4d banks %5d streams %7.1f MB (Vita %6.1f MB, mobile %6.1f MB)' % (
            pk, len(out_banks[pk]), len(streams), len(out) / 1e6,
            os.path.getsize(os.path.join(ROOT, 'vita_data', 'sound', pk + '.pck')) / 1e6,
            z.getinfo(OBB_DIR + pk + '.pck').file_size / 1e6), flush=True)
    missing = need_streams - {sid for pk in PACKS for sid, _, _ in mob[pk]['streams']}
    report['mobile streams needed but not found'] = len(missing)
    for k, n in sorted(report.items()):
        print('  %-50s %d' % (k, n))


def verify():
    """Structural check of out/audio: every HIRC source of every bank has a codec mobile decodes; embedded/prefetch
    sources point at a RIFF of that codec inside their bank; streamed sources exist in a package; ADPCM media decode."""
    outdir = os.path.join(ROOT, 'out', 'audio')
    packs = {pk: read_pck(open(os.path.join(outdir, pk + '.pck'), 'rb').read()) for pk in PACKS}
    streams = {}
    for pk, P in packs.items():
        for sid, lang, w in P['streams']:
            streams.setdefault(sid, []).append((pk, P['langs'][lang], w))
    want_fmt = {0x00010001: (0xfffe, 0x0001), 0x00020001: (0x0002,), 0x00040001: (0xffff,)}
    c, bad = collections.Counter(), []
    for pk, P in packs.items():
        for bid, lang, b in P['banks']:
            d = bank_chunks_dict(b)
            if b'HIRC' not in d:
                continue
            for t, oid, body in hirc_objects(d[b'HIRC']):
                for o, plug, st, src in sources(t, body):
                    if plug & 0xf != 1:
                        c['source plugin (no media) %#x' % plug] += 1
                        continue
                    if plug not in want_fmt:
                        bad.append('%s bank %08x obj %08x: plugin %#x' % (pk, bid, oid, plug))
                        continue
                    if st == 1:
                        if src not in streams:
                            bad.append('%s bank %08x obj %08x: stream %08x missing' % (pk, bid, oid, src))
                        else:
                            fmts = {wem_fmt(w)[0] for _, _, w in streams[src]}
                            if not fmts <= set(want_fmt[plug]):
                                bad.append('stream %08x codec %s vs plugin %#x' % (src, fmts, plug))
                            c['streamed %#x ok' % plug] += 1
                        continue
                    off, sz = struct.unpack_from('<II', body, o + 16)
                    w = b[off:off + sz]
                    if w[:4] != b'RIFF' or wem_fmt(w)[0] not in want_fmt[plug]:
                        bad.append('%s bank %08x obj %08x src %08x: media at %d is %r' % (pk, bid, oid, src, off, w[:4]))
                        continue
                    c['st%d %#x ok' % (st, plug)] += 1
    # decode spot check: ADPCM from every package
    for pk, P in packs.items():
        ws = [w for _, _, w in P['streams'] if w[:4] == b'RIFF' and wem_fmt(w)[0] == 2][:20]
        for w in ws:
            rate, ch, pcm = ima_decode(w)
            peak = max((abs(v) for v in pcm), default=0)
            c['%s ADPCM decoded, silent' % pk if peak < 64 else '%s ADPCM decoded, audible' % pk] += 1
    for k, n in sorted(c.items()):
        print('  %-45s %d' % (k, n))
    print('problems: %d' % len(bad))
    for x in bad[:30]:
        print('  ' + x)
    return not bad


if __name__ == '__main__':
    if sys.argv[1:2] == ['verify']:
        sys.exit(0 if verify() else 1)
    if sys.argv[1:2] == ['check']:
        check(int(sys.argv[2]) if len(sys.argv) > 2 else 4)
    elif sys.argv[1:2] == ['build']:
        j = [a.split('=', 1)[1] for a in sys.argv if a.startswith('--jobs=')]
        build(int(j[0]) if j else max(1, (os.cpu_count() or 4) - 1))
