"""Map the shaders the Vita materials use to Android shaders (analysis/p2_resources.md "Materials and shaders").

A material names its shader through its constant-buffer names ("<shader>.b0.cbuffer"). Generated permutations are
"vp_<feature tokens>_<hash>"; the Android exporter wrote the same tokens in a different order (and so another hash):
they match by token set. Hand-written shaders ("car_standard_dnse") keep their name. The Android scenes carry every
shader they use (shader 0e9b7a77 -> its SlShaderPack 0912f75f (GLSL) and cbdesc 0e905cf4), so a matched shader is
copied from any Android scene that has it.

usage: python tools/shader_map.py <vita scene path> [...]   (prints matched / unmatched shaders)
"""
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import layout_learn  # noqa: E402
import vita_convert as vc  # noqa: E402
import vita_pack  # noqa: E402

SHADER, CBDESC, PACK, MATERIAL = 0x0e9b7a77, 0x0e905cf4, 0x0912f75f, 0x0109c979
NAME = re.compile(rb'([A-Za-z0-9_]+)\.b\d+\.cbuffer\0')


def shader_key(name):
    t = name.split('_')
    if name.startswith('vp_') and len(t) > 2:
        return ('vp', frozenset(t[1:-1]))  # drop "vp" and the trailing hash
    return ('named', name)


_catalog = None


def android_catalog():
    """{shader key: (shader name, scene path, shader hash)} over every Android scene."""
    global _catalog
    if _catalog is None:
        z = layout_learn.obb()
        cat = {}
        for n in z.namelist():
            if not n.endswith('.cpu.sao'):
                continue
            for r in vc.read_scene(z.read(n), b''):
                if r.type == SHADER:
                    m = re.search(rb'([A-Za-z0-9_]+)\.shader\0', r.payload)
                    if m:
                        nm = m.group(1).decode()
                        cat.setdefault(shader_key(nm), (nm, n, r.name_hash))
        _catalog = cat
    return _catalog


def material_shader_names(cpu):
    """{material hash: shader name} from the cbuffer names in each material."""
    out = {}
    for r in vc.read_scene(cpu, b''):
        if r.type == MATERIAL:
            m = NAME.search(r.payload)
            if m:
                out[r.name_hash] = m.group(1).decode()
    return out


def main(argv):
    cat = android_catalog()
    for p in argv[1:]:
        names = set(material_shader_names(vita_pack.mux_streams(vita_pack.read_file(
            os.path.join(os.path.dirname(__file__), '..', 'vita_data'), p))[0]).values())
        hit = {n: cat[shader_key(n)][0] for n in names if shader_key(n) in cat}
        miss = sorted(n for n in names if shader_key(n) not in cat)
        print('%s: %d shaders, %d matched on Android, unmatched: %s' % (p, len(names), len(hit), miss))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
