"""Survey the game's OBB (M2).

Reads the OBB in place (never extracts into the repo) and prints a report:
container check, compression methods, file count, per-extension and per-directory
totals, and the leading bytes of one sample per extension with a magic-based guess.

Then decodes the engine containers: .stz sections and PTEX texture tables, .sao texture
records (Sl format enum), and Wwise AKPK package tables with per-file codecs.

Usage: python tools/obb_survey.py [path-to-obb] [--json out.json]
"""
import collections
import json
import glob
import os
import re
import struct
import sys
import zipfile
import zlib

DEFAULT_OBB = next(iter(sorted(glob.glob(os.path.join("original", "obb", "*.obb")))), "")

METHODS = {0: "stored", 8: "deflate", 9: "deflate64", 12: "bzip2", 14: "lzma", 93: "zstd"}

# (prefix bytes, offset, label). Checked in order, first hit wins.
MAGICS = [
    (b"PVR\x03", 0, "PVR v3 texture"),
    (b"DDS ", 0, "DDS texture"),
    (b"\xabKTX 11\xbb", 0, "KTX 1.1 texture"),
    (b"\xabKTX 20\xbb", 0, "KTX 2.0 texture"),
    (b"PKM ", 0, "PKM (ETC1/ETC2) texture"),
    (b"\x13\xab\xa1\x5c", 0, "ASTC texture"),
    (b"BKHD", 0, "Wwise SoundBank (.bnk)"),
    (b"AKPK", 0, "Wwise file package (.pck)"),
    (b"RIFF", 0, "RIFF (WAV / Wwise .wem)"),
    (b"RIFX", 0, "RIFX (big-endian RIFF)"),
    (b"OggS", 0, "Ogg"),
    (b"\x89PNG", 0, "PNG"),
    (b"\xff\xd8\xff", 0, "JPEG"),
    (b"II\xbc", 0, "JPEG XR"),
    (b"GIF8", 0, "GIF"),
    (b"BM", 0, "BMP"),
    (b"PK\x03\x04", 0, "nested zip"),
    (b"\x1f\x8b", 0, "gzip"),
    (b"\x78\x9c", 0, "zlib stream"),
    (b"\x78\xda", 0, "zlib stream"),
    (b"\x78\x01", 0, "zlib stream"),
    (b"<?xml", 0, "XML"),
    (b"\xef\xbb\xbf<", 0, "XML (UTF-8 BOM)"),
    (b"\xff\xfe<\x00", 0, "XML (UTF-16LE)"),
    (b"\xff\xfe", 0, "UTF-16LE text"),
    (b"\xef\xbb\xbf", 0, "UTF-8 BOM text"),
]


def guess(head):
    for magic, off, label in MAGICS:
        if label and head[off:off + len(magic)] == magic:
            return label
    # PVR v2 legacy header: header size 52 at 0, 'PVR!' at 44
    if len(head) >= 48 and head[44:48] == b"PVR!":
        return "PVR v2 texture"
    if head[:1] == b"<":
        return "XML/markup"
    printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in head)
    if head and printable == len(head):
        return "text?"
    return "unknown"


def ext_of(name):
    base = name.rsplit("/", 1)[-1]
    if "." not in base:
        return "(none)"
    # Keep compound engine suffixes like .etc.gpu.sao intact for grouping, but
    # cap at the last three dotted parts so long basenames don't explode.
    parts = base.split(".")[1:]
    return "." + ".".join(parts[-3:]).lower()


