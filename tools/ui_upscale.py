"""2x upscale of menu UI pages (owner, 2026-10-23: menu buttons and such; character portraits excluded, HD renders
come later). The menus draw their atlas art at ~1.9 screen pixels per texel on the owner's phones (canvas fit:
min(h / 768 + 0.1, w / 1024) on a 1024 x 768 canvas whose art is 1 texel per unit), so the art is magnified.
No larger art exists in the owner's files (Android felores only; iOS v1.7 pages have the same sizes; Vita UI is
smaller), so the pages are upscaled with Real-ESRGAN (realesr-animevideov3-x2, flat-art model; ncnn-vulkan macOS
release in out/thirdparty/realesrgan, owner-approved download) and re-encoded as ETC1 with tools/etc1enc.c.

A stz page pair is colour (ETC1) + mask (ETC1, alpha in the colour channels); both are upscaled separately. Image
records hold normalized UVs, so only the texture records (width, height, data offset) change. Results are cached
per page content in out/cache/ui_upscale/.

usage: python tools/ui_upscale.py preview <stz name> <page>    -> before/after PNGs of one page (job tmp dir)"""
import hashlib
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
import ui_tiles  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
ESRGAN = os.path.join(ROOT, 'out', 'thirdparty', 'realesrgan', 'realesrgan-ncnn-vulkan')
MODEL = 'realesr-animevideov3-x2'
ETC1ENC = os.path.join(ROOT, 'out', 'thirdparty', 'etc1enc')
CACHE = os.path.join(ROOT, 'out', 'cache', 'ui_upscale')
TMP = os.path.join(ROOT, 'out', 'tmp', 'ui_upscale')


def etc1_tool():
    if not os.path.exists(ETC1ENC) or os.path.getmtime(ETC1ENC) < os.path.getmtime(os.path.join(ROOT, 'tools', 'etc1enc.c')):
        os.makedirs(os.path.dirname(ETC1ENC), exist_ok=True)
        subprocess.run(['clang', '-O2', '-o', ETC1ENC, os.path.join(ROOT, 'tools', 'etc1enc.c')], check=True)
    return ETC1ENC


def etc1_decode(blocks, w, h):
    os.makedirs(TMP, exist_ok=True)
    a, b = os.path.join(TMP, 'd.etc1'), os.path.join(TMP, 'd.rgb')
    open(a, 'wb').write(blocks)
    subprocess.run([etc1_tool(), 'dec', a, b, str(w), str(h)], check=True)
    return open(b, 'rb').read()


def etc1_encode(rgb, w, h):
    os.makedirs(TMP, exist_ok=True)
    a, b = os.path.join(TMP, 'e.rgb'), os.path.join(TMP, 'e.etc1')
    open(a, 'wb').write(rgb)
    subprocess.run([etc1_tool(), 'enc', a, b, str(w), str(h)], check=True)
    return open(b, 'rb').read()


def png_read_rgb(path):
    """PNG -> (rgb bytes, w, h), through macOS sips (PNG -> BMP; rows sliced, fast)."""
    bmp = path + '.bmp'
    subprocess.run(['sips', '-s', 'format', 'bmp', path, '--out', bmp], check=True, capture_output=True)
    d = open(bmp, 'rb').read()
    off = struct.unpack_from('<I', d, 10)[0]
    w, h = struct.unpack_from('<ii', d, 18)
    bpp = struct.unpack_from('<H', d, 28)[0] // 8
    if bpp not in (3, 4):
        raise ValueError('BMP of %d bytes per pixel' % bpp)
    stride = (w * bpp + 3) & ~3
    rows = range(abs(h) - 1, -1, -1) if h > 0 else range(abs(h))
    out = bytearray()
    for r in rows:
        line = d[off + r * stride:off + r * stride + w * bpp]
        px = bytearray(w * 3)
        px[0::3], px[1::3], px[2::3] = line[2::bpp], line[1::bpp], line[0::bpp]  # BGR(A) -> RGB
        out += px
    return bytes(out), w, abs(h)


def upscale_rgb(rgb, w, h):
    """RGB bytes -> RGB bytes at 2w x 2h (Real-ESRGAN, cached by content)."""
    key = hashlib.sha1(rgb + struct.pack('<2I', w, h) + MODEL.encode()).hexdigest()[:20]
    cache = os.path.join(CACHE, key + '.rgb')
    if os.path.exists(cache):
        return open(cache, 'rb').read()
    os.makedirs(TMP, exist_ok=True)
    src, dst = os.path.join(TMP, 'in.png'), os.path.join(TMP, 'out.png')
    ui_tiles.write_png(src, rgb, w, h)
    subprocess.run([ESRGAN, '-i', src, '-o', dst, '-n', MODEL, '-s', '2', '-m', os.path.join(os.path.dirname(ESRGAN), 'models')],
                   check=True, capture_output=True)
    out, ow, oh = png_read_rgb(dst)
    if (ow, oh) != (2 * w, 2 * h):
        raise ValueError('upscaler returned %dx%d for %dx%d' % (ow, oh, w, h))
    os.makedirs(CACHE, exist_ok=True)
    open(cache, 'wb').write(out)
    return out


