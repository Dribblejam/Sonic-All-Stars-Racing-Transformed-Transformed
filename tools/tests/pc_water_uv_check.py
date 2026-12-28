"""WATER13_PC_UVS (tools/vita_convert.py convert_water13_renderable): every tile's appended corner UVs equal the UVs of its
corner vertices in the source renderable, and with the switch off the output is unchanged.
usage: python tools/tests/pc_water_uv_check.py"""
import os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack

VITA = os.path.join(os.path.dirname(__file__), '..', '..', 'vita_data')
RENDERABLE = 0x007ef20d
TRACKS = ['seasidehill2', 'shinobi', 'samba', 'monkeyball', 'panzerdragoon']
tiles = bad = 0
for t in TRACKS:
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (t, t)))
    for r in vc.read_scene(s[0], b''):
        if r.type != RENDERABLE:
            continue
        src = bytes(r.payload)
        vs, at = struct.unpack_from('<2I', src, 22 * 4)
        n = (vs - at) // 112
        vc.WATER13_PC_UVS = True
        on = bytes(vc.convert_water13_renderable(r).payload)
        vc.WATER13_PC_UVS = False
        off = bytes(vc.convert_water13_renderable(r).payload)
        if len(on) != len(off):
            raise SystemExit('%s %08x: sizes differ with the switch' % (t, r.name_hash))
        diff = [i for i in range(0, len(on), 4) if on[i:i + 4] != off[i:i + 4]]
        # the output's tile block: find each tile by its unchanged first 8 bytes and 80-byte body
        pos = on.find(src[at:at + 112])
        if pos < 0:
            raise SystemExit('%s %08x: tile block not found' % (t, r.name_hash))
        for k in range(n):
            o = pos + 144 * k
            if on[o:o + 112] != src[at + 112 * k:at + 112 * k + 112]:
                raise SystemExit('%s %08x: tile %d body changed' % (t, r.name_hash, k))
            corners = struct.unpack_from('<4H', src, at + 112 * k)
            uv = struct.unpack_from('<8f', on, o + 112)
            for c, i in enumerate(corners):
                want = struct.unpack_from('<f', src, vs + 80 * i + 28)[0], struct.unpack_from('<f', src, vs + 80 * i + 44)[0]
                if (uv[2 * c], uv[2 * c + 1]) != want:
                    bad += 1
            tiles += 1
        if any(not (pos + 112 <= i < pos + 144 * n) for i in diff):
            raise SystemExit('%s %08x: bytes outside the appended UVs differ with the switch' % (t, r.name_hash))
print('PASS' if not bad else 'FAIL', '%d tiles on %d tracks, %d corner mismatches' % (tiles, len(TRACKS), bad))
sys.exit(1 if bad else 0)
