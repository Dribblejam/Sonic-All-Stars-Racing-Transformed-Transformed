"""PC models -> the Vita's model layout, so vita_convert.convert_model takes them (owner, 2026-11-02: the player's racer in PC
quality). Both builds write model version 34 with the same element encoding; the PC differs in:
- vertex stream records of 0x2c bytes (Vita 0x38) and declarations of 0x1c (Vita 0x24);
- up to 3 vertex streams per mesh (position | normal, tangent | colour, UV), where the Vita interleaves them;
- segment word 0 = 3 and word 1 a mesh id (Vita 0xff000201 and 3), three stream pointers at words 7-9;
- an index record of 11 words with the GPU offset at word 6 (Vita: 15, at word 7).
The vertex data is interleaved here, one stream per (declaration, streams) combination; the rest of the payload stays."""
import re
import struct

import vita_convert as vc

PC_STREAM, PC_DECL, VITA_STREAM, VITA_DECL = 0x2c, 0x1c, 0x38, 0x24
SEG_SIZE = 0x38
VITA_SEG0, VITA_SEG1 = 0xff000201, 3


def skin_words(weights, bones):
    """One vertex of the skinning table (segment +0x2c; read by skinning3_dmr): a word per bone, heaviest first: bone x 2 << 12 |
    weight / 4096, the first word's top 3 bits 4 for one bone, else bones - 1. Weights add up to 4095 (one bone: 4096)."""
    pairs = sorted(((w, b) for w, b in zip(weights, bones) if w > 0 and b >= 0), key=lambda t: -t[0])
    if len(pairs) == 1:
        return [4 << 29 | (pairs[0][1] * 2) << 12 | 4096]
    total = sum(w for w, _ in pairs)
    vals = [int(round(w / total * 4095)) for w, _ in pairs]
    vals[-1] = 4095 - sum(vals[:-1])
    out = [(b * 2) << 12 | v for (w, b), v in zip(pairs, vals)]
    out[0] |= (len(pairs) - 1) << 29
    return out


SKIN_HEAD = 0x60  # the Vita's block in front of a segment's skinning table: 11 words as the PC's, then zeros


SMOOTH_ON = False
SMOOTH_MAX_ANGLE = 40.0  # degrees (60 first; owner, 2026-12-08: "no overall its mushy, can we reduce the angle even more?")
SMOOTH_VEHICLE = re.compile(rb'(car|boat|plane)\.model$')


SMOOTH_TRIM_ANGLE = 40.0  # the white trim materials (owner, 2026-12-08: "try 1 on the white trim" - 80 deg, then "kart is starting to look
# mushy from the normals changes": back to 60, as the rest)
SMOOTH_TRIM = re.compile(r'white')


def smooth_normals(r, max_angle=SMOOTH_MAX_ANGLE, material_angle=None):
    """A PC model with its creases re-smoothed: at every position shared by several vertices (the model's skinned block, or one
    rigid stream), each vertex's normal becomes the average of the unit normals there within max_angle of its own - the artist's
    hard edges under that angle shade as one rounded surface, sharper corners stay (owner, 2026-12-08: the karts' trim and nose
    creases read hard next to the PC; "all karts are meant to flow smoothly with curves"). Float or half normals; returns
    (resource, vertices changed). material_angle(material index) -> an angle of its own for that material's segments, or None."""
    p = bytearray(r.payload)
    gpu = bytearray(r.gpu or b'')
    res = struct.unpack_from('<I', p, 12)[0]
    m = struct.unpack_from('<24I', p, res)
    nseg, segs_at, nvs, vs_at, ndecl, decl_at = m[9], m[10], m[18], m[19], m[20], m[21]
    fix = dict(r.fixups)
    stream = {}
    for k in range(nvs):
        o = vs_at + PC_STREAM * k
        w = struct.unpack_from('<11I', p, o)
        stream[o] = (w[3], w[4], w[6], fix.get(o + 24, 0x10) == 0)
    decl = {}
    for j in range(ndecl):
        o = decl_at + PC_DECL * j
        w = struct.unpack_from('<7I', p, o)
        decl[o] = [struct.unpack_from('<HHBBBB', p, w[4] + 8 * i) for i in range(w[3])]
    segs = [struct.unpack_from('<14I', p, segs_at + SEG_SIZE * k) for k in range(nseg)]
    seg_mat = {}  # the render commands (model word 11): 1 = RenderSegment {type, size, segment, lod, material}
    o = m[11]
    for _ in range(4096):
        t, size = struct.unpack_from('<HH', p, o)
        if t == 1:
            sg, _lod, mat = struct.unpack_from('<3H', p, o + 4)
            seg_mat.setdefault(sg, mat)
        if t == 2 or size == 0:
            break
        o += size
    verts = {}  # (buffer, normal at, format) -> (group, position)
    vang = {}   # ... -> its angle (the largest of its segments')
    for k, w in enumerate(segs):
        ang = max_angle
        if material_angle is not None and k in seg_mat:
            ang = material_angle(seg_mat[k]) or max_angle
        ptrs = w[7:10]
        el = {u: (stream[ptrs[s_]], o, t, c) for s_, o, t, c, u, i in decl.get(w[6], []) if i == 0 and s_ < 3 and ptrs[s_] in stream}
        if 0 not in el or 1 not in el:
            continue
        (pc_, pst, psrc, pcpu), po, pt, pcn = el[0]
        (nc_, nst, nsrc, ncpu), no, nt, ncn = el[1]
        if pt != vc.FLOAT_TYPE or nt not in (vc.FLOAT_TYPE, vc.HALF_TYPE) or pcn < 3 or ncn < 3:
            continue  # (the rigid car bodies: half normals, x 4)
        skinned = pcpu and w[11] != 0
        if skinned:
            first, count = w[2], struct.unpack_from('<11I', p, w[5])[9]
            rng = range(first, first + count)
        else:
            rng = range(pc_)
        group = 'skin' if skinned else psrc
        pb, nb = (p if pcpu else gpu), (p if ncpu else gpu)
        for v in rng:
            pos = struct.unpack_from('<3f', pb, psrc + pst * v + po)
            key = (ncpu, nsrc + nst * v + no, '<3f' if nt == vc.FLOAT_TYPE else '<3e')
            verts[key] = (group, tuple(round(x, 4) for x in pos))
            vang[key] = max(vang.get(key, 0.0), ang)
    if not verts:
        return r, 0
    import math
    unit = {}
    at = {}
    for key, (g, pos) in verts.items():
        buf = p if key[0] else gpu
        n = struct.unpack_from(key[2], buf, key[1])
        l = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if l < 1e-8:
            continue
        unit[key] = (n[0] / l, n[1] / l, n[2] / l)
        at.setdefault((g, pos), []).append(key)
    changed = 0
    new = {}
    for keys in at.values():
        if len(keys) < 2:
            continue
        for a in keys:
            na = unit[a]
            cosm = math.cos(math.radians(vang[a]))
            sx = sy = sz = 0.0
            for b in keys:
                nb_ = unit[b]
                if na[0] * nb_[0] + na[1] * nb_[1] + na[2] * nb_[2] >= cosm:
                    sx += nb_[0]; sy += nb_[1]; sz += nb_[2]
            l = math.sqrt(sx * sx + sy * sy + sz * sz)
            if l > 1e-8:
                v = (sx / l, sy / l, sz / l)
                if abs(v[0] - na[0]) + abs(v[1] - na[1]) + abs(v[2] - na[2]) > 1e-4:
                    new[a] = v
    for key, v in new.items():
        struct.pack_into(key[2], p if key[0] else gpu, key[1], *v)
        changed += 1
    return vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), bytes(gpu)), changed


