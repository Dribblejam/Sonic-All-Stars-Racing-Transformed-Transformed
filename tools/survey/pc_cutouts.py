"""PC cut-out materials of a track (shader with the _cat_ token: alpha-tested on the PC), used by the PC models the build swaps in
(TRACK_PC_MODELS). The conversion draws them blended without depth writes unless listed in PC_TRACK_CUTOUT_OPAQUE - the see-through
objects (Ocean View's statues, Samba's trees, Temple Trouble's foliage, Casino Highway's building). Analysis only (reads original/).

usage: python tools/survey/pc_cutouts.py <track>
"""
import os, re, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import saartplus_build as B, vita_pack, vita_convert as vc


def main(track):
    pc = vc.read_scene(vita_pack.read_file(B.PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(B.PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    byh = {r.name_hash: r for r in pc}
    names = {(n[1] if isinstance(n, tuple) else n) for n in B.TRACK_PC_MODELS.get(track, [])}
    listed = B.PC_TRACK_CUTOUT_OPAQUE.get(track, ())
    tex_name = lambda r: (re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(r.payload)) or [None, b'?'])[1].decode() if r is not None else '?'
    found = {}
    for m in pc:
        if m.type != vc.MODEL_TYPE:
            continue
        mn = re.search(rb'([A-Za-z0-9_\.\-|:]+\.model)', bytes(m.payload[:4000]))
        if not mn or not any(n in mn.group(1) for n in names):
            continue
        for o, i in m.fixups:
            if i & 3 < 2:
                continue
            mat = byh.get(struct.unpack_from('<I', m.payload, o)[0])
            if mat is None or mat.type != vc.MATERIAL_TYPE:
                continue
            p = bytes(mat.payload)
            sh = re.findall(rb'([a-z_0-9]+)\.b\d\.cbuffer', p)
            if not sh or b'_cat_' not in sh[0]:
                continue
            nm = re.search(rb'([A-Za-z0-9_]+)\.material', p).group(1).decode()
            albedo = [tex_name(byh.get(struct.unpack_from('<I', p, q)[0])) for q, j in mat.fixups if j & 3 >= 2 and j >> 4 == vc.TEXTURE_TYPE]
            found.setdefault(nm, (sh[0].decode()[:60], albedo, set()))[2].add(mn.group(1).decode()[-60:])
    for nm, (sh, tex, models) in sorted(found.items()):
        print('%-40s %s  listed=%s  textures %s  in %d model(s)' % (nm, sh, any(nm.startswith(x) for x in listed), tex[:3], len(models)))
    print('%d cut-out materials on %s PC models' % (len(found), track))


if __name__ == '__main__':
    main(sys.argv[1])