def survey(path):
    st = os.stat(path)
    with open(path, "rb") as f:
        magic = f.read(16)
    rep = {"path": path, "size": st.st_size, "magic": magic.hex(" "),
           "is_zip": zipfile.is_zipfile(path)}
    if not rep["is_zip"]:
        return rep

    zf = zipfile.ZipFile(path)
    infos = [i for i in zf.infolist() if not i.is_dir()]
    rep["entries_total"] = len(zf.infolist())
    rep["files"] = len(infos)
    rep["dirs"] = rep["entries_total"] - len(infos)
    rep["comment"] = zf.comment.decode("latin-1")

    methods = collections.Counter(METHODS.get(i.compress_type, str(i.compress_type)) for i in infos)
    rep["methods"] = dict(methods)
    rep["encrypted"] = sum(1 for i in infos if i.flag_bits & 1)
    rep["zip64"] = any(i.file_size >= 0xFFFFFFFF or i.compress_size >= 0xFFFFFFFF for i in infos)
    rep["uncompressed_total"] = sum(i.file_size for i in infos)
    rep["compressed_total"] = sum(i.compress_size for i in infos)

    by_ext = collections.defaultdict(lambda: {"count": 0, "usize": 0, "csize": 0,
                                              "methods": collections.Counter(),
                                              "magics": collections.Counter()})
    by_dir = collections.defaultdict(lambda: {"count": 0, "usize": 0})
    samples = {}
    for i in infos:
        e = ext_of(i.filename)
        d = by_ext[e]
        d["count"] += 1
        d["usize"] += i.file_size
        d["csize"] += i.compress_size
        d["methods"][METHODS.get(i.compress_type, str(i.compress_type))] += 1
        with zf.open(i) as fh:
            head = fh.read(64)
        d["magics"][guess(head)] += 1
        if e not in samples:
            samples[e] = {"name": i.filename, "head16": head[:16].hex(" "),
                          "ascii": "".join(chr(b) if 32 <= b < 127 else "." for b in head[:16])}
        top = "/".join(i.filename.split("/")[:4])
        by_dir[top]["count"] += 1
        by_dir[top]["usize"] += i.file_size

    rep["by_ext"] = {k: {"count": v["count"], "usize": v["usize"], "csize": v["csize"],
                         "methods": dict(v["methods"]), "magics": dict(v["magics"])}
                     for k, v in sorted(by_ext.items(), key=lambda kv: -kv[1]["usize"])}
    rep["samples"] = samples
    rep["by_dir"] = dict(sorted(by_dir.items()))
    return rep


# Sl texture format enum -> name, from SlTexture_Platform::ms_tTextureFormatConversion
# (0x828120 in the main library, 31 x 20-byte entries {glInternal, glFormat, glType, info, block}).
SL_TEXFMT = {1: "BGRA8 (GL_BGRA_EXT)", 2: "L8", 4: "DXT1", 5: "DXT3", 6: "DXT5", 7: "DEPTH16",
             13: "RGBA16F", 14: "RGBA16F", 17: "RGBA32F", 21: "PVRTC RGB4", 22: "PVRTC RGB2",
             23: "PVRTC RGBA4", 24: "PVRTC RGBA2", 25: "ETC1", 28: "ATC RGB",
             29: "ATC RGBA explicit", 30: "ATC RGBA interp"}
PTEX_TYPE = {(32, 1): "RGBA8 32bpp", (4, 2): "ETC1 4bpp"}
WAVE_TAGS = {0x0002: "Wwise IMA ADPCM", 0xFFFF: "Wwise Vorbis", 0x0001: "PCM", 0xFFFE: "PCM (ext)"}


def stz_sections(d, to_eof=False):
    """.stz = 6 x {offset, usize, csize} header (72 bytes) + zlib streams.
    Section 3 = CPU chunk (PTEX/SCNE), 4 = RELO fixups, 5 = GPU data; 0-2 unused here.
    The game inflates each with avail_in=csize, ignoring the result (DecompressSTZ, 0x5ebbdc);
    to_eof=True instead feeds the rest of the file, which recovers streams whose csize is stale."""
    w = struct.unpack_from("<18I", d, 0)
    out = []
    for k in range(6):
        off, u, c = w[3 * k:3 * k + 3]
        if not u:
            out.append((b"", True))
            continue
        do = zlib.decompressobj()
        if to_eof:
            data = do.decompress(d[off:])
        else:  # what the game gets: avail_in = csize, avail_out = usize
            data = do.decompress(d[off:off + c], u)
        out.append((data, do.eof and len(data) == u))
    return out