def pc_to_vita(r, pos_as_uv1=False):
    """A PC model in the Vita's layout. Per segment: a rigid one (GPU streams, as the vehicles) gets one interleaved GPU stream
    per (declaration, streams) combination; a CPU-skinned one (one block of position / normal / UV floats shared by the
    model's skinned segments, weights and bones as vec4s) gets, as the Vita's, a CPU stream of half position + normal, a GPU
    stream of half UVs and the packed skinning table. Most racer bodies and some vehicles mix both (NiGHTS' car: 40 segments)."""
    p = bytearray(r.payload)
    res = struct.unpack_from('<I', p, 12)[0]
    m = struct.unpack_from('<24I', p, res)
    nseg, segs_at, nvs, vs_at, ndecl, decl_at = m[9], m[10], m[18], m[19], m[20], m[21]
    fix = dict(r.fixups)
    stream = {}  # record offset -> (count, stride, data offset, CPU?)
    for k in range(nvs):
        o = vs_at + PC_STREAM * k
        w = struct.unpack_from('<11I', p, o)
        stream[o] = (w[3], w[4], w[6], fix.get(o + 24, 0x10) == 0)
    drop = set(range(vs_at, vs_at + PC_STREAM * nvs, 4)) | set(range(decl_at, decl_at + PC_DECL * ndecl, 4))
    decl = {}
    for j in range(ndecl):
        o = decl_at + PC_DECL * j
        w = struct.unpack_from('<7I', p, o)
        decl[o] = [struct.unpack_from('<HHBBBB', p, w[4] + 8 * i) for i in range(w[3])]
        drop |= set(range(w[4], w[4] + 8 * w[3], 4))
    segs = [struct.unpack_from('<14I', p, segs_at + SEG_SIZE * k) for k in range(nseg)]
    # skinned: CPU vertices with a weights table (word 11); CPU vertices without one are rigid (Pudding's, Ulala's transform)
    skinned = [stream[w[7]][3] and w[11] != 0 for w in segs]
    gpu = bytearray(r.gpu)
    extra, new_fix = bytearray(), []
    base = (len(p) + 15) & ~15
    place = lambda: base + len(extra)
    decls, streams = [], []  # new records: decls (elements at, count); streams (count, stride, data, GPU?)
    seg_decl, seg_streams, seg_skin = {}, {}, {}
    # rigid segments: one interleaved GPU stream per (declaration, streams, position copied as UV set 1)
    groups = {}
    # (pos_as_uv1: True = every rigid segment; a set of material hashes = only the segments drawn with those - a bake whose other
    # shaders read a_texcoord1 for their own use, Skies of Arcadia's environment, 2026-12-21)
    seg_mats = [struct.unpack_from('<I', p, o)[0] for o, i in sorted(r.fixups) if i >> 4 == vc.MATERIAL_TYPE]
    wants_uv1 = lambda w: pos_as_uv1 is True or bool(pos_as_uv1) and w[1] < len(seg_mats) and seg_mats[w[1]] in pos_as_uv1
    for k, w in enumerate(segs):
        if skinned[k]:
            continue
        key = (w[6],) + tuple(w[7:10]) + (wants_uv1(w),)
        if key not in groups:
            els, ptrs = list(decl[key[0]]), key[1:4]
            # (pos_as_uv1: the position again as UV set 1 where the mesh has none - the mobile sway-foliage shaders are the
            # face-camera form and take the vertex's position from a_texcoord1, a_position x 1e-5; owner 2026-11-20, the PC's
            # Ocean View plants collapsed onto their origins: drawn, never seen, their shadows (a_position) right)
            if key[4] and not any(u == 3 and i == 1 for s_, o, t, c, u, i in els):
                pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
                if pe is not None:
                    els.append((pe[0], pe[1], pe[2], pe[3], 3, 1))
            srcs = {s_: stream[ptrs[s_]] for s_, *_ in els}
            counts = {v[0] for v in srcs.values()}
            if len(counts) != 1:
                raise ValueError('PC model: streams of different lengths %s' % counts)
            count = counts.pop()
            out, off = [], 0
            for s_, o, t, c, u, i in els:
                n = vc.TYPE_SIZE[t] * c
                out.append((s_, o, t, c, u, i, off, n))
                off += n
            goff = len(gpu)
            for v in range(count):
                for s_, o, t, c, u, i, _, n in out:
                    cnt, st, src, cpu = srcs[s_]
                    data = r.payload if cpu else r.gpu
                    gpu += data[src + v * st + o:src + v * st + o + n]
            at = place()
            for s_, o, t, c, u, i, off2, n in out:
                extra += struct.pack('<HHBBBB', 0, off2, t, c, u, i)
            extra += bytes(-len(extra) % 16)
            decls.append((at, len(out)))
            streams.append((count, off, goff, True))
            groups[key] = (len(decls) - 1, len(streams) - 1)
        seg_decl[k], si = groups[key]
        seg_streams[k] = (si, None)
    # skinned segments: the Vita's fixed declaration (half position, normal | half UV)
    if any(skinned):
        e_at = place()
        for off, u, c, st in ((0, 0, 4, 0), (8, 1, 4, 0), (0, 3, 2, 1)):
            extra += struct.pack('<HHBBBB', st, off, vc.HALF_TYPE, c, u, 0)
        extra += bytes(-len(extra) % 16)
        decls.append((e_at, 3))
        skin_decl = len(decls) - 1
    half = lambda v: struct.pack('<4e', *[max(-65000.0, min(65000.0, x)) for x in v])
    for k, w in enumerate(segs):
        if not skinned[k]:
            continue
        # elements by usage (0 position, 1 normal, 3 UV), as the declaration places them: the menu body's normals carry
        # tangents (stride 32); MeeMee's eye mesh keeps a colour ahead of its UVs in one stream (UVs read from the colour
        # bytes lost her eyes, 2026-11-02); one menu mesh has no UVs
        ptrs = w[7:10]
        el = {u: (stream[ptrs[s_]], o, t, c) for s_, o, t, c, u, i in decl[w[6]] if i == 0 and ptrs[s_] in stream}
        if 0 not in el:
            raise ValueError('PC skinned segment without positions')
        head = struct.unpack_from('<11I', p, w[5])
        first, count = w[2], head[9]
        skin = bytearray()
        for v in range(count):
            words = skin_words(struct.unpack_from('<4f', p, w[11] + 16 * v), struct.unpack_from('<4i', p, w[12] + 16 * v))
            skin += struct.pack('<%dI' % len(words), *words)
        at = place()
        extra += struct.pack('<11I', *head) + bytes(SKIN_HEAD - 44) + skin + bytes(4)  # a zero word ends the table: skinning3_dmr has no count
        extra += bytes(-len(extra) % 16)
        seg_skin[k] = (at, at + SKIN_HEAD, w[13])
        cpu_at = place()
        def vec4(u, v):
            (cnt, st, src, _cpu), o, t, c = el[u]
            if t != vc.FLOAT_TYPE:
                raise ValueError('PC skinned %s of type %d' % ('position' if u == 0 else 'normal', t))
            x = struct.unpack_from('<%df' % c, p, src + st * v + o)
            return x + (0.0,) * (4 - c)
        up = (0.0, 1.0, 0.0, 0.0)  # no normals (NiGHTS' Nightopian, Reala's vehicles: unlit parts): straight up
        for v in range(first, first + count):
            extra += half(vec4(0, v)) + half(vec4(1, v) if 1 in el else up)
        extra += bytes(-len(extra) % 16)
        goff = len(gpu)
        if 3 in el:
            (cnt, st, src, _cpu), o, t, c = el[3]
            if (t, c) != (vc.HALF_TYPE, 2):
                raise ValueError('PC skinned UVs of type %d x %d' % (t, c))
            gpu += b''.join(p[src + st * v + o:src + st * v + o + 4] for v in range(first, first + count))
        else:
            gpu += bytes(count * 4)
        streams.append((count, 16, cpu_at, False))
        streams.append((count, 4, goff, True))
        seg_decl[k] = skin_decl
        seg_streams[k] = (len(streams) - 2, len(streams) - 1)
    d_at = place()
    for at, n in decls:
        o = place()
        extra += struct.pack('<9I', 0, 0, 1, n, at, o, 0, 0, 0)
        new_fix += [(o + 16, 0), (o + 20, 0)]
    extra += bytes(-len(extra) % 16)
    s_at = place()
    for count, stride, data, is_gpu in streams:
        o = place()
        extra += struct.pack('<14I', 0, 0, 1, count, stride, o, 0, data, 9, count * stride, 0, 0x3000000, count, 0)
        new_fix += [(o + 20, 0), (o + 28, 0x10 if is_gpu else 0)]
    extra += bytes(-len(extra) % 16)
    i_at = {}
    for ip in (m[22], m[23]):
        if not ip:
            continue
        w = struct.unpack_from('<11I', p, ip)
        o = place()
        extra += struct.pack('<15I', 0, 0, 1, w[3], w[4], o, 0, w[6], 9, w[3] * w[4], 0, 0, w[3], 0, 0)
        new_fix += [(o + 20, 0), (o + 28, 0x10)]
        i_at[ip] = o
        drop |= set(range(ip, ip + 44, 4))
    for k, w in enumerate(segs):
        o = segs_at + SEG_SIZE * k
        a_, b_ = seg_streams[k]
        struct.pack_into('<I', p, o + 40, i_at[w[10]])
        struct.pack_into('<4I', p, o + 24, d_at + VITA_DECL * seg_decl[k], s_at + VITA_STREAM * a_,
                         0 if b_ is None else s_at + VITA_STREAM * b_, 0)
        # these pointers are ours: their fixups too (a PC segment without a normal stream has none at +32; Reala's car
        # then lost its UV stream's link, 'vertex stream 18 has no declaration', 2026-11-02)
        drop |= {o + 24, o + 28, o + 32, o + 36}
        new_fix += [(o + 24, 0), (o + 28, 0)] + ([] if b_ is None else [(o + 32, 0)])
        if skinned[k]:
            at, skin, more = seg_skin[k]
            struct.pack_into('<3I', p, o, 0xff010201, VITA_SEG1, 0)
            struct.pack_into('<I', p, o + 20, at)
            struct.pack_into('<3I', p, o + 44, skin, more, 0)
            drop |= {o + 20, o + 44, o + 48, o + 52}
            new_fix += [(o + 20, 0), (o + 44, 0)] + ([(o + 48, 0)] if more else [])
        else:
            struct.pack_into('<2I', p, o, VITA_SEG0, VITA_SEG1)
    # the render commands: the PC's dynamic streams are two (position, normal; 13: word 0x20002), the Vita's one (0x30001), which
    # moves the bind matrices' tag (11, word 2) from work + 0x18 to work + 0x14; the table's first entry is the position stream's
    o = m[11]
    while True:
        t, size = struct.unpack_from('<HH', p, o)
        if t == 2 or size == 0:
            break
        if t == 13:
            struct.pack_into('<I', p, o + 4, 0x00030001)
        elif t == 11:
            struct.pack_into('<I', p, o + 8, struct.unpack_from('<I', p, o + 8)[0] - 4)
        o += size
    struct.pack_into('<I', p, res + 18 * 4, len(streams))
    struct.pack_into('<I', p, res + 19 * 4, s_at)
    struct.pack_into('<I', p, res + 20 * 4, len(decls))
    struct.pack_into('<I', p, res + 21 * 4, d_at)
    for w, ip in ((22, m[22]), (23, m[23])):
        if ip:
            struct.pack_into('<I', p, res + w * 4, i_at[ip])
    p += bytes(base - len(p)) + extra
    fixups = [(o, i) for o, i in r.fixups if o not in drop] + new_fix
    return vc.Resource(r.type, r.version, r.header, bytes(p), fixups, bytes(gpu))


