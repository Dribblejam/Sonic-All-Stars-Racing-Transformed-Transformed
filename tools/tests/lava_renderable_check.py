#!/usr/bin/env python3
"""Adder's Lair lava: the add-on's Water13 renderables and boat-section mesh must be mobile's, and LavaShader1 must be
used on no other track (those keep the WATER13_UV_SCALE form). Reads out/SAARTplus.zip and the OBB."""
import os
import sys
import zipfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import layout_learn
import vita_convert as vc

SCENE = 'data/hd/data/levels/goldenaxe/GoldenAxe.etc.cpu.sao'


BOAT_LAVA_MODEL = 0xda8d94bc  # se_entity_goldenaxe_mini_water


def scene(z):
    k = next(x for x in z.namelist() if x.lower() == SCENE.lower())
    return vc.read_scene(z.read(k), z.read(k.replace('.cpu.', '.gpu.')))


def renderables(res):
    return {r.name_hash: r for r in res if r.type == vc.WATER13_RENDERABLE}


addon = zipfile.ZipFile(os.path.join(ROOT, 'out', 'SAARTplus.zip'))
ours_res, mob_res = scene(addon), scene(layout_learn.obb())
ours, mob = renderables(ours_res), renderables(mob_res)
bad = 0
have = {r.name_hash for r in ours_res}
oa = next(r for r in ours_res if r.type == vc.MODEL_TYPE and r.name_hash == BOAT_LAVA_MODEL)
ob = next(r for r in mob_res if r.type == vc.MODEL_TYPE and r.name_hash == BOAT_LAVA_MODEL)
same = oa.payload == ob.payload and oa.gpu == ob.gpu and oa.fixups == ob.fixups
print('boat lava model: %d + %d bytes, %s' % (len(oa.payload), len(oa.gpu), 'identical to mobile' if same else 'DIFFERS'))
bad += not same
refs = [(o, i) for o, i in oa.fixups if i > 0xffff]  # 0 / 0x10: offsets within the resource and its GPU data
lost = [(o, hex(i)) for o, i in refs if int.from_bytes(oa.payload[o:o + 4], 'little') not in have]
print('boat lava model: %d resource references, %d unresolved %s' % (len(refs), len(lost), lost[:6]))
bad += bool(lost)
if set(ours) != set(mob):
    print('FAIL: different surfaces', sorted(ours), sorted(mob))
    bad += 1
for h in sorted(set(ours) & set(mob)):
    same = ours[h].payload == mob[h].payload and ours[h].fixups == mob[h].fixups
    print('renderable %08x: %d bytes, %s' % (h, len(ours[h].payload), 'identical to mobile' if same else 'DIFFERS'))
    bad += not same
for h, fmt, nm in ((0xc6355bcb, 4, 'lava_river'), (0xc68740ca, 1, 'flowflat')):
    t = next(r for r in ours_res if r.type == vc.TEXTURE_TYPE and r.name_hash == h)
    w = int.from_bytes(t.payload[12:16], 'little'), int.from_bytes(t.payload[16:20], 'little')
    f, mips, size = (int.from_bytes(t.payload[o:o + 4], 'little') for o in (24, 28, 56))
    ok = w == (512, 512) and f == fmt and mips == 10 and size == len(t.gpu)
    print('%s: %dx%d format %d, %d mips, %d bytes: %s' % (nm, w[0], w[1], f, mips, size, 'PC' if ok else 'NOT PC'))
    bad += not ok
lava = [k for k in addon.namelist() if k.lower().endswith('.etc.cpu.sao') and '/levels/' in k.lower()
        and b'LavaShader1DefinitionNode' in addon.read(k)]
print('LavaShader1 scenes:', lava)
bad += [k.lower() for k in lava] != [SCENE.lower()]
print('PASS' if not bad else 'FAIL')
sys.exit(1 if bad else 0)
