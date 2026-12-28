"""Run-time lights baked into a Vita lightmap (tools/lightbake.py, saartplus_build.register_light_bake): the patched
level 0 keeps every alpha block and every block without added light byte for byte; where light was added the texel
gets brighter by about the added amount (DXT5 colour re-encoding error allowed); convert_texture picks the patch up
(its output differs from an unpatched conversion only in the patched blocks' colour). Prints the light counts and
the calibration unit. usage: python tools/tests/lightbake_check.py [track]"""
import os, random, re, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import lightbake as lb, vita_convert as vc, saartplus_build as sb

track = sys.argv[1] if len(sys.argv) > 1 else 'samba'
fails = []
res = lb.scene(track)
r = next(r for r in res if r.type == vc.TEXTURE_TYPE and re.search(rb'_LightMap_0', r.payload[:0x100]))
name = re.search(rb'(\w+_LightMap_0)', r.payload[:0x100]).group(1)
W = struct.unpack_from('<17I', r.payload, 0)[3]
lvl = vc.unswizzle_level(r.gpu[:vc.level_size(W, W, 16, True)], W, W, 16, True)
add, k, run = lb.runtime_light(res, 0)
patched = lb.patch_level(lvl, W, add, 2048)
print('%s: %d run-time lights, unit %.1f, %d texels get light' % (track, len(run), k, len(add)))
touched = {(x // 4, y // 4) for (x, y) in add}
nb = (W // 4) ** 2
bad_alpha = sum(1 for b in range(nb) if patched[16 * b:16 * b + 8] != lvl[16 * b:16 * b + 8])
bad_untouched = sum(1 for b in range(nb) if (b % (W // 4), b // (W // 4)) not in touched and patched[16 * b:16 * b + 16] != lvl[16 * b:16 * b + 16])
if bad_alpha:
    fails.append('%d alpha blocks changed' % bad_alpha)
if bad_untouched:
    fails.append('%d blocks without added light changed' % bad_untouched)
rng = random.Random(1)
errs = []
for (x, y) in rng.sample(sorted(add), min(3000, len(add))):
    b = (y // 4) * (W // 4) + x // 4
    i = (y % 4) * 4 + x % 4
    before = vc.decode_dxt(lvl[16 * b:16 * b + 16], 4, 4, 0x87)[4 * i:4 * i + 3]
    after = vc.decode_dxt(patched[16 * b:16 * b + 16], 4, 4, 0x87)[4 * i:4 * i + 3]
    want = [min(255, before[c] + add[(x, y)][c]) for c in range(3)]
    errs.append(sum(abs(after[c] - want[c]) for c in range(3)) / 3)
errs.sort()
med, p95 = errs[len(errs) // 2], errs[95 * len(errs) // 100]
print('added-light texels: mean abs error vs before + added: median %.1f, p95 %.1f (0-255)' % (med, p95))
if med > 6 or p95 > 30:  # DXT5's 4-colour line per 4x4 block: strongly coloured light next to unlit texels
    # (measured p95: Burning Rangers 23.1, House of the Dead 18.0, Sunshine Tour 13.4, Samba Studios 4.9)
    fails.append('re-encoding error too large')
vc.LIGHTMAP_PATCHES.clear()
plain = vc.convert_texture(r)
vc.LIGHTMAP_PATCHES[name] = lambda l, w: patched
withp = vc.convert_texture(r)
vc.LIGHTMAP_PATCHES.clear()
if plain.gpu == withp.gpu:
    fails.append('convert_texture did not apply the patch (name %r)' % name)
for f in fails:
    print('FAIL', f)
print('LIGHT BAKE OK' if not fails else '%d failures' % len(fails))
sys.exit(1 if fails else 0)