# ---- a racer scene with PC vehicles ---------------------------------------------------------------------------------
TEXTURE_FIXUP = 0xc82d1d62  # material -> texture
DDS_FOURCC = {b'DXT1': (4, 8), b'DXT3': (5, 16), b'DXT5': (6, 16)}  # engine format, bytes per 4x4 block


def _members(desc, entry):
    """{name hash: (offset, components)} of a cbuffer in a cbdesc: an entry (+0 -> records of 0x20 bytes, +0x10 count) from
    the offset a material's cbuffer holds; a record: +8 name hash, +0xc offset, +0x10 components << 16 | array stride."""
    p = desc.payload
    base, count = struct.unpack_from('<I', p, entry)[0], struct.unpack_from('<I', p, entry + 16)[0] & 0xffff
    out = {}
    for k in range(count):
        h, off, c = struct.unpack_from('<3I', p, base + 8 + 0x20 * k)
        out[h] = (off, c >> 16)
    return out




# gReflectionFactor.x on the PC racers: the PC adds cube x factor in linear light (its textures decoded from sRGB), the mobile
# shaders add it to gamma-space colours with the cube's stored values - where the reflection dominates, cube_lin x f displays as
# cube x f^(1/2.2). Raw, Sonic's white trim (sonicwhite, 50 on city_ref2, a dark skyline: grey sky, black ground) was 50 x the
# stored sky, a hard white / nothing line along every edge (owner, 2026-12-08: "the edges are clearly hard vs soft" next to a 4K PC
# capture; LIGHT DEBUG 25 / 26 showed the reflection draws them). Racers only (upgrade_scene(refl_gamma=True)).
REFLECTION_FACTOR = vc.fnv1('gReflectionFactor')
REFL_GAMMA = False

# gDiffuseColour: the untextured PC racer parts' colour, in linear light (the PC lights and blends linearly): drawn as is by
# the mobile shaders, Tails' fur (1, 0.37, 0) came out orange and Amy's quills (0.95, 0.27, 0.70) dark magenta (owner,
# 2026-11-02); ^(1 / 2.2): (1, 0.64, 0) and (0.98, 0.56, 0.85)
DIFFUSE_COLOUR = vc.fnv1('gDiffuseColour')