def deep_stz(zf, infos):
    r = {"files": 0, "layouts": collections.Counter(), "root_chunks": collections.Counter(),
         "ptex_textures": collections.Counter(), "ptex_size_match": collections.Counter(),
         "stale_csize": []}
    for i in infos:
        if not i.filename.endswith(".stz"):
            continue
        d = zf.read(i)
        r["files"] += 1
        secs = stz_sections(d)
        if not all(ok for _, ok in secs):
            secs2 = stz_sections(d, to_eof=True)
            r["stale_csize"].append({"name": i.filename,
                                     "game_gets": [len(s) for s, _ in secs],
                                     "full": [len(s) for s, _ in secs2],
                                     "full_ok": all(ok for _, ok in secs2)})
            secs = secs2
        r["layouts"][str(tuple(k for k, (s, _) in enumerate(secs) if s))] += 1
        cpu, gpu = secs[3][0], secs[5][0]
        r["root_chunks"][cpu[:4].decode("latin-1")] += 1
        if cpu[:4] == b"PTEX":
            n = struct.unpack_from("<I", cpu, 0x10)[0]
            end = 0
            for t in range(n):
                tw, th, bpp, typ, goff = struct.unpack_from("<5I", cpu, 0x1c + 0x20 * t)
                r["ptex_textures"][PTEX_TYPE.get((bpp, typ), f"bpp{bpp}/type{typ}")] += 1
                end = max(end, goff + tw * th * bpp // 8)
            r["ptex_size_match"][str(end == len(gpu))] += 1
            if end != len(gpu):
                r.setdefault("ptex_size_mismatch", []).append((i.filename, end, len(gpu)))
    return r


def deep_sao(zf, infos):
    """Heuristic: a texture definition record is the 0x40 bytes before a '<name>.texture\\0'
    string whose third word is 0x40: {hash, 1, 0x40, w, h, depth, slfmt, mips, ...}."""
    rx = re.compile(rb"[\x20-\x7e]{3,}\.texture\x00")
    r = {"cpu_files": collections.Counter(), "versions": collections.Counter(),
         "texture_formats": collections.Counter(), "empty_gpu_sao": 0}
    for i in infos:
        n = i.filename
        if n.endswith(".gpu.sao") and i.file_size == 0:
            r["empty_gpu_sao"] += 1
        if not n.endswith("cpu.sao"):
            continue
        kind = "etc.cpu.sao" if n.endswith(".etc.cpu.sao") else "cpu.sao"
        d = zf.read(i)
        r["cpu_files"][kind] += 1
        r["versions"][struct.unpack_from("<I", d, 4)[0]] += 1
        for mm in rx.finditer(d):
            p = mm.start() - 0x40
            if p < 0:
                continue
            f = struct.unpack_from("<8I", d, p)
            if f[2] == 0x40:
                r["texture_formats"][f"{kind}: {f[6]} {SL_TEXFMT.get(f[6], '?')}"] += 1
    return r


def deep_pck(zf, infos):
    """Wwise AKPK v1: magic, hdr size, version, then sizes of lang map, bank LUT, stream LUT,
    externals LUT; LUT entries are {id, block, size, start_block, lang} (5 x u32)."""
    out = {}
    for i in infos:
        if not i.filename.endswith(".pck"):
            continue
        with zf.open(i) as f:
            hdr = f.read(0x20000)
        _, hsize, ver, lsz, bsz, ssz, esz = struct.unpack_from("<4s6I", hdr, 0)
        base = 28
        e = {"version": ver, "header": hsize}
        lut_off = {"banks": base + lsz, "streams": base + lsz + bsz}
        for nm, sz in (("banks", bsz), ("streams", ssz)):
            b = hdr[lut_off[nm]:lut_off[nm] + sz]
            cnt = struct.unpack_from("<I", b, 0)[0]
            ents = [struct.unpack_from("<5I", b, 4 + 20 * k) for k in range(cnt)]
            content = collections.Counter()
            with zf.open(i) as f2:
                cur = 0
                for fid, blk, fsz, start, lang in sorted(ents, key=lambda x: x[3] * x[1]):
                    pos = start * blk
                    if pos < cur:
                        continue
                    f2.read(pos - cur)
                    h = f2.read(64)
                    cur = pos + 64
                    content[describe_audio(h)] += 1
            e[nm] = {"count": cnt, "bytes": sum(x[2] for x in ents), "content": dict(content)}
        out[i.filename] = e
    return out


def describe_audio(h):
    if h[:4] == b"BKHD":
        return "BKHD soundbank"
    if h[:4] == b"RIFF":
        p = 12
        while p + 8 <= len(h):
            cid, cl = struct.unpack_from("<4sI", h, p)
            if cid == b"fmt ":
                tag, ch, hz = struct.unpack_from("<HHI", h, p + 8)
                return f"{WAVE_TAGS.get(tag, hex(tag))} {ch}ch {hz}Hz"
            p += 8 + cl
        return "RIFF (no fmt in first 64B)"
    return h[:4].hex()


def deep(path):
    zf = zipfile.ZipFile(path)
    infos = [i for i in zf.infolist() if not i.is_dir()]
    return {"stz": deep_stz(zf, infos), "sao": deep_sao(zf, infos), "pck": deep_pck(zf, infos)}


def print_deep(dr):
    s = dr["stz"]
    print(f"\n.stz: {s['files']} files; non-empty section layouts {dict(s['layouts'])}")
    print(f"  root chunk of section 3: {dict(s['root_chunks'])}")
    print(f"  PTEX textures: {dict(s['ptex_textures'])}; GPU size == sum(w*h*bpp/8): {dict(s['ptex_size_match'])}")
    for x in s.get("ptex_size_mismatch", []):
        print(f"  PTEX size mismatch: {x}")
    for x in s["stale_csize"]:
        print(f"  stale csize: {x['name']} game inflates {x['game_gets']} of {x['full']} (rest of file ok={x['full_ok']})")
    a = dr["sao"]
    print(f"\n.sao: cpu files {dict(a['cpu_files'])}, header word 1 {dict(a['versions'])}, empty .gpu.sao {a['empty_gpu_sao']}")
    for k, v in sorted(a["texture_formats"].items()):
        print(f"  texture records {k}: {v}")
    print("\n.pck (Wwise AKPK):")
    for n, e in dr["pck"].items():
        print(f"  {n} v{e['version']}")
        for nm in ("banks", "streams"):
            print(f"    {nm}: {e[nm]['count']} ({e[nm]['bytes']} B) {e[nm]['content']}")


def mb(n):
    return f"{n / 1048576:9.2f} MB"


def print_report(rep):
    print(f"file      {rep['path']}")
    print(f"size      {rep['size']} bytes ({mb(rep['size']).strip()})")
    print(f"magic     {rep['magic']}")
    print(f"plain zip {rep['is_zip']}")
    if not rep["is_zip"]:
        return
    print(f"entries   {rep['entries_total']} ({rep['files']} files, {rep['dirs']} dirs)")
    print(f"methods   {rep['methods']}  encrypted={rep['encrypted']}  zip64={rep['zip64']}")
    print(f"totals    uncompressed {mb(rep['uncompressed_total'])}, compressed {mb(rep['compressed_total'])}")
    print(f"comment   {rep['comment']!r}")
    print()
    print(f"{'extension':28} {'count':>6} {'uncompressed':>13} {'compressed':>13}  methods / content")
    for e, d in rep["by_ext"].items():
        print(f"{e:28} {d['count']:6} {mb(d['usize'])} {mb(d['csize'])}  {d['methods']} {d['magics']}")
    print()
    print("samples (first 16 bytes):")
    for e, s in rep["samples"].items():
        print(f"  {e:28} {s['head16']}  |{s['ascii']}|  {s['name']}")
    print()
    print("by directory (first 4 path components):")
    for k, d in rep["by_dir"].items():
        print(f"  {k:60} {d['count']:6} {mb(d['usize'])}")


def main(argv):
    path = DEFAULT_OBB
    out = None
    args = list(argv)
    if "--json" in args:
        k = args.index("--json")
        out = args[k + 1]
        del args[k:k + 2]
    if args:
        path = args[0]
    rep = survey(path)
    print_report(rep)
    if rep["is_zip"]:
        rep["deep"] = deep(path)
        print_deep(rep["deep"])
    if out:
        with open(out, "w") as f:
            json.dump(rep, f, indent=1, default=lambda o: dict(o) if isinstance(o, collections.Counter) else str(o))


if __name__ == "__main__":
    main(sys.argv[1:])
