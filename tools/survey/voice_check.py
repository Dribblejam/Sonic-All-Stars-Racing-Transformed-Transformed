"""Which character voice banks and lines the game opened, from a device session log (read-only).

The app logs every Wwise file it opens ('[akopen] id <hex> codec <n> lang <n> -> ok|FAIL size .. sector ..', runtime/
overrides.cpp ak_open_log). This matches those ids against the shipped add-on's packages and mobile's OBB:
- Cvo_<racer> banks (bank id = FNV-1 of the lower-case name): opened, from which package and size (Vita or mobile build);
- the voice lines: stream ids that are sources of a Cvo_<racer> sound, split into lines mobile also has and lines only
  the Vita has (the extra ones; owner, 2026-11-03).

usage: python tools/survey/voice_check.py <session.txt> [add-on zip]
"""
import collections
import os
import re
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import layout_learn  # noqa: E402
import vita_audio as va  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..', '..')
RACERS = ['Sonic', 'Tails', 'Knuckles', 'Amy', 'Shadow', 'MetalSonic', 'Eggman', 'AiAi', 'MeeMee', 'BDJoe', 'Beat', 'Gum',
          'Ulala', 'Amigo', 'JoeMusashi', 'Vyse', 'Gilius', 'Pudding', 'Reala', 'Nights', 'WreckItRalph', 'AlexKidd',
          'Segabot', 'Dragon']
PACKS = ['SoundBanks', 'StreamsEng', 'StreamsFra', 'StreamsGer', 'StreamsIta', 'StreamsSpa', 'StreamsMulti']


def fnv(s):
    h = 0x811c9dc5
    for c in s.lower().encode():
        h = ((h * 0x01000193) & 0xffffffff) ^ c
    return h


def voice_sources(read):
    """{Cvo bank id: set of source (stream / media) ids} and {bank id: [(package, size)]} of one build's packages."""
    cvo = {fnv('Cvo_' + n): n for n in RACERS}
    srcs, sizes = collections.defaultdict(set), collections.defaultdict(list)
    for pk in PACKS:
        try:
            p = va.read_pck(read(pk))
        except KeyError:
            continue
        for fid, lang, d in p['banks']:
            if fid not in cvo:
                continue
            sizes[fid].append((pk, lang, len(d)))
            ch = dict((t, b) for t, b in va.bank_chunks(d))
            for t, oid, body in va.hirc_objects(ch.get(b'HIRC', b'\0\0\0\0')):
                for _o, _plug, _st, src in va.sources(t, body):
                    srcs[fid].add(src)
    return cvo, srcs, sizes


def main():
    log = open(sys.argv[1], encoding='utf-8', errors='replace').read()
    zpath = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, 'out', 'SAARTplus.zip')
    z = zipfile.ZipFile(zpath)
    obb = layout_learn.obb()
    cvo, ship, ship_sizes = voice_sources(lambda pk: z.read('data/common/data/sound/%s.pck' % pk))
    _, mob, mob_sizes = voice_sources(lambda pk: obb.read('data/common/data/sound/%s.pck' % pk))
    opened = {}
    for m in re.finditer(r'\[akopen\] id ([0-9a-f]{8}) codec (\d+) lang (-?\d+) -> (ok|FAIL) size (\d+)', log):
        opened.setdefault(int(m.group(1), 16), (int(m.group(2)), int(m.group(3)), m.group(4), int(m.group(5))))
    print('%d Wwise files opened by id' % len(opened))
    for fid, name in sorted(cvo.items(), key=lambda x: x[1]):
        if fid not in opened:
            continue
        codec, lang, ok, size = opened[fid]
        which = [s for s in ship_sizes.get(fid, []) if s[2] == size]
        print('bank Cvo_%-12s %s size %d: %s' % (name, ok, size, 'add-on %s (Vita bank, %d lines)' % (which[0][0], len(ship[fid]))
                                                if which else 'not the add-on bank (mobile sizes %s)' % mob_sizes.get(fid)))
    for fid, name in sorted(cvo.items(), key=lambda x: x[1]):
        played = {s for s in ship.get(fid, ()) if s in opened}
        if not played:
            continue
        new = played - mob.get(fid, set())
        print('lines Cvo_%-12s %3d opened: %3d also on mobile, %3d Vita only' % (name, len(played), len(played) - len(new), len(new)))


if __name__ == '__main__':
    main()