def fresnel_from_gparams(vp, vcb, pc_descs, tdata, t_words, t_deps):
    """(offset, values) for the template cbuffer's gFresnelParams from the PC material's gParams in any of its cbuffers
    (blinn_fresnellitsphere_unlit: power, bias, added x z, into the lit colour x w -> mobile power, bias, z, w / z), or None."""
    gp, gf = vc.fnv1('gParams'), vc.fnv1('gFresnelParams')
    t_desc = next((d for d in t_deps if d.type == vc.CBDESC_TYPE and d.name_hash == t_words[3][2]), None)
    if t_desc is None:
        return None
    dst = _members(t_desc, t_words[4])
    if gf not in dst or dst[gf][1] < 4 or dst[gf][0] + 16 > len(tdata):
        return None
    # (only where the PC material has no gFresnelParams of its own - 2026-12-04, owner: the blue floor room's submarine "lost its yellow
    # coloring": the dome glass in front of it (blurryglass_dnser, gFresnelParams 50 1 0.03 and a gParams) got gParams in place of its
    # own and turned near opaque blue; the same for central_tube_glass and gridhologram)
    for b, w, d in vcb.values():
        if d is not None and w[3][2] in pc_descs and gf in _members(pc_descs[w[3][2]], w[4]):
            return None
    for b, w, d in vcb.values():
        if d is None or w[3][2] not in pc_descs:
            continue
        src = _members(pc_descs[w[3][2]], w[4])
        if gp in src and src[gp][1] >= 4 and d + src[gp][0] + 16 <= len(vp.p):
            x, y, z, ww = struct.unpack_from('<4f', vp.p, d + src[gp][0])
            return dst[gf][0], (x, y, z, ww / z if z > 1e-6 else 0.0)
    return None


def unlit_from_gparams(vp, vcb, pc_descs, t_words, t_deps):
    """(offset of the template's gRefractionParams, the PC material's gUnlitMul) where the PC keeps it beside gParams, or None
    (blinn_fresnellitsphere_unlit: the lamps of Graffiti City's vehicles, 80 25 10 - owner, 2026-12-23). The mobile shader has no such
    constant; it reads gRefractionParams.z only, so the colour goes in x, y, w (gles_host '[litsphere]', saart_lsk 2)."""
    t_desc = next((d for d in t_deps if d.type == vc.CBDESC_TYPE and d.name_hash == t_words[3][2]), None)
    dst = _members(t_desc, t_words[4]) if t_desc is not None else {}
    gr, gu = vc.fnv1('gRefractionParams'), vc.fnv1('gUnlitMul')
    if gr not in dst or dst[gr][1] < 4:
        return None
    for b, w, d in vcb.values():
        if d is None or w[3][2] not in pc_descs:
            continue
        src = _members(pc_descs[w[3][2]], w[4])
        if vc.fnv1('gParams') in src and gu in src and d + src[gu][0] + 12 <= len(vp.p):
            return dst[gr][0], struct.unpack_from('<3f', vp.p, d + src[gu][0])
    return None


REMAP_NO_DESC = []


def remap_cbuffer(data, pc_words, pc_descs, tdata, t_words, t_deps):
    """The Android layout of a PC material's constants. The PC starts every constant on 16 bytes, the Vita and Android pack
    them, so the same material's values sit in other places (owner, 2026-11-02: PC paint matte: gReflectionFactor read
    from padding). Constants the PC lacks keep the template's value. words: the cbuffer records; [3] the cbdesc, [4] the entry."""
    t_desc = next((d for d in t_deps if d.type == vc.CBDESC_TYPE and d.name_hash == t_words[3][2]), None)
    if t_desc is None or pc_words[3][2] not in pc_descs:
        # (a template cbuffer without its description among the shader's resources: its defaults kept - 2026-12-04, the remaining PC
        # set pieces of Burning Rangers stopped the build here)
        REMAP_NO_DESC.append('%08x' % t_words[3][2])
        return bytearray(tdata)
    src, dst = _members(pc_descs[pc_words[3][2]], pc_words[4]), _members(t_desc, t_words[4])
    raw = bytearray(tdata)
    # the PC lit-sphere materials' gParams (blinn_fresnellitsphere_unlit: Fresnel power, bias, reflection added x z, into the lit colour
    # x w) as the mobile shader's gFresnelParams (power, bias, z, w / z) - its formula adds LS x f x z and puts it into the albedo
    # x w, so these give the PC's (owner, 2026-12-04: Burning Rangers' central column panels "go black at certain angles": the
    # template's 30, 0.1, 1.2, 0 made them all reflection)
    gp, gf = vc.fnv1('gParams'), vc.fnv1('gFresnelParams')
    if gp in src and gf in dst and gf not in src:
        so, sc = src[gp]
        o, c = dst[gf]
        if sc >= 4 and c >= 4 and o + 16 <= len(raw) and so + 16 <= len(data):
            x, y, z, w = struct.unpack_from('<4f', data, so)
            struct.pack_into('<4f', raw, o, x, y, z, w / z if z > 1e-6 else 0.0)
    for h, (o, c) in dst.items():
        if h in src:
            so, sc = src[h]
            n = 4 * min(c, sc)
            if o + n <= len(raw):
                raw[o:o + n] = data[so:so + n]
                if h == DIFFUSE_COLOUR and n >= 12:  # linear on the PC, display values on mobile
                    struct.pack_into('<3f', raw, o, *(max(x, 0.0) ** (1 / 2.2) for x in struct.unpack_from('<3f', raw, o)))
                if h == REFLECTION_FACTOR and REFL_GAMMA and n >= 4:
                    struct.pack_into('<f', raw, o, max(struct.unpack_from('<f', raw, o)[0], 0.0) ** (1 / 2.2))
    return raw