def upscale_page(gpu, t):
    """ETC1 page (texture record t) -> ETC1 blocks at twice the size (cached by content)."""
    _, w, h, bpp, typ, off, _, _ = t
    if typ != 2:
        raise ValueError('only ETC1 pages are upscaled (type %d)' % typ)
    blocks = bytes(gpu[off:off + w * h // 2])
    key = hashlib.sha1(blocks + struct.pack('<2I', w, h) + MODEL.encode() + b'etc1v1').hexdigest()[:20]
    cache = os.path.join(CACHE, key + '.etc1')
    if os.path.exists(cache):
        return open(cache, 'rb').read()
    big = upscale_rgb(etc1_decode(blocks, w, h), w, h)
    out = etc1_encode(big, 2 * w, 2 * h)
    os.makedirs(CACHE, exist_ok=True)
    open(cache, 'wb').write(out)
    return out


def _chunks(cpu):
    o, out = 0, {}
    while o + 16 <= len(cpu):
        size = struct.unpack_from('<I', cpu, o + 4)[0]
        if size == 0:
            break
        out[bytes(cpu[o:o + 4])] = (o, size, struct.unpack_from('<I', cpu, o + 8)[0])
        o += size
    return out


def upscale_stz(stz):
    """A stz whose image records (buttons, panels, pictures: normalized UVs) point at 2x copies of their pages.
    The copies (colour page + its mask, the next texture) are appended; the original pages stay for the fonts, whose
    glyph table (FONT chunk) addresses them in texels (scaling the pages in place broke all text, owner 2026-10-23).
    PTEX grows like ui_tiles.add_pages (texture entries appended, image records after them; nothing else moves:
    later chunks name textures by index). -> (stz, pages upscaled)."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu, gpu = s[3], s[5]
    tex, base, imgs = ui_tiles.ptex_images(cpu)
    ntex, nimg = len(tex), len(imgs)
    # the font sheets are image records too: the FONT chunk names them in its glyph records (9 words: sheet image
    # hash, x, y, w, h in texels of the sheet's page, (h << 16 | w), (flags << 16 | char code), spacing, 1). With the
    # sheet on a 2x page the glyph rectangle (words 1-4) is doubled; the packed size and spacing stay (on-screen
    # size). Remapping the sheets without that broke all text (owner 2026-10-23).
    chunks = _chunks(cpu)
    font_imgs = set()
    if b'FONT' in chunks:
        fo, fsize, fused = chunks[b'FONT']
        fw = struct.unpack_from('<%dI' % (fused // 4), cpu, fo + 16)
        font_imgs = {h for h, uv, ti in imgs if h in set(fw)}
    used_pages = sorted({ti for h, uv, ti in imgs})
    entries, remap = b'', {}
    for ti in used_pages:
        if ti + 1 >= ntex or tex[ti][4] != 2 or tex[ti + 1][4] != 2 or tex[ti][1:3] != tex[ti + 1][1:3]:
            continue  # not an ETC1 colour + mask pair: left as is
        remap[ti] = ntex + len(entries) // 32
        for t in (tex[ti], tex[ti + 1]):
            data = upscale_page(gpu, t)
            entries += struct.pack('<8I', t[0], 2 * t[1], 2 * t[2], t[3], t[4], len(gpu), t[6], t[7])
            gpu += data
    recs = []
    for k in range(nimg):
        r = bytearray(cpu[base + 56 * k:base + 56 * k + 56])
        ti = struct.unpack_from('<I', r, 36)[0]
        if ti in remap:
            struct.pack_into('<I', r, 36, remap[ti])
        recs.append(bytes(r))
    if font_imgs:  # glyph rectangles of sheets now on 2x pages
        sheet_page = {h: ti for h, uv, ti in imgs}
        glyphs = 0
        for k in range(len(fw) - 8):
            h = fw[k]
            if h in font_imgs and sheet_page[h] in remap and fw[k + 5] == (fw[k + 4] << 16 | fw[k + 3]) and fw[k + 3] < 0x10000:
                o = fo + 16 + 4 * k
                for j in (1, 2, 3, 4):
                    struct.pack_into('<I', cpu, o + 4 * j, 2 * fw[k + j])
                glyphs += 1
        if glyphs == 0:
            raise ValueError('font sheets found but no glyph records')
    ptex_size, used = struct.unpack_from('<2I', cpu, 4)
    rest = cpu[ptex_size:]
    body = bytearray(bytes(cpu[:base]) + entries + b''.join(recs) + bytes(cpu[base + 56 * nimg:0x10 + used]))
    used = len(body) - 0x10
    size = (0x10 + used + 0x3f) & ~0x3f
    body += bytes(size - len(body))
    struct.pack_into('<2I', body, 4, size, used)
    struct.pack_into('<2I', body, 0x10, ntex + len(entries) // 32, nimg)
    s[3] = body + rest
    s[5] = gpu
    return ui_tiles.stz_pack(s), len(remap)


def main(argv):
    if len(argv) == 4 and argv[1] == 'preview':
        import layout_learn
        z = layout_learn.obb()
        name, page = argv[2], int(argv[3])
        s = ui_tiles.stz_sections(z.read('data/common/data/ui/felores/%s/%s_EN.stz' % (name, name)))
        tex, base, imgs = ui_tiles.ptex_images(s[3])
        t = tex[page]
        _, w, h = t[0], t[1], t[2]
        before = etc1_decode(bytes(s[5][t[5]:t[5] + w * h // 2]), w, h)
        after = etc1_decode(upscale_page(s[5], t), 2 * w, 2 * h)
        out = os.environ.get('CLAUDE_JOB_DIR', ROOT) + '/tmp/'
        ui_tiles.write_png(out + 'up_before.png', before, w, h)
        ui_tiles.write_png(out + 'up_after.png', after, 2 * w, 2 * h)
        print('wrote', out + 'up_before.png', out + 'up_after.png')
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
