"""Light definitions (tools/vita_convert.py convert_light) against the Android copies: every Android track keeps one
light (its sun); the Vita light with the same hash (payload word 5) converted must have the same layout and fixups,
and equal words except the light parameters the mobile build retuned.
usage: python tools/tests/light_check.py"""
import os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, res_graph as rg

n = ok = 0
for label, V, A in rg.parsed_pairs():
    for a in [r for r in A if r.type == vc.LIGHT_TYPE]:
        h = struct.unpack_from('<I', a.payload, 20)[0]
        v = [x for x in V if x.type == vc.LIGHT_TYPE and struct.unpack_from('<I', x.payload, 20)[0] == h]
        if not v:
            continue
        c = vc.convert_light(v[0])
        n += 1
        same = len(c.payload) == len(a.payload) and sorted(c.fixups) == sorted(a.fixups)
        d = [i for i in range(0, len(c.payload) - 3, 4) if c.payload[i:i + 4] != a.payload[i:i + 4]] if same else None
        ok += same
        print('%-24s %s, %s words differ %s' % (label, 'same layout' if same else 'LAYOUT DIFFERS', len(d) if d is not None else '-',
                                                [hex(x) for x in (d or [])[:8]]))
print('%d of %d suns have the Android layout' % (ok, n))