def pc_texture(r):
    """A PC texture (its GPU data is a whole .dds) as the Android resource: mips with the exporter's guards."""
    d = r.gpu
    if d[:4] != b'DDS ':
        raise ValueError('PC texture %08x is not a .dds' % r.name_hash)
    h, w = struct.unpack_from('<2I', d, 12)
    mips = max(struct.unpack_from('<I', d, 28)[0], 1)
    fourcc = d[84:88]
    half = fourcc == b'q\0\0\0'  # A16B16G16R16F (Samba Studios' sky_diff, referenced by a PC track model - 2026-12-17): the engine's half-float BGRA
    if half:
        fmt, block = vc.HALF_FLOAT_FORMAT, None
    elif struct.unpack_from('<I', d, 80)[0] & 4:
        fmt, block = DDS_FOURCC[fourcc]
    elif struct.unpack_from('<I', d, 88)[0] == 32:
        fmt, block = 1, None
    else:
        raise ValueError('PC texture %08x: pixel format not handled' % r.name_hash)
    to_bgra = fmt == 4 and vc.dxt1_has_alpha(d[128:128 + ((w + 3) // 4) * ((h + 3) // 4) * 8])
    pos, gpu = 128, bytearray()
    for m in range(mips):
        lw, lh = max(w >> m, 1), max(h >> m, 1)
        n = ((lw + 3) // 4) * ((lh + 3) // 4) * block if block else lw * lh * (8 if half else 4)
        lvl = d[pos:pos + n]
        pos += n
        if half:  # RGBA -> BGRA, 2 bytes a channel
            b = bytearray(lvl)
            for c0, c2 in ((0, 4), (1, 5)):
                b[c0::8], b[c2::8] = lvl[c2::8], lvl[c0::8]
            lvl = bytes(b)
        if to_bgra:  # GL's DXT1 here has no alpha: as vita_convert.convert_texture
            bw, bh = ((lw + 3) // 4) * 4, ((lh + 3) // 4) * 4
            px = bytearray(vc.decode_dxt(lvl, lw, lh, 0x85))
            px[0::4], px[2::4] = px[2::4], px[0::4]
            lvl = bytes(px)
        gpu += lvl + vc.guard(len(lvl))
    w32 = struct.unpack_from('<2I', r.payload, 0)
    name = r.payload[w32[1]:r.payload.index(b'\0', w32[1])]
    out = bytearray(0x40)
    struct.pack_into('<16I', out, 0, r.name_hash, 1, 0x40, w, h, 1, 1 if to_bgra else fmt, mips, 0, 0, 0xb4000017, 0, 0, 0, len(gpu), 0)
    out += name + b'\0'
    return vc.Resource(vc.TEXTURE_TYPE, vc.ANDROID_VERSION, r.header, bytes(out), [(0x8, 0), (0x24, 0), (0x34, 0x10)], bytes(gpu))


def skeleton_attributes(sk):
    """[(owner node, attribute name, occurrence)] of a skeleton's animated attributes (header word 16 = count; word 6 -> owner
    name pointers, word 7 -> attribute name pointers), e.g. ('SE_ENTITY_Sonic_Meshes', 'CullSphereX', 0)."""
    p = sk.payload
    h = struct.unpack_from('<24I', p, 0)
    cs = lambda o: p[o:p.index(b'\0', o)]
    seen, out = {}, []
    for i in range(h[16]):
        key = (cs(struct.unpack_from('<I', p, h[6] + 4 * i)[0]), cs(struct.unpack_from('<I', p, h[7] + 4 * i)[0]))
        out.append(key + (seen.get(key, 0),))
        seen[key] = seen.get(key, 0) + 1
    return out


def remap_attributes(t, pc_skel, vita_skel, report, aliases=None, show_unmatched=False):
    """A PC model's attribute indices onto the Vita skeleton's array (the animations stay the Vita's), by owner, name and
    occurrence: the cull sphere (model word 14; SlModel::UpdateAnimData), morph weights (segment morph blocks) and the
    visibility tests (render command 10, +6). Sonic's PC body has 18 attributes to the Vita's 14 (a second face mesh with its
    own four weights): its cull sphere index read past the array's end, culling the body every other frame (owner's flicker,
    2026-11-02). A repeated attribute the Vita has once maps to that one (the second face mesh shares the first's weights); a
    renamed weight to the same index if the Vita's there is a weight too; one the Vita lacks: the part hidden (visibility:
    render command 10's mask +0xc = 0, CmdTestVisibilityNoSphere 0x6d03a8), no cull sphere, no morph on that segment
    (weights), reported. aliases: {(PC owner, attribute): the target skeleton's owner} for attributes renamed between the builds (Ryo over
    mobile's own skeleton: LOCATOR_Ground = SE_LOCATOR_Ground ...)."""
    src, dst = skeleton_attributes(pc_skel), skeleton_attributes(vita_skel)
    where = {a: i for i, a in enumerate(dst)}
    def to(i, missing):
        if not 0 <= i < len(src):
            return i
        o, n, k = src[i]
        j = where.get((o, n, k), where.get((o, n, 0)))
        if j is None and aliases and (o, n) in aliases:  # (only where the target lacks the PC's own name)
            a = aliases[(o, n)]
            if a is None:  # (None: drawn without the test - mobile's own part has none)
                report['PC attributes dropped by alias (drawn always): %s %s' % (o.decode(), n.decode())] += 1
                return -1
            j = where.get((a, n, k), where.get((a, n, 0)))
            if j is not None:
                report['PC attributes matched by alias: %s %s -> %s' % (o.decode(), n.decode(), a.decode())] += 1
        if j is None and i < len(dst) and dst[i][1] == n == b'weight':  # a renamed shape (menu Sonic: Head_Surprise_MainShape)
            report['PC attributes matched by position: %s' % n.decode()] += 1
            j = i
        if j is None:
            report['*** PC attribute not on the Vita skeleton: %s %s' % (o.decode(), n.decode())] += 1
            return missing
        return j
    q = bytearray(t.payload)
    rb = struct.unpack_from('<I', q, 12)[0]
    struct.pack_into('<I', q, rb + 7 * 4, len(dst))
    for w in (14, 15):
        x = struct.unpack_from('<I', q, rb + w * 4)[0]
        if x != 0xffffffff:
            struct.pack_into('<I', q, rb + w * 4, to(x, 0xffffffff))
    nseg, segs_at, cmds = struct.unpack_from('<3I', q, rb + 9 * 4)
    unmorphed = set()
    for j in range(nseg):
        more = struct.unpack_from('<I', q, segs_at + SEG_SIZE * j + 48)[0]
        if more:
            n = struct.unpack_from('<I', q, more)[0]
            ws = [to(x, None) for x in struct.unpack_from('<%dI' % n, q, more + 8)]
            if None in ws:  # shapes the Vita's animations never drive (Ralph's, Reala's, Tails' faces): the neutral mesh
                struct.pack_into('<I', q, segs_at + SEG_SIZE * j + 48, 0)
                unmorphed.add(segs_at + SEG_SIZE * j + 48)
                report['PC segments without their morph (shapes not on the Vita skeleton)'] += 1
            else:
                struct.pack_into('<%dI' % n, q, more + 8, *ws)
    o = cmds
    while True:
        c, size = struct.unpack_from('<HH', q, o)
        if c == 2 or size == 0:
            break
        if c == 10:
            x = struct.unpack_from('<H', q, o + 6)[0]
            if x != 0xffff:
                y = to(x, None)
                if y == -1 or (y is None and show_unmatched):  # (an alias of None, or a target skeleton with no visibility
                    # attributes at all - Ryo's menu scene: drawn without the test, the mask kept)
                    struct.pack_into('<H', q, o + 6, 0xffff)
                    report['PC parts drawn without their visibility attribute'] += 1
                elif y is None:  # a part the Vita lacks: hidden, as on the Vita (Tails' LOD1 eyelids drawn over his eyes
                    # half closed, owner 2026-11-02): no attribute test, and a mask (+0xc, against the instance's) of 0
                    struct.pack_into('<H', q, o + 6, 0xffff)
                    struct.pack_into('<I', q, o + 12, 0)
                    report['PC parts hidden (no visibility on the Vita skeleton)'] += 1
                else:
                    struct.pack_into('<H', q, o + 6, y)
        elif c == 0 and any(nm in bytes(t.payload) for nm in CMD0_BONE_MODELS):
            # CmdTestVisibility (0x6c09f4) fails a piece at once when the attribute [cmd+8] is <= 0.5 - its index was the PC skeleton's
            # (owner, 2026-12-13, Dragon Canyon's bridge: rails / road pieces "flickering", one "inside the cave"; [bridgeinput]: the value
            # 0 / 1 on alternate frames at indices 70-83 - the Vita skeleton has 62 attributes, so the PC's 66-105 read past the array, as
            # Sonic's cull sphere did in 2026-11). Now by name onto the Vita's array; a PC-only attribute: an intact piece (breakroad,
            # Trimbreak, Scaffold, Underneath - no Vita animation drives it) drawn without the attribute test, the debris (brokenrdB:
            # shown only once the PC's own break animation runs) hidden (mask +0x10 = 0)
            x = struct.unpack_from('<I', q, o + 8)[0]
            if x != 0xffffffff:
                y = to(x, None)
                if y is None:
                    owner = src[x][0] if 0 <= x < len(src) else b''
                    struct.pack_into('<I', q, o + 8, 0xffffffff)
                    # (DragonRampDestroy4.visibility: on in scaffold_idle, off from frame 0 of scaffold_smash02 - the lap-3 collapse's first frame;
                    # Root (off from 126) left them standing while the rest fell - owner, 2026-12-15: "the texture disappeared as i pulled away but
                    # it still lingered incorrectly", [bridgebreak]. scaffold_smash also turns it off but has no trigger (only Trigger_ScaffoldSmash02))
                    root = where.get((b'DragonRampDestroy4', b'visibility', 0), where.get((b'Root', b'visibility', 0)))
                    if owner.startswith(b'brokenrd'):
                        struct.pack_into('<I', q, o + 16, 0)
                        report['PC bridge debris hidden (no visibility attribute on the Vita skeleton)'] += 1
                    elif root is not None and re.match(rb'(breakroad|Trimbreak|Scaffold|Underneath)', owner):
                        # (the Vita skeleton's Root.visibility: on in scaffold_idle / scaffold_smash, off from frame 126 of scaffold_smash02 - the
                        # lap-3 collapse (decoded, scratchpad vischeck.py). Owner, 2026-12-14, recording 20-01-46: "the bridge breaks but the road
                        # texture 'connecting' the bridge remains" - these PC-only intact pieces, drawn always, stayed up under the boats)
                        struct.pack_into('<I', q, o + 8, root)
                        report['PC-only intact bridge pieces on the Vita DragonRampDestroy4 visibility (gone at the lap-3 collapse)'] += 1
                    else:
                        report['PC pieces drawn without a visibility attribute (none on the Vita skeleton)'] += 1
                elif y == -1:
                    struct.pack_into('<I', q, o + 8, 0xffffffff)
                else:
                    struct.pack_into('<I', q, o + 8, y)
                    report['PC piece visibility attributes remapped (render command 0)'] += 1
        o += size
    if src != dst:
        report['racer models with attributes remapped to the Vita skeleton'] += 1
    return vc.Resource(t.type, t.version, t.header, bytes(q), [f for f in t.fixups if f[0] not in unmorphed], t.gpu)



def bone_names(sk):
    p = sk.payload
    at, n = struct.unpack_from('<I', p, 16)[0], struct.unpack_from('<I', p, 0x3c)[0]
    return [p[o:p.index(b'\0', o)] for o in struct.unpack_from('<%dI' % n, p, at)]


# Models whose rigid pieces (render command 0) are remapped onto the target skeleton by bone name (saartplus_build PC_BONE_BAKE fills it)
CMD0_BONE_MODELS = set()


def remap_bones(src, pc_skel, skel, aliases=None):
    """A PC model whose skeleton's bone order differs from the one staying (the puffer: mobile has PUFFER_SKINNED at index 1):
    the bone list of CmdCalcBindMatrices (u16 bone indices, block-relative; the skinning tables index this list) and the bone
    a rigid part follows (CmdTestVisibilityNoSphere +4; owner, 2026-11-03: the blowfish's eyes and mouth off its body), by name."""
    a, b = bone_names(pc_skel), bone_names(skel)
    if aliases:  # (name, b'bone'): a bone renamed between the builds, where the target lacks the PC's own name (Ryo's
        # LOCATOR_SteeringWheel = mobile's SE_LOCATOR_SteeringWheel)
        a = [n if n in b else aliases.get((n, b'bone'), n) for n in a]
    if a == b:
        return src
    p = bytearray(src.payload)
    # the model's bone count (header word 5) is the PC skeleton's: with fewer bones on the target the game read pose
    # matrices past its end - Ryo's car (PC 31 bones, mobile 22) giant, offset and flickering (NaN world matrices, captures
    # 2174 / 2181; owner, 2026-11-30); his boat and plane, same counts, were fine
    hdr = struct.unpack_from('<I', p, 12)[0]
    if struct.unpack_from('<I', p, hdr + 5 * 4)[0] == len(a):
        struct.pack_into('<I', p, hdr + 5 * 4, len(b))
    # ... and word 16, the model's own root bone (its SE_ENTITY_<name> node: the car's 30 on the PC, 21 on mobile; still 30
    # after the count fix - the menu car's world matrices NaN on alternate frames, capture 1271, 2026-12-01)
    root = struct.unpack_from('<I', p, hdr + 16 * 4)[0]
    if root < len(a) and a[root] in b:
        struct.pack_into('<I', p, hdr + 16 * 4, b.index(a[root]))
    cmd0 = any(n in bytes(src.payload) for n in CMD0_BONE_MODELS)
    base = o = struct.unpack_from('<24I', p, struct.unpack_from('<I', p, 12)[0])[11]
    while True:
        t, sz = struct.unpack_from('<HH', p, o)
        if t == 2:
            break
        if t == 11:
            n, at = struct.unpack_from('<I', p, o + 4)[0], struct.unpack_from('<I', p, o + 16)[0]
            idx = struct.unpack_from('<%dH' % n, p, base + at)
            struct.pack_into('<%dH' % n, p, base + at, *[b.index(a[i]) for i in idx])  # ValueError: the old model stays
        elif t in (0, 1) and cmd0:  # CmdTestVisibility +6: the bone of the piece's world matrix (0x6c09f4); the render command after
            # it carries the same index at +6 (not read). Only the models in CMD0_BONE_MODELS (approved tracks' models unchanged)
            bone = struct.unpack_from('<h', p, o + 6)[0]
            if bone >= 0 and a[bone] in b:
                struct.pack_into('<H', p, o + 6, b.index(a[bone]))
        elif t == 10:
            bone = struct.unpack_from('<h', p, o + 4)[0]
            if bone >= 0 and a[bone] in b:
                struct.pack_into('<H', p, o + 4, b.index(a[bone]))
            elif bone >= 0 and len(a) != len(b):
                # a PC-only bone: a PC-only part (Tails' transformer struts, LOCATOR_Strut_*: 12 parts, no visibility
                # attribute, so remap_attributes did not hide them - they followed whichever Vita bone had their index, one
                # past the skeleton's end; owner 2026-11-13: car displaced and Tails floating whenever he transforms).
                # Hidden like the Vita (mask +0xc = 0), on bone 0 so nothing reads outside the skeleton. Same bone count:
                # renamed bones in the same places (Beat's jsrskull: PC CENTRE1 = Vita CENTRE_02), the index stays.
                struct.pack_into('<H', p, o + 4, 0)
                struct.pack_into('<I', p, o + 12, 0)
        o += sz or 4
    return vc.Resource(src.type, src.version, src.header, bytes(p), list(src.fixups), src.gpu)


def racer_models(pc):
    """The models of a PC racer scene worth taking: body, vehicles and the All-Star props (asm_: Sonic's rings, the missiles,
    Gilius' pots...; owner, 2026-11-19: "Sonic's All-Star rings are low poly"), not their shadow meshes, the rc_ models or the
    skeleton and spin helpers. Names as in the payloads (se_entity_<...>.model)."""
    names = {m.group() for x in pc if x.type == vc.MODEL_TYPE for m in [re.search(rb'se_entity_\w+\.model', x.payload)] if m}
    skip = re.compile(rb'_(car|boat|plane)_shadow|^se_entity_rc_|_skeleton\.model$|spin\.model$')
    return sorted(n for n in names if not skip.search(n))



def skinned_materials(r):
    """Hashes of the materials a PC model's CPU-skinned segments use (segment word 1: the index into the model's material list,
    as render command 1's second word)."""
    p = r.payload
    m = struct.unpack_from('<24I', p, struct.unpack_from('<I', p, 12)[0])
    fix = dict(r.fixups)
    mats = [struct.unpack_from('<I', p, o)[0] for o, i in sorted(r.fixups) if i >> 4 == vc.MATERIAL_TYPE]
    out = set()
    for k in range(m[9]):
        w = struct.unpack_from('<14I', p, m[10] + SEG_SIZE * k)
        if w[7] and fix.get(w[7] + 24, 0x10) == 0 and w[11] and w[1] < len(mats):
            out.add(mats[w[1]])
    return out



def _skeleton_source(model, scene):
    """The object a model's skeleton was exported from (its scene path's entity, LOD suffix dropped), or None."""
    h = next((struct.unpack_from('<I', model.payload, o)[0] for o, i in model.fixups if i >> 4 == vc.SKELETON_TYPE), None)
    sk = next((x for x in scene if x.type == vc.SKELETON_TYPE and x.name_hash == h), None) if h is not None else None
    m = re.search(rb'scenes/(\w+)_entity\.mb:', bytes(sk.payload)) if sk is not None else None
    return m.group(1) if m else None


def upgrade_scene(res, pc, conv, names, report, taken=None, by_name=False, mat_patch=None, aliases=None, show_unmatched=False,
                  refl_gamma=False):
    global REFL_GAMMA
    REFL_GAMMA = refl_gamma
    try:
        return _upgrade_scene(res, pc, conv, names, report, taken, by_name, mat_patch, aliases, show_unmatched)
    finally:
        REFL_GAMMA = False


def _upgrade_scene(res, pc, conv, names, report, taken=None, by_name=False, mat_patch=None, aliases=None, show_unmatched=False):
    """res: a converted (Android) racer scene; pc: the PC scene. The models named (bytes, .model) become the PC's, with the
    materials and textures they use; the skeletons stay, so the animations and the racer's seat do too. taken: a set to fill
    with the (type, hash) of the resources added."""
    have = {(r.type, r.name_hash) for r in res}
    pc_mat = {r.name_hash: r for r in pc if r.type == vc.MATERIAL_TYPE}
    pc_tex = {r.name_hash: r for r in pc if r.type == vc.TEXTURE_TYPE}
    new_mats, new_deps, tex_wanted = [], [], set()
    seen_mat = set()
    conv.ctx.pc_cbdescs = {r.name_hash: r for r in pc if r.type == vc.CBDESC_TYPE}
    conv.ctx.pc_skinned = set()
    for k, r in enumerate(res):
        if r.type != vc.MODEL_TYPE:
            continue
        # (an entry may be (Vita name, PC name): the same model under another name on the PC - Ocean View's vegetation bake)
        pair = next((n for n in names if (n[0] if isinstance(n, tuple) else n) in r.payload), None)
        if pair is None:
            continue
        name, pc_name = pair[:2] if isinstance(pair, tuple) else (pair, pair)
        opts = pair[2] if isinstance(pair, tuple) and len(pair) > 2 else {}
        if opts.get('pos_as_uv1') == 'sway':  # (only the segments on a sway shader: their mobile twin takes the position from UV set 1)
            opts = dict(opts, pos_as_uv1={h for h, x in pc_mat.items() if re.search(rb'swaying[a-z_0-9]*\.b\d\.cbuffer', x.payload)})
        src = next((m for m in pc if m.type == vc.MODEL_TYPE and pc_name in m.payload and m.name_hash == r.name_hash), None)
        # by_name (track models): the Vita may hold another node's copy of the model (Ocean View's mine: the Vita's is
        # se_entity_root_mine_lod2's, the PC's se_entity_root_mine's) - the PC's, keeping the Vita's model hash and skeleton
        if src is None and by_name:
            # (several PC models of that name: the one whose skeleton is from the same object - owner, 2026-12-05, Afterburner's
            # large yellow item capsule "showing as a normal one": both Vita se_entity_outerglassred.model (pickup_red_lod2 /
            # pickup_special_lod2 skeletons) took the first PC one, the red capsule's glass)
            cands = [m for m in pc if m.type == vc.MODEL_TYPE and pc_name in m.payload]
            src = next((m for m in cands if _skeleton_source(m, pc) and _skeleton_source(m, pc) == _skeleton_source(r, res)), None) \
                if len(cands) > 1 else None
            src = src or (cands[0] if cands else None)
        if src is None:
            report['*** PC model missing: %s' % name.decode()] += 1
            continue
        try:
            # (off since 2026-12-08: the smoothing was for the rivals' low-detail cars, used for the player by mistake; the player's
            # localcharacters models are authored smooth - their own normals, as the PC. SMOOTH_ON to try it again)
            if SMOOTH_ON and REFL_GAMMA and SMOOTH_VEHICLE.search(name if isinstance(name, bytes) else b''):  # (racers only, as REFL_GAMMA)
                ml = [struct.unpack_from('<I', src.payload, o)[0] for o, i in sorted(src.fixups) if i >> 4 == vc.MATERIAL_TYPE]
                def trim_angle(mi):
                    mm = pc_mat.get(ml[mi]) if mi < len(ml) else None
                    nm = re.search(rb'(\w+)\.material', mm.payload) if mm is not None else None
                    return SMOOTH_TRIM_ANGLE if nm and SMOOTH_TRIM.search(nm.group(1).decode('latin-1')) else None
                src, nch = smooth_normals(src, material_angle=trim_angle)
                report['kart normals re-smoothed (vertices)'] += nch
            skel = next((struct.unpack_from('<I', src.payload, o)[0] for o, i in src.fixups if i >> 4 == vc.SKELETON_TYPE), None)
            vskel = next((struct.unpack_from('<I', r.payload, o)[0] for o, i in r.fixups if i >> 4 == vc.SKELETON_TYPE), skel)
            sk = next((x for x in res if x.type == vc.SKELETON_TYPE and x.name_hash == vskel), None)
            pk = next((x for x in pc if x.type == vc.SKELETON_TYPE and x.name_hash == skel), None)
            if sk is not None and pk is not None:
                t = remap_attributes(pc_to_vita(remap_bones(src, pk, sk, aliases), **opts), pk, sk, report, aliases, show_unmatched)
            else:
                t = pc_to_vita(src, **opts)
            if src.name_hash != r.name_hash or skel != vskel:
                q = bytearray(t.payload)
                struct.pack_into('<I', q, 0, r.name_hash)
                for o, i in t.fixups:
                    if i >> 4 == vc.SKELETON_TYPE:
                        struct.pack_into('<I', q, o, vskel)
                t = vc.Resource(t.type, t.version, t.header, bytes(q), list(t.fixups), t.gpu)
                report['PC models under the Vita model\'s hash / skeleton'] += 1
            res[k] = vc.convert_model(t, character=True)
        except (ValueError, KeyError, struct.error, NotImplementedError) as e:  # the Vita model stays
            report['*** PC model kept from the Vita (%s): %s' % (type(e).__name__, name.decode())] += 1
            continue
        report['racer models taken from the PC'] += 1
        conv.ctx.pc_skinned |= skinned_materials(src)
        for o, i in src.fixups:
            if i >> 4 != vc.MATERIAL_TYPE:
                continue
            h = struct.unpack_from('<I', src.payload, o)[0]
            if h in seen_mat or h not in pc_mat:
                continue
            seen_mat.add(h)
            c, ash = vc.convert_material(mat_patch(pc_mat[h], conv.ctx.pc_cbdescs) if mat_patch else pc_mat[h], conv.ctx,
                                         conv.report)
            new_mats.append(c)
            new_deps += conv.ctx.deps_for(h, ash)
            tex_wanted |= {struct.unpack_from('<I', c.payload, f)[0] for f, t in c.fixups if t == TEXTURE_FIXUP}
    conv.ctx.pc_cbdescs = None
    res[:] = [r for r in res if not (r.type == vc.MATERIAL_TYPE and r.name_hash in seen_mat)]
    new_tex = []
    for h in tex_wanted:
        # Cube maps (word 8) stay the scene's: pc_texture writes 2D textures only. A PC cube cut down to its first face left
        # gReflection on a 2D texture, so the paint reflected whatever cube the last draw had left bound: pale paint on the
        # start grid until the first crossing of the line, flicking with the game's state (owner, 2026-11-02).
        if h in pc_tex and struct.unpack_from('<I', pc_tex[h].payload, 32)[0]:
            if (vc.TEXTURE_TYPE, h) not in have:
                report['*** PC cube map not in the scene: %08x' % h] += 1
            continue
        if h in pc_tex:
            res[:] = [r for r in res if not (r.type == vc.TEXTURE_TYPE and r.name_hash == h)]
            new_tex.append(pc_texture(pc_tex[h]))
            report['racer textures taken from the PC'] += 1
        elif (vc.TEXTURE_TYPE, h) not in have:
            report['*** PC material texture missing: %08x' % h] += 1
    deps = []
    seen = {(r.type, r.name_hash) for r in res}
    for d in new_deps:
        if (d.type, d.name_hash) not in seen:
            seen.add((d.type, d.name_hash))
            deps.append(d)
    at = next(i for i, r in enumerate(res) if r.type in (vc.TEXTURE_TYPE, vc.MATERIAL_TYPE, vc.MODEL_TYPE))
    res[at:at] = new_tex
    # cbdescs, then shader packs, then shaders: a shader registers against the others (SlShader::Register crashed on a
    # shader ahead of its pack, device 2026-11-02), as SceneConverter.convert orders them; the materials after all of them
    order = {vc.CBDESC_TYPE: 0, vc.PACK_TYPE: 1, vc.SHADER_TYPE: 2}
    at = next((i for i, r in enumerate(res) if r.type in order), 0)  # (none yet: the capsule scenes' Vita part)
    deps = sorted([r for r in res if r.type in order] + deps, key=lambda d: order[d.type])
    res[:] = [r for r in res if r.type not in order]
    res[at:at] = deps
    at = next(i for i, r in enumerate(res) if r.type in (vc.MATERIAL_TYPE, vc.MODEL_TYPE))
    res[at:at] = new_mats
    if taken is not None:
        taken |= {(r.type, r.name_hash) for r in new_mats + new_tex + deps}
    return res


def scale_constants(r, descs, scales, report=None):
    """A copy of PC material r with constants scaled: scales {constant name: {component: factor or (factor, ceiling)}} (cbuffers found by
    vita_convert.material_parts strict, members by the PC cbdesc)."""
    cap = scales.get('colour_cap')  # (largest of gColourMul.xyz + gColourAdd.xyz; both scaled by one factor - the hue kept)
    gain = scales.get('colour_gain', 1.0)  # (then x this, mul and add together)
    want = {vc.fnv1(n): v for n, v in scales.items() if n not in ('colour_cap', 'colour_gain')}
    vp, _, cbs = vc.material_parts(r, strict=True)
    q = bytearray(r.payload)
    if cap:
        at = {}
        for b, w, d in cbs.values():
            if d is None or w[3][2] not in descs:
                continue
            for h, (o, c) in _members(descs[w[3][2]], w[4]).items():
                if h in (vc.fnv1('gColourMul'), vc.fnv1('gColourAdd')) and c >= 3 and d + o + 12 <= len(q):
                    at[h] = d + o
        if at:
            v = {h: struct.unpack_from('<3f', q, a) for h, a in at.items()}
            top = max(sum(abs(v[h][i]) for h in v) for i in range(3))
            k = (cap / top if top > cap else 1.0) * gain
            if k != 1.0:
                for h, a in at.items():
                    struct.pack_into('<3f', q, a, *(x * k for x in v[h]))
                if report is not None and top > cap:
                    report['PC self-lit colours scaled to at most %g (hue kept)' % cap] += 1
                if report is not None and gain != 1.0:
                    report['PC self-lit colours x %g by name' % gain] += 1
    for b, w, d in cbs.values():
        if d is None or w[3][2] not in descs:
            continue
        for h, (o, c) in _members(descs[w[3][2]], w[4]).items():
            for comp, f in want.get(h, {}).items():
                at = d + o + 4 * comp
                if comp < c and at + 4 <= len(q):
                    if isinstance(f, tuple) and f[0] == '=':  # ('=', value): set, not scaled
                        struct.pack_into('<f', q, at, f[1])
                        if report is not None:
                            report['PC track material constants set'] += 1
                        continue
                    if isinstance(f, tuple) and f[0] == 'mark':  # ('mark', constant): -(1 + that constant's x), a marker for the runtime
                        k = next((struct.unpack_from('<f', r.payload, d2 + ms[vc.fnv1(f[1])][0])[0] for _b, w2, d2 in cbs.values()
                                  if d2 is not None and w2[3][2] in descs for ms in [_members(descs[w2[3][2]], w2[4])] if vc.fnv1(f[1]) in ms), None)
                        if k is None or not 0.0 <= k <= 1.0:
                            raise SystemExit('PC material %08x: no %s' % (r.name_hash, f[1]))
                        struct.pack_into('<f', q, at, -(1.0 + k))
                        if report is not None:
                            report['PC inverse tone mapping blend handed to the runtime'] += 1
                        continue
                    if isinstance(f, tuple) and f[0] == 'pow':  # ('pow', e[, k]): a linear-light value (x k) in display terms
                        struct.pack_into('<f', q, at, (max(struct.unpack_from('<f', q, at)[0], 0.0) * (f[2] if len(f) > 2 else 1.0)) ** f[1])
                        continue
                    f, top = f if isinstance(f, tuple) else (f, None)
                    x = struct.unpack_from('<f', q, at)[0] * f
                    struct.pack_into('<f', q, at, x if top is None else min(x, top))
                    if report is not None:
                        report['PC track material constants scaled'] += 1
    return vc.Resource(r.type, r.version, r.header, bytes(q), list(r.fixups), r.gpu)
