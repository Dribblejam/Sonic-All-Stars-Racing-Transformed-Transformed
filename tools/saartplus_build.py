"""Build SAARTplus.zip: converted Vita content laid out like the OBB (runtime/obb_overlay.cpp merges it in).
Output goes to out/ (gitignored): it is extracted game data, never committed or bundled.

usage: python tools/saartplus_build.py [racer ...]      (default: aiai)  -> out/SAARTplus.zip
"""
import math
import os
import struct
import re
import sys
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import vita_convert as vc  # noqa: E402
from sumo_hash import sumo_hash  # noqa: E402
import ui_tiles  # noqa: E402
import ui_tracks  # noqa: E402
import vita_pack  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..')
VITA = os.path.join(ROOT, 'vita_data')


ANIM_TYPES = (0x0a8f3129, 0x09830022)
STANDARD_STREAMS = ('', '_car', '_boat', '_plane', '_camera', '_transform')
ANIM_NAME = re.compile(rb'se_anim_stream_([a-z0-9_]+)\|([a-z0-9_]+?)(?:\.anim)?\0')


def anim_key(r, racer):
    """(stream kind, animation name): stream kind = the stream name without the racer's name ('', '_car', '_camera'...)."""
    m = ANIM_NAME.search(r.payload)
    if not m:
        return None
    stream = m.group(1).decode()
    for part in sorted({racer, racer.replace('_', '')}, key=len, reverse=True):
        stream = stream.replace(part, '', 1)
    return stream.rstrip('_') or '', m.group(2).decode()


_mobile_sets = {}


def mobile_anim_set(kind):
    """What the mobile Sonic scene of this kind ('race' or 'fe') keeps: the animations the mobile game plays
    (CLAUDE.md: convert only those; menu scenes keep 6, race scenes drop the console camera/extra actions)."""
    if kind not in _mobile_sets:
        import layout_learn
        z = layout_learn.obb()
        path = {'race': 'data/hd/data/characters/Sonic/Sonic.etc.cpu.sao',
                'fe': 'data/hd/data/fecharacters/Sonic_Fe/Sonic_Fe.etc.cpu.sao'}[kind]
        _mobile_sets[kind] = {k for k in (anim_key(r, 'sonic') for r in vc.read_scene(z.read(path), b'')
                                          if r.type in ANIM_TYPES) if k}
    return _mobile_sets[kind]


# PC quality for the player's racer and the character select (owner, 2026-11-02; tools/pc_model.py): body and vehicles,
# pc_model.racer_models. The CPU's racers stay Vita quality. PC_RACERS (every racer with a Vita model) is set below the roster.


# Racer data patched by value in the Vita scene stream before conversion (same length - nothing moves): {racer: [(old, new,
# expected count)]}. MeeMee's stunt pivot (owner, 2026-11-28: her "left and right stunt spinning seems to have a wrong point of
# origin"; AiAi, the same kind of car, does not): in her transform skeleton SE_LOCATOR_StuntPivot hangs straight off
# LOCATOR_FlipOut at (0, -0.058, 0.175) - near the ground - where AiAi's sits under LOCATOR_Root at (0, 0.381, 0.121); her
# car / boat / plane pivots (0, 0.293, -0.014) vs his (0, 0.231, -0.067). All set to AiAi's (owner: "match meemees pivot to
# aiais since they use the same car"). Each value is in the locator node and the skeleton.
RACER_STREAM_PATCHES = {'meemee': [(struct.pack('<3f', 0.0, -0.058190397918224335, 0.17526547610759735),
                                    struct.pack('<3f', 0.0, 0.3809267580509186, 0.12087489664554596), 2),
                                   (struct.pack('<3f', 0.0, 0.29297733306884766, -0.013799821957945824),
                                    struct.pack('<3f', 0.0, 0.23098649084568024, -0.06726507097482681), 6)]}


# The racers' tail lights glow (owner, 2026-12-15: "Give racers tail lights HDR glow"): every PC racer has its own brakelights_<racer>
# material (the tail-light mesh; its colour texture is shared with other parts, so no texture key can single it out). Its colour x
# BRAKE_LIGHT_GAIN (HDR: brighter than white, so the bloom takes it) and gColourAdd.w = BRAKE_LIGHT_MARK, which the runtime reads as
# "glowing" (runtime/gl_shadows.cpp kBrakeLightMark: the emissive tag - unshadowed, bloomed).
BRAKE_LIGHT_GAIN = 2.5
BRAKE_LIGHT_MARK = 0.2


def brake_light_glow(m, descs, report):
    if not re.search(rb'brakelights_\w*\.material', bytes(m.payload)[:3000]):
        return m
    report['racer brake lights made glowing (x %g, mark %g)' % (BRAKE_LIGHT_GAIN, BRAKE_LIGHT_MARK)] += 1
    import pc_model
    g = BRAKE_LIGHT_GAIN
    return pc_model.scale_constants(m, descs, {'gColourMul': {0: g, 1: g, 2: g}, 'gColourAdd': {3: ('=', BRAKE_LIGHT_MARK)}})


def scene_files(conv, vita_path, racer, kind):
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, vita_path))
    for old, new, n in RACER_STREAM_PATCHES.get(racer, []) if vita_path.startswith('racers/') else []:
        if s[0].count(old) != n:
            raise SystemExit('%s: patch value found %d times (expected %d)' % (vita_path, s[0].count(old), n))
        s = (s[0].replace(old, new),) + tuple(s[1:])
        conv.report['racer stream patch (%s)' % racer] += n
    keep = mobile_anim_set('race' if kind == 'local' else kind)
    def filt_list(resources):  # drop the animations mobile never plays (both chunk types of each)
        out = []
        for r in resources:
            k = anim_key(r, racer) if r.type in ANIM_TYPES else None
            # standard streams follow the mobile set; racer-specific streams (All-Star moves: '_monkeyball',
            # '_missile'...) have no mobile Sonic counterpart and are kept whole
            if k is not None and k[0] in STANDARD_STREAMS and k not in keep:
                conv.report['animations dropped (%s)' % kind] += 1
                continue
            out.append(r)
        return out
    allres = vc.read_scene(s[0], b'')
    kept_ids = {id(r) for r in filt_list(allres)}
    keep = {k for k, r in enumerate(allres) if id(r) in kept_ids}  # by position: name hashes are not unique
    conv.ctx.spec_scale = RACER_SPEC_SCALE
    conv.ctx.character = True  # vita_convert.convert_model: vertex colours of character meshes
    try:
        res = conv.convert(s[0], s[1], keep=keep)
    finally:
        conv.ctx.spec_scale = 1.0
        conv.ctx.character = False
    res = mobile_shadow_textures(res, conv.report)
    # (the racers' own city_ref2 too - owner, 2026-12-08, Sonic's car flat / "painted" next to a 4K PC capture: the paint reflects
    # city_ref2, which the Vita racer scenes carry at 32 x 32, the mobile ones at 128; shared_cube_upgrade's mobile weapons copy in its place)
    shared_cube_upgrade(res, 'racer %s' % racer, conv.report)
    pc_reflection_cube(res, conv.report)
    if racer in PC_RACERS and kind != 'race':  # 'race' is what the CPU's racers load: Vita quality (owner, 2026-11-02)
        import pc_model
        # (the player's racer from the PC's own localcharacters - owner, 2026-12-08: "Maybe the ones we use now are for rivals and
        # the character select model is for the player?": yes - the PC's characters/ scene is the rivals' (Sonic's car body 4920
        # indices), localcharacters/ the player's (12240, as the character select; boat 16506, plane 13848). characters/ was used
        # for the player since 2026-11-02. Racers without a PC localcharacters scene keep characters/)
        base = {'local': 'localcharacters/%s/%s', 'fe': 'fecharacters/%s_fe/%s_fe'}[kind] % (racer, racer)
        if kind == 'local' and vita_pack.find(PC, base + '.cpu.spc') is None:
            base = 'characters/%s/%s' % (racer, racer)
            conv.report['player racer from the PC rivals scene (no PC localcharacters): %s' % racer] += 1
        elif kind == 'local':
            conv.report['player racers from the PC localcharacters scene'] += 1
        pc = vc.read_scene(vita_pack.read_file(PC, base + '.cpu.spc'), vita_pack.read_file(PC, base + '.gpu.spc'))
        names = [n for n in pc_model.racer_models(pc) if n not in PC_MODELS_KEPT_VITA]
        pc_model.upgrade_scene(res, pc, conv, names, conv.report, refl_gamma=True, mat_patch=lambda m, d: brake_light_glow(m, d, conv.report))
    tmp = os.path.join(ROOT, 'out', 'tmp')
    os.makedirs(tmp, exist_ok=True)
    vc.write_scene(res, os.path.join(tmp, 'c'), os.path.join(tmp, 'g'))
    return open(os.path.join(tmp, 'c'), 'rb').read(), open(os.path.join(tmp, 'g'), 'rb').read()


# PC racer models left at the Vita's (owner, 2026-11-13: player Tails' car displaced to the left and Tails floating whenever
# he transforms; CPU Tails, Vita models, fine; hiding the PC transformer's 4 PC-only strut parts did not cure it). A/B: the
# Vita transformer mesh with the PC car / boat / plane - only seen during the ~1 s transformation.
PC_MODELS_KEPT_VITA = {b'se_entity_tails_transformer_mesh.model'}


# Highlight strength of the Vita racer / menu-character materials, x this (vita_convert.convert_material): mobile's
# per-vertex highlight made the Vita's 0.5 a bright light sweeping over the bodies at character select (owner,
# 2026-10-26); mobile's own racers use ~0.01.
RACER_SPEC_SCALE = 1.0  # 0.05 -> 1.0 (owner, 2026-10-27: racers matte against the Vita): the highlight is per pixel and
                        # tight now (gles_host.cpp patch_specular_fs), and HostConfig::highlight_strength scales it


# Kart / boat / plane shadow textures (owner, 2026-10-26: whole road pieces near the kart "glowing" white on
# Shibuya and Afterburner, a bright light on the characters at character select; "an issue for a while"). The game
# projects <racer>_<vehicle>_shadow_diff onto the ground around the kart (carshadowshader: texture colour, alpha x a
# falloff, blended): mobile's are black with an alpha blob (Sonic's car: mean alpha 27, corners 0), the Vita's are a
# different texture under the same name (Sonic's: mean alpha 251, light blue in the middle) - painted over the
# ground pieces under the kart. Racer scenes keep mobile's own (same name hash), else Sonic's of the same vehicle
# (renamed to the racer's hash).
SHADOW_TEX_PATTERN = re.compile(rb'characters/[a-z0-9_]+/sourceimages/[a-z0-9_]*(car|boat|plane)_?shadow[a-z0-9_]*\.tga')
_mobile_shadows = None


def _mobile_shadow_textures():
    global _mobile_shadows
    if _mobile_shadows is None:
        import layout_learn
        z = layout_learn.obb()
        by_hash, sonic = {}, {}
        for n in z.namelist():
            if re.search(r'^data/hd/data/characters/[^/]+/[^/]+\.etc\.cpu\.sao$', n):
                for r in vc.read_scene(z.read(n), z.read(n.replace('.cpu.sao', '.gpu.sao'))):
                    m = SHADOW_TEX_PATTERN.search(r.payload[:0x100]) if r.type == vc.TEXTURE_TYPE else None
                    if m:
                        by_hash.setdefault(r.name_hash, r)
                        if b'/sonic/' in m.group(0):
                            sonic[m.group(1).decode()] = r
        _mobile_shadows = (by_hash, sonic)
    return _mobile_shadows


def mobile_shadow_textures(res, report):
    by_hash, sonic = _mobile_shadow_textures()
    out = []
    for r in res:
        m = SHADOW_TEX_PATTERN.search(r.payload[:0x100]) if r.type == vc.TEXTURE_TYPE else None
        if m:
            src = by_hash.get(r.name_hash) or sonic.get(m.group(1).decode())
            if src is not None:
                p = bytearray(src.payload)
                struct.pack_into('<I', p, 0, r.name_hash)
                out.append(vc.Resource(src.type, src.version, src.header, bytes(p), list(src.fixups), src.gpu))
                report['vehicle shadow textures from mobile' + ('' if src.name_hash == r.name_hash else ' (Sonic\'s, renamed)')] += 1
                continue
        out.append(r)
    return out


CAMEO_TYPE = 0x0c39b215  # generic scene nodes (CameoObjectDefinitionNode / InstanceNode, weapon pods...)
TRACKS_DAT = 'data/common/data/Gamedata/Tracks.dat'  # exact OBB entry name
WORLDTOUR_DAT = 'data/common/data/Gamedata/WorldTour.dat'  # tables WTEvents, WTChapterInfo, DataValidation
RACERS_DAT = 'data/common/data/Gamedata/Racers.dat'  # the OBB's exact entry name: the overlay replaces by name


def set_column(path, rows, column, value, extra=None):
    """An SSRT table from the OBB with `column` = value in the named rows (tools/ssrt.py; values only), and
    extra = {row: {column: value}} set as well."""
    import layout_learn
    import ssrt
    from sumo_hash import sumo_hash
    head, tables, pool = ssrt.parse(layout_learn.obb().read(path))
    col, done = sumo_hash(column), []
    for row in tables[0].rows:
        if row.name.decode() in rows and row.set(col, value):
            done.append(row.name.decode())
    missing = set(rows) - set(done)
    if missing:
        raise SystemExit('%s: rows without %s: %s' % (path, column, sorted(missing)))
    for name, values in (extra or {}).items():
        row = next(r for r in tables[0].rows if r.name == name.encode())
        for c, v in values.items():
            if isinstance(v, tuple):  # a string column: an offset into this table's own pool (any row's value)
                f = next((f for f in row.fields if f[0] == sumo_hash(c)), None)
                if f is None or not isinstance(f[2], tuple):
                    raise SystemExit('%s: row %s has no string column %s' % (path, name, c))
                f[2] = v
            elif not row.set(sumo_hash(c), v):
                raise SystemExit('%s: row %s has no %s' % (path, name, c))
    return ssrt.pack(head, tables, pool)


def set_wt_events(changes, chapters=()):
    """WorldTour.dat with columns of existing World Tour events changed (values only; numbering untouched).
    New events cannot simply be added: each pamphlet card is a fixed slot in the pamphlet's UI scene bound to one event
    (by SumoToolRefHash), while selection goes by WTChapterEventNum, so an added row took another card's slot and
    shifted every selection by one (device test 2026-10-21). changes: [(row name, {column: value or str})]."""
    import layout_learn
    import ssrt
    from sumo_hash import sumo_hash
    head, tables = ssrt.parse_all(layout_learn.obb().read(WORLDTOUR_DAT))
    for name, values in chapters:  # WTChapterInfo: values only
        row = next(r for r in tables[1][0].rows if r.name == name.encode())
        for col, v in values.items():
            if not row.set(col if isinstance(col, int) else sumo_hash(col), v):
                raise SystemExit('chapter %s has no column %s' % (name, col))
    t, pool = tables[0]
    for name, values in changes:
        row = next(r for r in t.rows if r.name == name.encode())
        for col, v in values.items():
            c = col if isinstance(col, int) else sumo_hash(col)
            f = next(f for f in row.fields if f[0] == c)
            if isinstance(f[2], tuple):  # string column: an existing pool string
                at = pool.find(v.encode() + b'\0')
                if at < 0 or (at and pool[at - 1] != 0):
                    raise SystemExit('string %r not in the WTEvents pool' % v)
                f[2] = ('pool', at)
            else:
                f[2] = sumo_hash(v) if isinstance(v, str) else v
    return ssrt.pack_all(head, tables)


# World Tour = the console's chapters on mobile's pamphlets (owner, 2026-10-23; analysis/wt_console_plan.md).
# Mobile Chp1-5 <- Vita chapters 1-5, Chp6 (Boss Tour) <- Vita 6 (Superstar Showdown); Chp7 (Rivals Tour) dropped.
WT_CONSOLE = True
WT_VITA_CHAPTERS = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}  # mobile chapter <- Vita chapter
WT_DROP_CHAPTERS = ['Chp7']
# slot fields a mobile event keeps (its pamphlet card, numbering, progression and unlock text); every other field comes
# from the mode template (a mobile event of the Vita event's mode, same chapter preferred) and Location / Laps /
# StartVehicle from the Vita event
WT_SLOT_FIELDS = ['Parameter', 'SumoToolRefHash', 'WTChapterNum', 'WTChapterEventNum', 'EventUnlocked', 'EventPlayed',
                  'IsNewEvent', 'DebugMenuIndex', 'Unlock1_Type', 'Unlock1_Item', 'Unlock2_Type', 'Unlock2_Item',
                  'Unlock3_Type', 'Unlock3_Item', 'Unlock4_Type', 'Unlock4_Item', 'Unlock5_Type', 'Unlock5_Item',
                  'CharToUnlock', 'CharLevelToUnlock', 'HowToUnlockDescHash', 'HowToUnlockTitleHash',
                  'CompletedFreeDifficulty']
# chapter rewards (owner: option 1): {chapter: {slot: (type, item)}}; type/item strings are hashed, None = keep, '-' =
# 'default'. Mobile: Chp1-4 slot 1 opens the next chapter, slot 2 a Grand Prix (HandleUnlockGP: chapter N -> GP N),
# Chp5 slot 1 'other' = the ending (HandleUnlockOther: credits + Segabot), slot 5 opens Chp6; Chp6 GP6 (gone) and
# its slot 4 opens Rivals Tour (gone). Characters = the Vita chapter's star-gated ones (Danica not in SAART+).
WT_CHAPTER_REWARDS = {
    'Chp1': {4: ('character', 'amigo')},                        # (was an economy item: the chapter's slots were full)
    'Chp2': {3: ('character', 'shadow')},
    'Chp3': {3: ('character', 'vyse'), 5: ('character', 'nights')},
    'Chp4': {3: ('character', 'pudding'), 5: ('character', 'joemusashi')},
    'Chp5': {1: ('move_to:Chp6', None), 3: ('character', 'gum')},  # the ending moves to Boss Tour (the console finale)
    'Chp6': {1: ('character', 'reala'), 4: ('-', '-')},
}
WT_CHAPTER_REWARDS_LATE = {'Chp5': {1: ('character', 'gilius')}}  # applied after the move above


def wt_vita_order(vch):
    """[Vita WTEvents row] of a Vita chapter's event nodes, by step from the start node (ties: node number)."""
    import ssrt
    from sumo_hash import sumo_hash
    EV, TYPE, STEP = 0x13ff2cdb, 0xf1bbd971, 0x331136a5
    evs = {}
    for t, p in ssrt.parse_all(vita_pack.read_file(VITA, 'gamedata/wtevents.dat'))[1]:
        for r in t.rows:
            evs[sumo_hash(r.name.decode())] = (r, p)
    nodes = [r for r in ssrt.parse_all(vita_pack.read_file(VITA, 'gamedata/wtchapter%d.dat' % vch))[1][1][0].rows
             if r.get(TYPE) == sumo_hash('Event')]
    nodes.sort(key=lambda r: (r.get(STEP) or 0, int(r.name.decode().split('_N')[1])))
    return [evs[n.get(EV)] for n in nodes]


# World Tour mode data (GameModeData\<mode>\<Track>_Data\<Track>_Data, GameDatabase::SetupGameModeData): the OBB has
# every console event's (mode, track) except these. Samba Studios (Vita samba, SAART+ classic_d) gets the Vita's own
# versus / battle race data (the OBB's Classic_D_Data there belongs to the Classic D course); Sunshine Tour's (samba
# folder) Overtake data sits misfiled in the OBB under Overtake/Samba/ and is copied to Overtake/Samba_Data/.
WT_MODE_CONVERT = [('versus', 'Versus', 'samba', 'Classic_D'), ('battlerace', 'BattleRace', 'samba', 'Classic_D'),
                   # Billy Hatcher's Versus (World Tour event 51, DLC1_Versus_1; owner, 2026-11-20: crashed at its start every
                   # time - bus error at guest 0 in ciOSStartGame::WorldTourStart): the OBB's BillyHatcher_Data is a mobile
                   # leftover for a course mobile never shipped (36 resources, no weapon pods); the Vita's own (37: + 2
                   # WeaponPodDefinitionNode) matches the Vita course SAART+ runs
                   ('versus', 'Versus', 'billyhatcher', 'BillyHatcher')]
# ... and the mobile tracks rebuilt from the Vita take the Vita's own mode data wherever mobile has that (mode, track):
# mobile's were built against mobile's sector (PVS) data, which the Vita geometry replaced (Shinobi: 86052 vs 83072
# bytes), so their models were culled - Shinobi's Boost Race (World Tour event 15) drew no boost pad at all, only the
# pads' run-time light (owner, 2026-10-29). 46 pairs (wt_vita_mode_pairs); Vita-only ones are not added.
WT_VITA_MODES = ['battlerace', 'boostrace', 'hotlap', 'overtake', 'ringrace', 'versus', 'boostchallenge']


# Tracks that keep mobile's own mode data (TEST, owner 2026-11-01): Graffiti City froze on its loading screen at every
# race start - a worker thread jumped into the middle of a function (0x6d374c) through a bad function pointer and
# looped forever (hang_20261101_182805: r6 0x178 in a 4-wheel loop); its Vita mode data (Oct 29) is the most recent
# change to what that track loads.
WT_MOBILE_MODE_TRACKS = set()  # (was {'jetsetradio'}: still froze with mobile's mode data - not the cause)


# Ring race timing (owner, 2026-11-09: Afterburner's ring race - not enough time to reach the next checkpoint even on easy,
# 'seconds ticking faster than seconds'). Each World Tour event names its tuning sheet (WTEvents column 0x450d94d3);
# the converted ring races pointed at mobile's numbered sheets (Afterburner at RingRace_3_Tuning, tuned for another
# mobile track and mobile's layout) while their rings are the Vita's (WT_VITA_MODES), whose own per-track sheets give
# each checkpoint more time (Afterburner class C: 42 s start, 27 s per checkpoint vs 35 / 22). Each ring-race event now
# gets its own sheet in mobile's RingRace_Tuning.dat (same 12 columns; names kept, so the file's 8 tables stay) filled
# with the Vita's values for its track: {World Tour location: (mobile sheet, Vita sheet)}.
RR_TUNING_DAT = 'data/common/data/Gamedata/RingRace_Tuning.dat'
RR_TUNING_COL = 0x450d94d3
RR_EVENT_SHEETS = {'skysanctuary': ('SkySanctuary_RR_Tuning', 'SkySanctuary_RR_Tuning'),
                   'skiesofarcadia': ('FUTURE_Skies_RR_Tuning', 'Skies_RR_Tuning'),
                   'nights': ('FUTURE_Nights_RR_Tuning', 'Nights_RR_Tuning'),
                   'panzerdragoon': ('RingRace_2_Tuning', 'Panzer_RR_Tuning'),
                   'goldenaxe': ('RingRace_4_Tuning', 'GoldenAxe_RR_Tuning'),
                   'afterburner': ('RingRace_3_Tuning', 'AfterBurner_RR_Tuning')}


# ... and every other mode with per-event sheets (owner, 2026-11-09: 'double check timings for other event types'): the
# converted events used mobile's numbered sheets, tuned for other mobile events and tracks and shared between events
# (Drift Challenge on House of the Dead: 60 where the Vita's own event has 30; Versus 25 vs 10; Pursuit 7 / 8 vs 4).
# Each converted event now gets a sheet of its own in its mode's mobile file (mobile's table names kept: the files keep
# their tables), filled with the sheet of the Vita event it came from (same mode, same track; samba / classic_d swapped
# as TRACK_RENAMES / TRACK_REPLACES), string columns included. Events without a Vita original keep their sheet.
EVENT_TUNING_MODES = ['RingRace', 'Versus', 'BoostChallenge', 'DriftChallenge', 'Overtake', 'Pursuit', 'HotLapWT', 'BattleRace']


# ... from the PC build's tables (owner, 2026-11-09: Shibuya Downtown's drift challenge gave 15 s where the PC gives 9;
# the Vita's Expert time is 16 s, the PC's 10). Same 58 events and sheet names as the Vita (wtevents.dat identical);
# the PC rebalanced Drift Challenge (tighter Medium / Expert), Boost Challenge (tighter checkpoints), Ring Race (a little
# more time per checkpoint on some tracks) and Pursuit; Versus / Overtake / Hot Lap / Battle Race are the same.
# The PC tables have mobile's columns (checked per mode).
TUNING_FROM = os.path.join(ROOT, 'pc_data')


def event_tuning(wt):
    """(WorldTour.dat with each converted event's tuning sheet set, {tuning file: data})."""
    import ssrt
    import layout_learn
    from sumo_hash import sumo_hash
    obb = layout_learn.obb()
    names = [r.name.decode() for t, p in ssrt.parse_all(obb.read(TRACKS_DAT))[1] for r in t.rows]
    names += ['samba', 'classic_d', 'nights', 'skiesofarcadia', 'billyhatcher', 'burningrangers', 'monkeyball',
              'houseofthedead', 'classic_b', 'asnfinale']
    track = {}
    for n in names:
        track[sumo_hash(n)] = n.lower()
        track[sumo_hash(n.lower())] = n.lower()
    to_vita = {'samba': 'classic_d', 'classic_d': 'samba'}  # SAART+ folder -> the Vita's track (TRACK_RENAMES / _REPLACES)
    mode_hash = {sumo_hash(m) for m in EVENT_TUNING_MODES + ['SingleRace', 'BoostRace', 'Knockout', 'HotlapWT']}

    def sheet_field(r):
        return next((f for f in r.fields if f[0] == RR_TUNING_COL and isinstance(f[2], tuple)), None)

    def text(pool, f):
        return pool[f[2][1]:pool.index(b'\0', f[2][1])].decode()

    def key(r):
        vals = [f[2] for f in r.fields]
        m = next((v for v in vals if isinstance(v, int) and v in mode_hash), None)
        t = next((track[v] for v in vals if isinstance(v, int) and v in track), None)
        return m, t
    vhead, vtabs = ssrt.parse_all(vita_pack.read_file(TUNING_FROM, 'gamedata/wtevents.dat'))
    vita_sheet = {}
    for t, p in vtabs:
        for r in t.rows:
            f = sheet_field(r)
            if f is not None and text(p, f) != 'Default':
                vita_sheet.setdefault(key(r), []).append(text(p, f))
    files = {}  # mode -> (mobile path, head, tables, vita tables by name)
    for mode in EVENT_TUNING_MODES:
        path = 'data/common/data/Gamedata/%s_Tuning.dat' % mode
        mh, mt = ssrt.parse_all(obb.read(path))
        vt = {t.name.decode().lower(): t for t, p in ssrt.parse_all(vita_pack.read_file(TUNING_FROM, 'gamedata/%s_tuning.dat' % mode.lower()))[1]}
        files[mode] = (path, mh, [(t, bytearray(p)) for t, p in mt], vt)
    owner = {}  # mobile sheet name -> mode
    for mode, (path, mh, mt, vt) in files.items():
        for t, p in mt:
            owner[t.name.decode()] = mode
    head, tables = ssrt.parse_all(wt)
    out_tables, plan = [], []
    for t, pool in tables:
        pool = bytearray(pool)
        if t.name == b'WTEvents':
            events = []
            for r in t.rows:
                f = sheet_field(r)
                cur = text(pool, f) if f is not None else 'Default'
                mode = owner.get(cur)
                if mode is None:
                    continue
                m, loc = key(r)
                cands = vita_sheet.get((m, to_vita.get(loc, loc)), [])
                vs = cands[0] if len(cands) == 1 else None
                if len(cands) > 1:
                    print('event %s: %d Vita events of its mode on %s, sheet left as it is' % (r.name.decode(), len(cands), loc))
                events.append((r, f, mode, cur, vs, loc))
            for mode in files:  # sheets: events without a Vita original keep theirs; the rest take the free ones in order
                mine = [e for e in events if e[2] == mode]
                kept = {e[3] for e in mine if e[4] is None or e[4].lower() not in files[mode][3]}
                free = [t.name.decode() for t, p in files[mode][2] if t.name.decode() not in kept]
                todo = [e for e in mine if e[4] is not None and e[4].lower() in files[mode][3]]
                if len(todo) > len(free):
                    raise SystemExit('%s: %d events for %d free sheets' % (mode, len(todo), len(free)))
                for e, sheet in zip(todo, free):
                    r, f, _m, cur, vs, loc = e
                    k = sheet.encode() + b'\0'
                    at = 0 if pool.startswith(k) else pool.find(b'\0' + k)
                    if at < 0:
                        at = len(pool)
                        pool += k
                    elif not pool.startswith(k):
                        at += 1
                    f[2] = ('pool', at)
                    plan.append((mode, sheet, vs))
                    print('event %s (%s, %s): sheet %s <- Vita %s (was %s)' % (r.name.decode(), mode, loc, sheet, vs, cur))
        out_tables.append((t, bytes(pool)))
    wt = ssrt.pack_all(head, out_tables)
    out = {}
    for mode, (path, mh, mt, vt) in files.items():
        fills = {sheet: vs for m, sheet, vs in plan if m == mode}
        if not fills:
            continue
        for t, p in mt:
            vs = fills.get(t.name.decode())
            if vs is None:
                continue
            src = vt[vs.lower()]
            vpool = next(pp for tt, pp in ssrt.parse_all(vita_pack.read_file(TUNING_FROM, 'gamedata/%s_tuning.dat' % mode.lower()))[1] if tt is src or tt.name == src.name)
            srows = {r.name: r for r in src.rows}
            for r in t.rows:
                sr = srows.get(r.name)
                if sr is None:
                    continue
                if [f[0] for f in sr.fields] != [f[0] for f in r.fields]:
                    raise SystemExit('%s %s row %s: columns differ' % (mode, t.name.decode(), r.name.decode()))
                for f, g in zip(r.fields, sr.fields):
                    if isinstance(g[2], tuple):  # a string: the Vita's text in this table's pool
                        k = vpool[g[2][1]:vpool.index(b'\0', g[2][1]) + 1]
                        at = 0 if p.startswith(k) else p.find(b'\0' + k)
                        if at < 0:
                            at = len(p)
                            p += k
                        elif not p.startswith(k):
                            at += 1
                        f[2] = ('pool', at)
                    else:
                        f[2] = g[2]
        out[path] = ssrt.pack_all(mh, [(t, bytes(p)) for t, p in mt])
    out = versus_rival_substitutes(out)
    return wt, out


# Versus rivals not in SAART+ (owner, 2026-11-20: World Tour event 51, Billy Hatcher Versus, crashed at its start every time):
# GameDatabase::SetupVersusData reads each Versus_<n>_Tuning sheet's Round_<k>_rival columns (racer hashes, per class row) and
# ciOSStartGame::WorldTourStart looks each up with GameDatabase::GetRacer - the PC's Versus_6 sheet (event 51's, event_tuning)
# names danicapatrick, dropped from SAART+ (2026-10-22): GetRacer gave 0 and the start read guest address 0. Such rivals are
# replaced: {racer: substitute}.
VERSUS_RIVAL_SUBSTITUTES = {'danicapatrick': 'beat'}


def versus_rival_substitutes(files):
    import ssrt
    from sumo_hash import sumo_hash
    path = 'data/common/data/Gamedata/Versus_Tuning.dat'
    if path not in files:
        return files
    rival = {sumo_hash('Round_%d_rival' % k) for k in range(1, 9)}
    swap = {sumo_hash(a): sumo_hash(b) for a, b in VERSUS_RIVAL_SUBSTITUTES.items()}
    head, tables = ssrt.parse_all(files[path])
    n = 0
    for t, p in tables:
        for r in t.rows:
            for f in r.fields:
                if f[0] in rival and isinstance(f[2], int) and f[2] in swap:
                    f[2] = swap[f[2]]
                    n += 1
    print('Versus rivals not in SAART+ replaced: %d (%s)' % (n, ', '.join('%s -> %s' % kv for kv in VERSUS_RIVAL_SUBSTITUTES.items())))
    files = dict(files)
    files[path] = ssrt.pack_all(head, tables)
    return files


# World Tour payouts on Hard and Expert x2 (owner, 2026-11-09): Rings_Hard_1st 1500 -> 3000, Rings_Expert_1st 1800 ->
# 3600 (the only ring payout of those classes: GetWTRingsStarsWon 0x4c199c, analysis/ring_payouts.md)
WT_PAYOUT_SCALE = {'Rings_Hard_1st': 2, 'Rings_Expert_1st': 2}


def wt_payouts(wt):
    import ssrt
    from sumo_hash import sumo_hash
    head, tables = ssrt.parse_all(wt)
    n = 0
    for t, pool in tables:
        if t.name != b'WTEvents':
            continue
        for r in t.rows:
            for col, k in WT_PAYOUT_SCALE.items():
                f = next((f for f in r.fields if f[0] == sumo_hash(col)), None)
                if f is None or isinstance(f[2], tuple):
                    raise SystemExit('World Tour event %s: no %s' % (r.name.decode(), col))
                f[2] = f[2] * k
            n += 1
    print('World Tour payouts: %s x2 on %d events' % (' / '.join(WT_PAYOUT_SCALE), n))
    return ssrt.pack_all(head, tables)


# Timed events: every difficulty drives about 12 % faster since 2026-12-26 (runtime/overrides.cpp class_speeds), so all the
# time they give is 12 % less (owner, same day), the mobile tour's sheets included. Time earned on the way counts as well:
# it is most of what these events give. Pursuit's 700 s never runs out and Versus / Hot Lap / Battle Race have no limit of
# this kind: unchanged.
EVENT_TIME = 0.88
EVENT_TIME_COLS = {'RingRace': ['Initial_Time', 'Checkpoint_TimeAdd'],
                   'BoostChallenge': ['CheckpointTime_%d' % i for i in range(1, 11)],
                   'DriftChallenge': ['time_limit', 'ZonetimePerStep'],
                   'Overtake': ['Time_Limit', 'Time_Bonus_Link']}


def shorter_limits(tuning):
    """{tuning file: data} with the time columns of EVENT_TIME_COLS times EVENT_TIME (whole seconds stay whole)."""
    import ssrt
    from sumo_hash import sumo_hash
    out = dict(tuning)
    for mode, cols in EVENT_TIME_COLS.items():
        path = 'data/common/data/Gamedata/%s_Tuning.dat' % mode
        head, tables = ssrt.parse_all(out[path])
        want, n = {sumo_hash(c) for c in cols}, 0
        for t, pool in tables:
            for r in t.rows:
                for f in r.fields:
                    if f[0] not in want:
                        continue
                    if f[1] == 0xa45c088e:  # float, kept as its bits
                        v = struct.unpack('<f', struct.pack('<I', f[2]))[0]
                        f[2] = struct.unpack('<I', struct.pack('<f', v * EVENT_TIME))[0]
                    else:
                        f[2] = round(f[2] * EVENT_TIME)
                    n += 1
        if n != len(cols) * sum(len(t.rows) for t, p in tables):
            raise SystemExit('%s: %d time values' % (mode, n))
        out[path] = ssrt.pack_all(head, tables)
        print('%s: %d time values x %.2f' % (mode, n, EVENT_TIME))
    return out


# Mobile Tour (owner, 2026-11-09; analysis/mobile_tour.md): mobile's own World Tour - its 7 pamphlets and 80 events in
# order, Rivals Tour included - as two more WorldTour.dat tables the runtime swaps in (runtime/mobile_tour.cpp). Rows are
# renamed (events M_<name>, chapters MChp1..7) so their progress never mixes with the console tour's (saves match by
# row hash). Chapters keep only their next-pamphlet unlock (no characters, cups, stickers ...); every chapter listed.
# Each event's tuning sheet: a copy of mobile's original sheet as M_<sheet> (event_tuning refilled the originals for the
# console events); until 2026-11-20 a mobile event of a console event's mode and track took that console event's sheet. Card labels and numbering are mobile's own (EVENT 1..60, the add-on tours 1..10);
# DebugMenuIndex = table position. Payouts as the console tour's (wt_payouts).
MOBILE_TOUR_EVENTS, MOBILE_TOUR_CHAPTERS = 'WTEventsMobile', 'WTChapterInfoMobile'


def mobile_tour(wt, tuning):
    """(WorldTour.dat + the mobile tour tables, tuning files + the M_ sheets): `wt` the console WorldTour.dat being
    written, `tuning` event_tuning's {path: data} (files not in it are read from the OBB)."""
    import ssrt
    import layout_learn
    from sumo_hash import sumo_hash
    H = sumo_hash
    obb = layout_learn.obb()
    (mev, mpool), (mch, mcpool) = ssrt.parse_all(obb.read(WORLDTOUR_DAT))[1][:2]
    mpool = bytearray(mpool)
    tracks = [r.name.decode() for t, p in ssrt.parse_all(obb.read(TRACKS_DAT))[1] for r in t.rows]
    track = {}
    for n in tracks:
        track[H(n)] = n.lower()
        track[H(n.lower())] = n.lower()

    def text(pool, v):
        return pool[v[1]:pool.index(b'\0', v[1])].decode()

    def put(pool, s):
        k = s.encode() + b'\0'
        at = 0 if pool.startswith(k) else pool.find(b'\0' + k)
        if at < 0:
            at = len(pool)
            pool += k
        elif not pool.startswith(k):
            at += 1
        return ('pool', at)
    # the console tour's sheet per (mode, track)
    head, tables = ssrt.parse_all(wt)
    (cev, cpool) = tables[0]
    console_sheet = {}
    for r in cev.rows:
        f = r.get(RR_TUNING_COL)
        if isinstance(f, tuple):
            console_sheet[(r.get(H('EventType')), track.get(r.get(H('Location'))))] = text(cpool, f)
    sheet_file = {}  # sheet name -> tuning file path (mobile's)
    for mode in EVENT_TUNING_MODES:
        path = 'data/common/data/Gamedata/%s_Tuning.dat' % mode
        for t, p in ssrt.parse_all(obb.read(path))[1]:
            sheet_file[t.name.decode()] = path
    copies = {}  # path -> {original sheet name}
    rows, kept, copied = [], 0, 0
    for k, r in enumerate(mev.rows):
        name = 'M_' + r.name.decode()
        fields = [list(f) for f in r.fields]
        row = ssrt.Row(H(name), name.encode(), fields)
        row.set(H('Parameter'), put(mpool, name))
        row.set(H('DebugMenuIndex'), k)
        for c in ('Unlock%d_Type', 'Unlock%d_Item'):
            for j in range(1, 6):
                row.set(H(c % j), H('default'))
        f = row.get(RR_TUNING_COL)
        sheet = text(mpool, f) if isinstance(f, tuple) else 'Default'
        pair = (row.get(H('EventType')), track.get(row.get(H('Location'))))
        if sheet != 'Default':
            # (owner, 2026-11-20: "make sure mobile tour uses the mobile timings" - the events sharing a console event's mode
            # and track took that event's PC sheet; now every Mobile Tour event keeps mobile's own values, M_<sheet>)
            if sheet in sheet_file:
                copies.setdefault(sheet_file[sheet], set()).add(sheet)
                row.set(RR_TUNING_COL, put(mpool, 'M_' + sheet))
                copied += 1
            else:
                raise SystemExit('mobile tour %s: tuning sheet %s in no tuning file' % (name, sheet))
        rows.append(row)
    for col, scale in WT_PAYOUT_SCALE.items():
        for row in rows:
            row.set(H(col), row.get(H(col)) * scale)
    ev_table = ssrt.Table(H(MOBILE_TOUR_EVENTS), MOBILE_TOUR_EVENTS.encode(), mev.extra, rows)
    mcpool = bytearray(mcpool)
    chapters = []
    for k, r in enumerate(mch.rows):
        name = 'MChp%d' % (k + 1)
        row = ssrt.Row(H(name), name.encode(), [list(f) for f in r.fields])
        row.set(H('Parameter'), put(mcpool, name))
        row.set(H('IsAvailable'), 1)
        nxt = 'mchp%d' % (k + 2)
        slot = 1
        for j in range(1, 6):
            row.set(H('Unlock%d_Type' % j), H('default'))
            row.set(H('Unlock%d_Item' % j), H('default'))
        if k + 1 < len(mch.rows):  # the next pamphlet only
            row.set(H('Unlock%d_Type' % slot), H('chapter'))
            row.set(H('Unlock%d_Item' % slot), H(nxt))
        chapters.append(row)
    ch_table = ssrt.Table(H(MOBILE_TOUR_CHAPTERS), MOBILE_TOUR_CHAPTERS.encode(), mch.extra, chapters)
    tables = tables + [(ev_table, bytes(mpool)), (ch_table, bytes(mcpool))]
    wt = ssrt.pack_all(ssrt.with_tables(head, tables), tables)
    out = dict(tuning)
    for path, names in copies.items():
        h2, t2 = ssrt.parse_all(out.get(path) or obb.read(path))
        orig = {t.name.decode(): (t, p) for t, p in ssrt.parse_all(obb.read(path))[1]}
        for n in sorted(names):
            t, p = orig[n]
            t2.append((ssrt.Table(H('M_' + n), ('M_' + n).encode(), t.extra, t.rows), p))
        out[path] = ssrt.pack_all(ssrt.with_tables(h2, t2), t2)
    print('Mobile Tour: %d events in %d pamphlets; tuning: %d console sheets, %d original mobile sheets (%d copies in %d files)'
          % (len(rows), len(chapters), kept, copied, sum(len(v) for v in copies.values()), len(copies)))
    return wt, out


def wt_vita_mode_pairs():
    """[(vita mode, mobile mode, vita track, stem, the mobile file path with %s for cpu / gpu)]: the mobile file's own
    spelling (folder case varies - AfterBurner, OutRun - and some are <name>_Data.etc.cpu.sao)."""
    import layout_learn
    low = {}
    for n in layout_learn.obb().namelist():
        low.setdefault(n.lower(), n)
    out = []
    for tr in VITA_REPLACED_TRACKS:
        if tr in WT_MOBILE_MODE_TRACKS:
            continue
        stem = TRACK_REPLACES[tr][1]
        for vm in WT_VITA_MODES:
            if not vita_pack.find(VITA, 'gamemodes/gamemodedata/%s/%s_data/%s_data.mux.svt' % (vm, tr, tr)):
                continue
            for suf in ('.cpu.sao', '.etc.cpu.sao'):
                hit = low.get(('data/hd/data/gamemodes/gamemodedata/%s/%s_data/%s_data%s' % (vm, stem, stem, suf)).lower())
                if hit:
                    out.append((vm, hit.split('/GameModeData/')[1].split('/')[0], tr, stem, hit[:-len('cpu.sao')] + '%s.sao'))
                    break
    return out


WT_MODE_COPY = [('data/hd/data/gamemodes/GameModeData/Overtake/Samba/Samba_Data.etc.%s.sao',
                 'data/hd/data/gamemodes/GameModeData/Overtake/Samba_Data/Samba_Data.etc.%s.sao')]


def wt_mode_files(conv):
    """{OBB entry: data} for WT_MODE_CONVERT / WT_MODE_COPY."""
    import layout_learn
    obb = layout_learn.obb()
    out = {}
    jobs = [(vm, m, vt, n, 'data/hd/data/gamemodes/GameModeData/%s/%s_Data/%s_Data.%%s.sao' % (m, n, n))
            for vm, m, vt, n in WT_MODE_CONVERT] + wt_vita_mode_pairs()
    for vmode, mode, vtrack, name, base in jobs:
        s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'gamemodes/gamemodedata/%s/%s_data/%s_data.mux.svt' % (vmode, vtrack, vtrack)))
        # the star-coin pick-up points dropped here too (owner, 2026-12-01: Sky Sanctuary's Boost Challenge "still had those
        # collectable star coins" - the tracks' filter never saw the mode scenes)
        allres = vc.read_scene(s[0], b'')
        keep = {k for k, r in enumerate(allres)
                if not (r.type == STAR_POD_TYPE and r.payload[368:372] == struct.pack('<I', STAR_POD_MESSAGE))}
        if len(keep) != len(allres):
            conv.report['star-coin pick-up points dropped (mode data)'] += len(allres) - len(keep)
        res = conv.convert(s[0], s[1], keep=keep)
        tmp = os.path.join(ROOT, 'out', 'tmp')
        os.makedirs(tmp, exist_ok=True)
        vc.write_scene(res, os.path.join(tmp, 'mc'), os.path.join(tmp, 'mg'))
        out[base % 'cpu'] = open(os.path.join(tmp, 'mc'), 'rb').read()
        out[base % 'gpu'] = open(os.path.join(tmp, 'mg'), 'rb').read()
    for src, dst in WT_MODE_COPY:
        for part in ('cpu', 'gpu'):
            out[dst % part] = obb.read(src % part)
    print('World Tour mode data:', sorted(n.split('GameModeData/')[1] for n in out))
    return out


def wt_unlock_all(wt):
    """Testing: every event unlocked and every chapter open + played (see WT_TEST_UNLOCK_ALL)."""
    import ssrt
    from sumo_hash import sumo_hash
    head, tables = ssrt.parse_all(wt)
    for r in tables[0][0].rows:
        r.set(sumo_hash('EventUnlocked'), 1)
    for r in tables[1][0].rows:
        r.set(0xa35d16a4, 1)
        r.set(sumo_hash('Played'), 1)
    return ssrt.pack_all(head, tables)


def console_world_tour():
    """WorldTour.dat with the console chapters on the mobile pamphlets (see WT_* above)."""
    import layout_learn
    import ssrt
    from sumo_hash import sumo_hash
    obb = layout_learn.obb()
    head, tables = ssrt.parse_all(obb.read(WORLDTOUR_DAT))
    (ev, pool), (ch, cpool) = tables[0], tables[1]
    pool = bytearray(pool)
    track_rows = {r.name.decode(): r for t, p in ssrt.parse_all(obb.read(TRACKS_DAT))[1] for r in t.rows}
    track_pool = {r.name.decode(): p for t, p in ssrt.parse_all(obb.read(TRACKS_DAT))[1] for r in t.rows}
    by_hash = {sumo_hash(n): n for n in track_rows}
    H = lambda name: sumo_hash(name)

    def sval(r, p, col):
        v = r.get(H(col))
        return p[v[1]:p.index(b'\0', v[1])].decode() if isinstance(v, tuple) else v

    def pool_str(text):  # an existing pool string (case-insensitive match), else appended
        for m in re.finditer(rb'(?<=\0)[^\0]+(?=\0)', b'\0' + bytes(pool)):
            if m.group(0).decode('latin-1').lower() == text.lower():
                return ('pool', m.start() - 1)
        at = len(pool)
        pool.extend(text.encode() + b'\0')
        return ('pool', at)
    slots = {}
    for r in ev.rows:
        slots.setdefault(r.get(H('WTChapterNum')), []).append(r)
    for v in slots.values():
        v.sort(key=lambda r: r.get(H('WTChapterEventNum')))
    keep = {H(c) for c in WT_SLOT_FIELDS}
    new_rows, report = [], []
    chap_num = {r.name.decode(): k + 1 for k, r in enumerate(ch.rows)}
    for mch, vch in sorted(WT_VITA_CHAPTERS.items()):
        order = wt_vita_order(vch)
        if len(order) > len(slots[mch]):
            raise SystemExit('Chp%d: %d Vita events, only %d pamphlet cards' % (mch, len(order), len(slots[mch])))
        for slot, (vr, vp) in zip(slots[mch], order):
            etype = vr.get(H('EventType'))  # a mode name hash, the same in both builds (SingleRace 0x5508f8c7 ...)
            tmpls = [r for r in ev.rows if r.get(H('EventType')) == etype]
            if not tmpls:
                raise SystemExit('no mobile event of mode %s' % etype)
            tmpl = min(tmpls, key=lambda r: abs(r.get(H('WTChapterNum')) - mch))
            vt = by_hash.get(vr.get(H('Location')))
            row = VITA_GP_TRACK.get(vt, vt)
            if row not in track_rows:
                raise SystemExit('%s: Vita track %r has no SAART+ row' % (vr.name.decode(), vt))
            veh = (sval(vr, vp, 'StartVehicle') or 'default')
            if veh.lower() == 'default':
                veh = track_start_vehicle(row)  # the track's race start vehicle (Tracks.dat), as mobile's events
            fields = []
            for c, ty, val in tmpl.fields:
                if c in keep:
                    val = slot.get(c)
                elif c == H('Location'):
                    val = H(row)
                elif c == H('Laps'):
                    val = vr.get(H('Laps'))
                elif c == START_VEHICLE:
                    val = pool_str(veh.capitalize())
                fields.append([c, ty, val])
            new_rows.append(ssrt.Row(slot.hash, slot.name, fields))
            report.append('Chp%d %-18s <- %-17s %-10x %-18s laps %s %s' % (mch, slot.name.decode(), vr.name.decode(), etype, row,
                                                                       vr.get(H('Laps')), veh))
    # DebugMenuIndex = the event's position in the table (owner, 2026-11-09: RESUME WORLD TOUR jumped many events ahead,
    # into the locked Boss Tour; event numbers 28 -> 31, 40 -> 45). The slots kept mobile's numbers, with gaps where a
    # console chapter has fewer events than mobile's; the profile saves the current event's DebugMenuIndex
    # (cASNProfile::OnSave2 stores EventInfo +0x148 at profile +0x608) and OnLoad2 hands it to
    # cFrontEndManager::WorldTourSetCurrent, which indexes the events in table order (GameDatabase::SetupWorldTourData).
    for k, r in enumerate(new_rows):
        if not r.set(H('DebugMenuIndex'), k):
            raise SystemExit('%s: no DebugMenuIndex' % r.name.decode())
    # ... and the card label (SumoToolRefHash: the key of an 'EVENT n' line in iOSCommonStrings) from the mobile slot with
    # that number (owner, 2026-11-09: still numbered 28 -> 31 -> ..); the Boss Tour continues the count (EVENT 49..58;
    # owner: 'inline with the rest' - mobile restarts its add-on chapters at EVENT 1). Mobile's chapters 1-5 have EVENT 1..60.
    mobile_label = {r.get(H('DebugMenuIndex')): r.get(H('SumoToolRefHash')) for r in ev.rows
                    if r.get(H('WTChapterNum')) <= 5}
    for k, r in enumerate(new_rows):
        if k not in mobile_label or not r.set(H('SumoToolRefHash'), mobile_label[k]):
            raise SystemExit('%s: no EVENT %d label' % (r.name.decode(), k + 1))
    new_ev = ssrt.Table(ev.hash, ev.name, ev.extra, new_rows)
    # chapters: rewards, Rivals Tour dropped
    rows = [r for r in ch.rows if r.name.decode() not in WT_DROP_CHAPTERS]
    by_name = {r.name.decode(): r for r in rows}
    for stage in (WT_CHAPTER_REWARDS, WT_CHAPTER_REWARDS_LATE):
        for name, slots_ in stage.items():
            r = by_name[name]
            for k, (typ, item) in slots_.items():
                tcol, icol = H('Unlock%d_Type' % k), H('Unlock%d_Item' % k)
                if typ.startswith('move_to:'):
                    dst = by_name[typ.split(':')[1]]
                    free = next(j for j in range(1, 6) if dst.get(H('Unlock%d_Type' % j)) in (H('default'), None))
                    dst.set(H('Unlock%d_Type' % free), r.get(tcol))
                    dst.set(H('Unlock%d_Item' % free), r.get(icol))
                    r.set(tcol, H('default'))
                    r.set(icol, H('default'))
                    continue
                r.set(tcol, H('default') if typ == '-' else H(typ))
                if item is not None:
                    r.set(icol, H('default') if item == '-' else H(item))
    tables[0] = (new_ev, bytes(pool))
    tables[1] = (ssrt.Table(ch.hash, ch.name, ch.extra, rows), cpool)
    for line in report:
        print('  WT', line)
    print('World Tour: console chapters on the pamphlets, %d events, chapters %s dropped' % (len(new_rows), WT_DROP_CHAPTERS))
    return ssrt.pack_all(head, tables)


START_VEHICLE = 3128510029  # WTEvents column read as StartVehicle (EventInfo::Populate 0x4d32fc): 'Car' / 'Boat' / 'Plane'
# Owner's test entry: the 5th Sunshine Tour event (SingleRace_1, a 3-lap race against the AI, normally Samba) on
# Monkey Ball, starting as a boat (as Tracks.dat's Monkey Ball row), unlocked.
WT_TEST_EVENTS = [('SingleRace_1', {'Location': 'monkeyball', 'EventUnlocked': 1, START_VEHICLE: 'Boat'})]
# P4 track tests (2026-10-22): World Tour events moved to the new tracks, unlocked, starting in Tracks.dat's vehicle;
# Monkey Ball (verified) leaves the list.
# batch 1 again (2026-10-23): the tracks the owner has not seen with the new lighting / water (batch 2 -- Samba Studios,
# NiGHTS, Classic B, Monkey Ball -- tested and approved). Same slots as the verified batch 1 (commit 415cd29).
WT_TRACK_TESTS = [('SingleRace_1', 'billyhatcher'), ('SingleRace_2', 'burningrangers'), ('HotlapWT_1', 'skiesofarcadia'),
                  ('DriftChallenge_1', 'houseofthedead'), ('Versus_1', 'classic_d')]
# chapter 1 slots (chapters 2-4's events stayed locked even with Unlocked / Played / EventUnlocked set); each slot's
# mode has game mode data for its track in the OBB (GameModeData/<mode>/<Track>_Data). Batch 1 (verified 2026-10-22):
# billyhatcher, burningrangers, skiesofarcadia, houseofthedead, classic_d (as Samba). Batch 2: samba (Samba Studios,
# 'classic_d' row), nights, classic_b.
# Chapter::Populate 0x4d3a64: 'Unlocked' (a35d16a4) -> +8 (chapter listed / pamphlet opens), 'Played' -> +9; the
# event cards (SetupAccordionForWorldTour 0x4adcb0) are locked while the chapter is not Played or the event's
# EventUnlocked (+0x11c) is 0 (Unlocked alone: pamphlets opened, every event locked, owner 2026-10-22)
WT_OPEN_CHAPTERS = [(c, {'Unlocked': 1, 'Played': 1}) for c in ('Chp2', 'Chp3', 'Chp4')]
# testing (owner, 2026-10-23: look at every event): chapters 2-7 open and every event unlocked. A card is locked while
# its EventInfo +0x11c is 0 (EventInfo::Populate: column EventUnlocked) or its chapter's +9 (Played) is 0
# (SetupAccordionForWorldTour 0x4adcb0); cASNProfile::OnLoad2 only ever sets those from the save, never clears them, so
# the data values hold. Set False to restore the progression.
WT_TEST_UNLOCK_ALL = False  # owner, 2026-10-24: progression relocked (was True for testing)
if WT_TEST_UNLOCK_ALL:
    WT_OPEN_CHAPTERS = [(c, {'Unlocked': 1, 'Played': 1}) for c in ('Chp2', 'Chp3', 'Chp4', 'Chp5', 'Chp6', 'Chp7')]
NEW_TRACKS = ['monkeyball', 'billyhatcher', 'burningrangers', 'classic_b', 'classic_d', 'houseofthedead', 'nights',
              'skiesofarcadia', 'samba']
# The mobile game's own tracks, rebuilt from the Vita's (owner, 2026-10-24: Vita geometry, textures, lighting and
# water on every track): TRACK_REPLACES below. Same folder names on both; mobile 'samba' is the Vita's classic_d.
VITA_REPLACED_TRACKS = ['afterburner', 'allstarfinale', 'classic_a', 'classic_c', 'goldenaxe', 'jetsetradio', 'outrun',
                        'panzerdragoon', 'seasidehill2', 'shinobi', 'skysanctuary', 'starlightcarnival']
NEW_TRACKS += VITA_REPLACED_TRACKS


def track_start_vehicle(track):
    import layout_learn
    import ssrt
    head, tables, pool = ssrt.parse(layout_learn.obb().read(TRACKS_DAT))
    row = next(r for r in tables[0].rows if r.name == track.encode())
    v = row.get(START_VEHICLE)
    return pool[v[1]:pool.index(b'\0', v[1])].decode()


# scene node types no mobile track uses (absent from all 13 Android track scenes; converted only by the generic node
# rule): GI volume + GI camera volume, Tonemapper (console colour grading), Shadow settings, shadow-caster entity.
# Dropped like the mobile tracks did (black racers, 2026-10-21; owner test pending).
MOBILE_ABSENT_TYPES = {0x08178833, 0x0ee4e33c, 0x0b834868, 0x0c8d6b23, 0x0768a066}
PARTICLE_STYLE_TYPE = 0x0e090cf7  # SeDefinitionParticleStyle
SHARED_SCENES = ('data/hd/data/weapons/weapons.etc.cpu.sao', 'data/hd/data/genericfx/genericfx.etc.cpu.sao')
_shared = None


def shared_scene_resources():
    global _shared
    if _shared is None:
        import layout_learn
        z = layout_learn.obb()
        names = {n.lower(): n for n in z.namelist()}
        _shared = {(r.type, r.name_hash) for p in SHARED_SCENES for r in vc.read_scene(z.read(names[p]), b'')}
    return _shared


ENTITY_INSTANCE_TYPE = 0x0e874eed  # placed model instances (world matrix, translation at +0x130)
SH_DATA_TYPE = 0x080d9e35  # SlShData (FNV-1 >> 4 of the class name): the mobile tracks' baked racer lighting, lighting.dat
SH_TEMPLATE = 'data/hd/data/levels/seasidehill2/SeasideHill2.etc.cpu.sao'


def sh_lighting_resource():
    """A lighting.dat (SlShData) for a Vita track, which has none: without it every model is shaded with
    SlModelSHCachePacket::BuildAsFallback (the racers looked low-poly and dull on Monkey Ball, 2026-10-21).
    Layout (SlRuntimeShData::SetData 0x6c5434, GetSampleIndex 0x6c5604, BuildShSample 0x6c5dbc): payload {hash, 1,
    ->name, 0} then data {version 1, n, positive scale, negative scale, clamp, cell size, 1, groups 3, 0, 0, 0, 1.0,
    A[n] hash displacements, B[n] keys, C[n + 1] samples of 12 signed bytes}; a cell's key is x | y << 11 | z << 21
    (cell coordinates + 0x400 / 0x200 / 0x400), found at B[(key ^ A[key % n]) % n], else sample C[n] is used.
    The Vita's GI volumes are a different (indirect-only) basis and do not convert (tools/tests/sh_check.py), so this
    file has n = 1 with a key no position produces and lights everything with Seaside Hill's average sample,
    without its horizontal (sun direction) terms."""
    import layout_learn
    r = next(x for x in vc.read_scene(layout_learn.obb().read(SH_TEMPLATE), b'') if x.type == SH_DATA_TYPE)
    p, D = r.payload, 16
    n = struct.unpack_from('<I', p, D + 4)[0]
    sp, sn = struct.unpack_from('<2f', p, D + 8)
    C = D + 0x30 + 8 * n
    mean = [0.0] * 12
    for i in range(n):
        for k, b in enumerate(struct.unpack_from('<12b', p, C + 12 * i)):
            mean[k] += b * (sp if b >= 0 else sn) / n
    # The shaders light a vertex with dot((normal, 1), Sh0 / Sh1 / Sh2) per channel, clamped to >= 0.1 (GLSL in the
    # scenes' SlShaderPack; GetUnQuantizedSample 0x6c55a4: 4 bytes per channel in order = x, y, z, constant). Seaside
    # Hill's average carries its sun from +X+Z: a prop facing -Z got 0.39 against 2.88 facing +Z, while the converted
    # tracks' own scenery is lightmapped for a different sun (Samba Studios' animated house fronts near black, owner
    # screenshots 2026-10-22). The horizontal terms (x, z) are dropped: every side gets the constant (the average of
    # the four sides, ~1.6); the sky-above / ground-below term (y) stays.
    for c in range(3):
        mean[4 * c] = mean[4 * c + 2] = 0.0
    pos = max(max(mean), 1e-6) / 127
    neg = max(-min(mean), 1e-6) / 127
    q = [max(-127, min(127, round(v / (pos if v >= 0 else neg)))) for v in mean]
    clamp, cell = struct.unpack_from('<2f', p, D + 16)
    data = struct.pack('<2I4f2I3If', 1, 1, pos, neg, clamp, cell, 1, 3, 0, 0, 0, 1.0)
    data += struct.pack('<2I', 0, 0xffffffff) + struct.pack('<12b', *q) * 2
    name = b'lighting.dat\0'
    payload = struct.pack('<4I', 0x5c0ffee1, 1, 16 + len(data), 0) + data + name
    header = (SH_DATA_TYPE, 39, 0, 0, 0, 0) + tuple(r.header[6:8])  # sizes recomputed by write_scene
    return vc.Resource(SH_DATA_TYPE, 39, header, payload, [(8, 0)], b'')


def calm_sh(v, data, g, n, i, calm):
    """SH_CALM: cell i's sideways (x, z) terms faded out near the listed spots (v: its 12 values, edited in place)."""
    import sh_grid
    ck = struct.unpack_from('<I', data, sh_grid.HEAD + 4 * n + 4 * i)[0]
    ctr = [(q + 0.5) * g.cell for q in sh_grid.cell_of(ck)]
    f = 1.0
    for (px, py, pz), rad in calm:
        d = math.sqrt((ctr[0] - px) ** 2 + (ctr[1] - py) ** 2 + (ctr[2] - pz) ** 2)
        f = min(f, max(0.0, min(1.0, (d - (rad - 15.0)) / 15.0)))
    if f < 1.0:
        for c in range(3):
            v[4 * c] *= f
            v[4 * c + 2] *= f
    return f < 1.0


def sh_desat(v, s):
    """LIGHT_DESAT on one SH sample (v[4 c + k]: channel c, term k): each term's colour toward its luminance."""
    for k in range(4):
        d = desat([v[k], v[4 + k], v[8 + k]], s)
        v[k], v[4 + k], v[8 + k] = d


def calm_mobile_sh(r, calm, report):
    """SH_CALM on a mobile scene's own SlShData resource (the same data block as the Vita's lighting.dat, behind a
    16-byte header); the default sample stays."""
    import sh_grid
    p = r.payload
    size = struct.unpack_from('<I', p, 8)[0]
    data, name = p[16:size], p[size:]
    g = sh_grid.Grid(data)
    n = struct.unpack_from('<I', data, 4)[0]
    C = sh_grid.HEAD + 8 * n
    out, k = bytearray(data[:C]), 0
    for i in range(n):
        v = g.value(data[C + 12 * i:C + 12 * i + 12])
        k += calm_sh(v, data, g, n, i, calm)
        out += g.quantize(v)
    out += data[C + 12 * n:]
    report['racer lighting: start-grid cells calmed'] += k
    payload = p[:8] + struct.pack('<I', 16 + len(out)) + p[12:16] + bytes(out) + name
    return vc.Resource(r.type, r.version, r.header, payload, r.fixups, r.gpu)


def vita_sh_data(track, raw=False):
    """The Vita track's own racer lighting (finallevels/<track>/lighting.dat, a file beside the scene, not in it) as a
    mobile SlShData resource, or None. The file is the resource's data block byte for byte (tools/sh_grid.py). Mobile
    shipped these same bakes: on 10 of the 13 shared tracks its lighting.dat matches the Vita's cell for cell (fitted
    scale 0.9-1.07, rms 0.01-0.2; Seaside Hill was re-baked for mobile; mobile 'samba' = the Vita's classic_d).
    Baked cells keep their values (but for a floor, below): at the racing line (item positions) the new tracks' bakes give 0.13-1.5, inside the
    range of mobile's own tracks (Panzer Dragoon 0.19 ... Seaside Hill 1.70), all drawn with the same shaders.
    The grids are thin sheets over parts of the track only; everywhere else (Samba Studios' Wild West, its 116
    animated houses but one) the default sample C[n] lights racers and props, bright on the Vita (owner's Vita
    screenshot, 2026-10-22) but directional (Samba: facing -Z 0.26 against +Z 2.46: dark house fronts). It keeps its
    brightness and loses its horizontal terms (sh_grid.balanced): the same light on every side."""
    import sh_grid
    try:
        data = vita_pack.read_file(VITA, 'finallevels/%s/lighting.dat' % track)
    except FileNotFoundError:
        return None
    g = sh_grid.Grid(data)  # validates version and sizes
    if struct.unpack_from('<2I', data, 0x18) != (1, 3):
        raise SystemExit('%s lighting.dat: unexpected header' % track)
    # raw (the mobile game's own tracks, rebuilt from the Vita's; owner 2026-10-28: "all lighting data converted"): the
    # bake as the Vita has it, as mobile shipped it for most of them (no balanced default, no floor unless SH_FLOOR)
    default = g.value(g.default) if raw else sh_grid.balanced(g.value(g.default))
    up = SH_UP.get(track, 1.0)
    for c in range(3):
        default[4 * c + 1] *= up
    # Floor: the bake holds sun and sky only; Samba Studios' studio is lit on the Vita by its 251 placed stage lights
    # (SeInstanceLightNode; mobile scenes keep one, the sun, and the mobile shaders use one light), so there the bake
    # and the GI volume both give ~0.1 while the owner's Vita shots show racers as bright in the studio as in the Wild
    # West (default sample). Each baked cell's constant term is raised to at least the default's, per channel;
    # directional terms and brighter cells stay as baked.
    n = struct.unpack_from('<I', data, 4)[0]
    C = sh_grid.HEAD + 8 * n
    out = bytearray(data[:C])
    k = SH_FLOOR.get(track, 0.0 if raw else 1.0)
    calm = SH_CALM.get(track, [])
    # the mobile tracks: where mobile's own bake is clearly brighter (constant term > the Vita's + 0.3), mobile's cell
    # (owner, 2026-10-29: the player near black at Shinobi's countdown: the Vita's cells at the grid give 0.17, mobile's
    # 1.15; mobile re-lit 4.8% of Shinobi's cells, under 0.5% elsewhere, none on 8 of the 13 tracks)
    gm = None
    if raw and track in TRACK_REPLACES:
        mr = mobile_sh_data(*TRACK_REPLACES[track])
        if mr is not None:
            gm = sh_grid.Grid(mr.payload[16:struct.unpack_from('<I', mr.payload, 8)[0]])
    taken = 0
    for i in range(n):
        v = g.value(data[C + 12 * i:C + 12 * i + 12])
        if gm is not None:
            key = struct.unpack_from('<I', data, sh_grid.HEAD + 4 * n + 4 * i)[0]
            q = gm.cells.get(key)
            if q is not None:
                mv = gm.value(q)
                if sum(mv[4 * c + 3] for c in range(3)) / 3 > sum(v[4 * c + 3] for c in range(3)) / 3 + 0.3:
                    v, taken = mv, taken + 1
        for c in range(3):
            if k:
                v[4 * c + 3] = max(v[4 * c + 3], default[4 * c + 3] * k)
            v[4 * c + 1] *= up
        if calm:
            calm_sh(v, data, g, n, i, calm)
        if track in LIGHT_DESAT:
            sh_desat(v, LIGHT_DESAT[track])
        out += g.quantize(v)
    if taken:
        print('racer lighting %s: %d cells from the mobile bake (clearly brighter)' % (track, taken))
    if track in LIGHT_DESAT:
        sh_desat(default, LIGHT_DESAT[track])
        print('racer lighting %s: colours desaturated x%.2f (LIGHT_DESAT)' % (track, LIGHT_DESAT[track]))
    data = bytes(out) + g.quantize(default)
    if track in SH_CALM_FILL:  # spots with no baked cells: cells added there, the default without its sideways terms
        g2 = sh_grid.Grid(data)
        added = 0
        for (px, py, pz), rad in calm:
            r = int(math.ceil(rad / g2.cell))
            cx, cy, cz = g2.cell_at((px, py, pz))
            for ix in range(cx - r, cx + r + 1):
                for iy in range(cy - 2, cy + 4):  # 20 units below .. 40 above the spot (cell 10)
                    for iz in range(cz - r, cz + r + 1):
                        k = sh_grid.key((ix, iy, iz))
                        if k in g2.cells:
                            continue
                        ctr = ((ix + 0.5) * g2.cell, (iy + 0.5) * g2.cell, (iz + 0.5) * g2.cell)
                        d = math.sqrt((ctr[0] - px) ** 2 + (ctr[2] - pz) ** 2)
                        f = max(0.0, min(1.0, (d - (rad - 15.0)) / 15.0))
                        if f >= 1.0:
                            continue
                        v = list(default)
                        for c in range(3):
                            v[4 * c] *= f
                            v[4 * c + 2] *= f
                        g2.cells[k] = g2.quantize(v)
                        added += 1
        data = g2.pack()
        print('racer lighting %s: %d cells added at the calm spots' % (track, added))
    if track in SH_BOXES:  # racer / object light set by hand in boxes (cells added where the bake has none)
        g3 = sh_grid.Grid(data)
        set_n = 0
        near = sh_box_near_cells(track, g3) if track in SH_BOX_NEAR else None
        for (x0, y0, z0, x1, y1, z1), rgb in SH_BOXES[track]:
            a, b = g3.cell_at((x0, y0, z0)), g3.cell_at((x1, y1, z1))
            v = [0.0, 0.0, 0.0, rgb[0], 0.0, 0.0, 0.0, rgb[1], 0.0, 0.0, 0.0, rgb[2]]
            for ix in range(a[0], b[0] + 1):
                for iy in range(a[1], b[1] + 1):
                    for iz in range(a[2], b[2] + 1):
                        if near is not None and (ix, iy, iz) not in near:
                            continue
                        g3.cells[sh_grid.key((ix, iy, iz))] = g3.quantize(list(v))
                        set_n += 1
        data = g3.pack()
        print('racer lighting %s: %d cells set in SH_BOXES' % (track, set_n))
    name = b'lighting.dat\0'
    payload = struct.pack('<4I', 0x5c0ffee1, 1, 16 + len(data), 0) + data + name
    import layout_learn
    r = next(x for x in vc.read_scene(layout_learn.obb().read(SH_TEMPLATE), b'') if x.type == SH_DATA_TYPE)
    header = (SH_DATA_TYPE, 39, 0, 0, 0, 0) + tuple(r.header[6:8])  # sizes recomputed by write_scene
    return vc.Resource(SH_DATA_TYPE, 39, header, payload, [(8, 0)], b'')


# The floor of vita_sh_data, as a fraction of the default sample's constant term, per track (1.0 otherwise). Samba Studios:
# the floor raised 94% of its cells, median x12 (studio bake ~0.12 -> 1.36), and with the run-time stage lights
# (gl_ssao.cpp) added since, props and racers in the studio washed out flat white (the hangar dinosaur, the car on the
# grid; owner 2026-10-27). Other tracks' floors raise x1.2 (Skies of Arcadia) .. x4.2 (Monkey Ball), unchanged.
SH_FLOOR = {'samba': 0.5}
# The light from above (each channel's y term) x this, per track (1.0 otherwise). Samba Studios: props and racers got
# up to 3.6 on upward faces against 1.42 on their sides (capture readout gShData.Sh0 = (0, 2.19, 0, 1.42)) and showed
# glossy white on top; the run-time Object lighting at 50% fixed it but was too dark everywhere (owner, 2026-10-27),
# so only the y term is halved: tops ~2.5, sides unchanged.
SH_UP = {'samba': 0.5}
# Spots whose racer lighting loses its sideways (sun direction) terms within a radius (faded over its last 15 units):
# Samba Studios' starting grid sits in bright cells lit hard from one side (+1.5 z against 1.6 constant): one side of
# the karts bright, the other and the drivers' faces dark during the intro (owner, 2026-10-27: "the start just has
# ugly lighting"). Grid position from the countdown captures (player kart at (-109.3, -39.9, 333.2)).
SH_CALM = {'samba': [((-109.3, -39.9, 333.2), 70.0)],
           # Dragon Canyon's grid (countdown captures, owner 2026-10-28: camera at (147, 0.03, -161)): no baked cells
           # there, the default sample lights it, hard from one side (sideways 1.18 vs 1.11 constant, red)
           'panzerdragoon': [((147.0, 0.0, -161.0), 70.0)],
           # Seaside Hill's grid (countdown captures, owner 2026-10-28: camera at (269, -49.5, 90)): between baked cells
           # (cell 4), the default lights it (red sideways 1.41 z + 0.98 x vs 1.69 constant); the cells around are
           # as one-sided (median sideways 1.64 vs 1.47)
           'seasidehill2': [((270.0, -50.0, 91.0), 70.0)]}
# SH_CALM spots without baked cells (the default sample lights them): cells added there (vita_sh_data).
# Racer / object light (lighting.dat) set by hand inside boxes: (box, constant rgb), no sideways terms. Dragon Canyon's
# crystal cave (owner, 2026-11-17: "bright edges" in the cave - captures 4107-5697: thin orange lines along the road's
# curbs, drawn by probe-lit strips with gLightAmbient 1.11 0.99 0.64 - the outdoor default sample: the bake has no cells
# in the cave): the cave's box (as TRACK_ZONES) a dark teal, as the PC's crystal-lit chamber.
SH_BOXES = {'panzerdragoon': [((-95, -20, -95, 80, 30, 45), (0.12, 0.30, 0.36))],
            # Billy Hatcher's ice cave (owner, 2026-11-28: "the cave lighting currently is completely wrong" - reference video
            # 0:59: a bright icy-blue cave, glowing light-blue and orange crystals; ours near black). Its surfaces (icecavewall /
            # icerock / icicles / icestalagmite / crystal_a-c) have no Vita bake (37 near-black texels in the whole east leg)
            # and the PC's 42 cave lamps are tiny (range 5-15, intensity 0.25): the light is the probes' ambient. The cave is
            # a U of three legs (from the cave-wall material's placement): south (x 40..330, z -125..-25), east (x 330..470,
            # z -70..330; the owner's captures 12669 / 12707 there), north (x 130..340, z 290..430). Icy blue, a first value.
            'billyhatcher': [((40, -75, -125, 330, 40, -25), (0.35, 0.55, 0.80)),
                             ((330, -75, -70, 470, 40, 330), (0.35, 0.55, 0.80)),
                             ((130, -75, 290, 340, 40, 430), (0.35, 0.55, 0.80))]}
SH_CALM_FILL = {'panzerdragoon', 'seasidehill2'}
# Boxes filled only near the track's geometry (cells within one of a placed model's vertex): Billy Hatcher's whole cave
# filled was 224,340 cells, a 4.9 MB lighting.dat (2026-11-28 build, not shipped) - the probes are read where draws and
# racers are, at the surfaces.
SH_BOX_NEAR = {'billyhatcher'}


def sh_box_near_cells(track, g, use_native=True):
    import lightbake
    import native
    res = lightbake.scene(track)
    place = lightbake.placements(res)
    boxes = SH_BOXES[track]
    base_cells = set()
    for r in res:
        if r.type != vc.MODEL_TYPE or r.name_hash not in place:
            continue
        for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs) in lightbake.segments(r):
            pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
            if pe is None or pe[2] != 5:
                continue
            for rows in place[r.name_hash]:
                near = native.near_cells(src, base + pe[1], count, stride, rows, [b for b, _ in boxes], g.cell) if use_native else None
                if near is not None:  # (tools/native.py; None = the loop below)
                    base_cells |= near
                    continue
                for i in range(count):
                    p = lightbake.transform(rows, struct.unpack_from('<3f', src, base + i * stride + pe[1]))
                    if not any(b[0] <= p[0] <= b[3] and b[1] <= p[1] <= b[4] and b[2] <= p[2] <= b[5] for b, _ in boxes):
                        continue
                    base_cells.add(tuple(g.cell_at(p)))
    return {(cx + dx, cy + dy, cz + dz) for cx, cy, cz in base_cells for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)}


# Tracks lit with their own Vita lighting.dat (vita_sh_data) instead of the uniform sample (sh_lighting_resource).
VITA_LIGHTING = {'monkeyball', 'billyhatcher', 'burningrangers', 'classic_b', 'houseofthedead', 'nights',
                 'skiesofarcadia', 'samba'}


def model_positions(res):
    """World positions (+0x130 of the instance node) of a scene's placed models (entity instance nodes)."""
    return [struct.unpack_from('<3f', r.payload, 0x130) for r in res
            if r.type == ENTITY_INSTANCE_TYPE and len(r.payload) > 0x140]


_RACER_SHADER_KEYS = None


def racer_shader_keys():
    """(type, hash) of every constant-buffer layout, shader pack and shader in the racers' scenes (shaders too: a
    track shader pointing at the track's re-hashed layouts, picked up by Tails's materials, still crashed)."""
    global _RACER_SHADER_KEYS
    if _RACER_SHADER_KEYS is None:
        import layout_learn
        z = layout_learn.obb()
        _RACER_SHADER_KEYS = {(r.type, r.name_hash) for n in z.namelist()
                              if n.endswith('.cpu.sao') and 'characters/' in n
                              for r in vc.read_scene(z.read(n), b'') if r.type in (vc.CBDESC_TYPE, vc.PACK_TYPE, vc.SHADER_TYPE)}
    return _RACER_SHADER_KEYS


def rehash_racer_shader_copies(res, report, clash=None, tag='track'):
    """A track's copies of a racer's constant-buffer layouts / shader packs (its material templates came from racer
    scenes) get their own hashes, references patched: registered first by the track, they made the racer's own copy a
    duplicate, and the racer's materials (which point into their own cbdesc chunk by offset) were instanced with a
    null description (Tails on Monkey Ball: SlMaterial2::Instance crash, 2026-10-21). The stock tracks never share
    these two types with a racer. clash, tag: other resources to give hashes of their own, and the name they are made from."""
    clash = racer_shader_keys() if clash is None else clash
    new = {}
    # copies: the shader / cbdesc / pack resources are the material context's cached templates, shared by every track
    # converted in the same run (mutating them renamed them for the next track, whose materials still named the
    # originals: hundreds of unresolved references on every track after the first, 2026-10-22)
    res[:] = [vc.Resource(r.type, r.version, r.header, bytes(r.payload), list(r.fixups), r.gpu) for r in res]
    for r in res:
        if (r.type, r.name_hash) in clash:
            h = sumo_hash('saartplus/%s/%08x/%08x' % (tag, r.type, r.name_hash))
            new[(r.type, r.name_hash)] = h
            r.payload = bytearray(r.payload)
            struct.pack_into('<I', r.payload, 0, h)
    for r in res:
        for o, i in r.fixups:
            if i & 3 >= 2:
                k = (i >> 4, struct.unpack_from('<I', r.payload, o)[0])
                if k in new:
                    r.payload = bytearray(r.payload)
                    struct.pack_into('<I', r.payload, o, new[k])
                    report['references to re-hashed shader copies'] += 1
    report['racer shader copies re-hashed'] += len(new)


_TRACK_SHADERS = None


def stock_track_shaders():
    """Shaders every stock track carries (13 of 13), with the constant-buffer layouts and shader packs they use, from
    Seaside Hill, unchanged. Racers rely on the track for some of them: Tails's tails_mat uses shader 5ea3693c
    ('Lit0Light'), which his own scene does not have; on Monkey Ball nothing provided it and SlMaterial2::Instance
    crashed on the null shader (found with the [material] log, 2026-10-21)."""
    global _TRACK_SHADERS
    if _TRACK_SHADERS is None:
        import layout_learn
        z = layout_learn.obb()
        levels = [n for n in z.namelist() if n.startswith('data/hd/data/levels/') and n.endswith('.etc.cpu.sao')
                  and '_data' not in n.lower()]
        common = None
        for n in levels:
            keys = {r.name_hash for r in vc.read_scene(z.read(n), b'') if r.type == vc.SHADER_TYPE}
            common = keys if common is None else common & keys
        src = {(r.type, r.name_hash): r for r in vc.read_scene(z.read(SH_TEMPLATE), z.read(SH_TEMPLATE.replace('.cpu.', '.gpu.')))}
        out, todo = {}, [(vc.SHADER_TYPE, h) for h in sorted(common)]
        while todo:
            k = todo.pop()
            if k in out or k not in src:
                continue
            out[k] = src[k]
            for o, i in src[k].fixups:
                if i & 3 >= 2 and i >> 4 in (vc.SHADER_TYPE, vc.CBDESC_TYPE, vc.PACK_TYPE):
                    todo.append((i >> 4, struct.unpack_from('<I', src[k].payload, o)[0]))
        _TRACK_SHADERS = out
    return _TRACK_SHADERS


def add_stock_track_shaders(res, report):
    have = {(r.type, r.name_hash) for r in res}
    add = [r for k, r in stock_track_shaders().items() if k not in have]
    order = {vc.CBDESC_TYPE: 0, vc.PACK_TYPE: 1, vc.SHADER_TYPE: 2}
    add.sort(key=lambda r: order[r.type])
    at = next((k for k, r in enumerate(res) if r.type == vc.MATERIAL_TYPE), len(res))
    res[at:at] = add
    report['stock track shaders added (racers use them)'] += sum(r.type == vc.SHADER_TYPE for r in add)


FE3D_CPU = 'data/hd/data/frontend/Fe3d/Fe3d.etc.cpu.sao'


def fe3d_menu_clouds():
    """NOT USED (2026-10-22): the owner's menu clouds were a 2D layer (iOSBkg, emptied by the mod), not this 3D sky;
    switching BlueSky on here changed the character-select lighting. Kept for reference.
    Fe3d with the menu sky restored to the scrolling clouds. The owner's (modded) Fe3d gave the BlueSky folder
    SpaceSky's node id (69aa0220) and switched the blue sky dome off (flags 0x2186): the menu (c3dManager::SetLighting(1)
    = BlueSky, logged 2026-10-22) then showed SpaceSky's starfield. BlueSky's own light/fog/shadow still name its
    original id 8fbbc100, which the Vita's Fe3d has too; the dome is 0x2187 there, like every other sky. Flags
    0x2186 on an instance node = switched off (folders excepted)."""
    import layout_learn
    z = layout_learn.obb()
    res = vc.read_scene(z.read(FE3D_CPU), z.read(FE3D_CPU.replace('.cpu.', '.gpu.')))
    def named(r, name):
        return r.payload.find(name) >= 0
    folder = [r for r in res if named(r, b'BlueSky\0') and struct.unpack_from('<I', r.payload, 20)[0] == 0x69aa0220]
    dome = [r for r in res if named(r, b'scenes/bluesky_sky.mb:se_sky_bluesky.model[')
            and struct.unpack_from('<2I', r.payload, 12) == (0x2186, 0x2186)]
    if len(folder) != 1 or len(dome) != 1:
        raise SystemExit('Fe3d: BlueSky folder/dome not as expected (%d, %d)' % (len(folder), len(dome)))
    p = bytearray(folder[0].payload)
    struct.pack_into('<I', p, 20, 0x8fbbc100)
    folder[0].payload = bytes(p)
    # the cloud layers (skysanctuaryclouds_entity: 2 of 4 entities and the cloud camera rig) were switched off the
    # same way (0x2186; every other entity of every sky is 0x2187): blue sky without the rolling clouds (owner)
    clouds = [r for r in res if named(r, b'skysanctuaryclouds_entity.mb:se_entity_') and r.payload[:12] == bytes(8) + r.payload[8:12]
              and struct.unpack_from('<2I', r.payload, 12) == (0x2186, 0x2186)]
    if len(clouds) != 3:
        raise SystemExit('Fe3d: %d switched-off cloud entities, expected 3' % len(clouds))
    for r in [dome[0]] + clouds:
        p = bytearray(r.payload)
        struct.pack_into('<2I', p, 12, 0x2187, 0x2187)
        r.payload = bytes(p)
    tmp = os.path.join(ROOT, 'out', 'tmp')
    os.makedirs(tmp, exist_ok=True)
    vc.write_scene(res, os.path.join(tmp, 'fe3d_c'), os.path.join(tmp, 'fe3d_g'))
    return open(os.path.join(tmp, 'fe3d_c'), 'rb').read()


# Menu UI files whose atlas pages are upscaled 2x (tools/ui_upscale.py; owner, 2026-10-23: menu buttons and such,
# character portraits excluded). Started with the main menu and the shared panels / buttons.
UI_UPSCALE = {'iOSMainFE', 'iOSCommonProjects',
              # in race (owner, 2026-10-23: joystick, drift button, current place not sharper): HUD, pause,
              # countdown, intros, versus overlay, results, GP finish / next race, popups
              'iOSHUD_Elements', 'PauseMenu', 'iOSCountdown_Screen', 'iOSTrack_Intro', 'iOSVersus_Overlay_Screen',
              'iOSRaceResults', 'iOSResultsStandard', 'iOSFinishGP', 'iOSGP_Next_Race', 'iOSPopups', 'iOSTumbler'}
_ui_written = set()
# Pre-race loading screen (iOSFruitMachine; owner, 2026-11-09): no slot machine; the track's own blurred picture behind
# (the PC build's loading_worldtour/loading_<pc name>_<lang>.stz: one 1024 x 512 DXT1 picture, already blurred) and the
# track's name in place of 'PLAY TO WIN' (runtime/overrides.cpp fruit_machine_update). The pictures are added to the
# scene as image records SAARTPLUS_LOADBG_<folder> (the whole 2:1 picture at 512 x 256, eight to a 1024 page, opaque
# mask); the runtime points the background object at the one of the track being loaded. The background object is made
# 1640 x 820 canvas units (the picture's 2:1), centred (LOADING_BOX): the menu canvas is 1024 x 768 at min(h / 768 + 0.1,
# w / 1024) pixels a unit, so the screen shows ~728 units of height and 728 x aspect of width; mobile's 1300 x 813
# left bars past ~1.8:1 (19.5:9 phones inset ~1420 units, full widescreen ~2.17:1 ~1571); 1640 covers up to ~2.26:1. {level folder: PC picture}; the names
# are in the runtime (kLoadingTrackNames). Keys are level folders (Tracks.dat TrackDirectory, what TrackInfo +0xc
# holds): the row name except Race of AGES, row asnfinale in folder allstarfinale (owner, 2026-11-10: it showed the
# previous race's picture). samba / classic_d: TRACK_REPLACES / TRACK_RENAMES (folder 'samba' holds the
# Classic D course = Sunshine Tour, 'classic_d' the Vita's Samba Studios).
LOADING_PICTURES = {'seasidehill2': 'seasidehill', 'classic_d': 'samba', 'afterburner': 'afterburner',
                    'panzerdragoon': 'panzerdragoon', 'monkeyball': 'supermonkeyball',
                    'starlightcarnival': 'starlightcarnival', 'shinobi': 'shinobi', 'skiesofarcadia': 'skiesofarcadia',
                    'nights': 'nights', 'billyhatcher': 'billyhatcher', 'jetsetradio': 'jetsetradio',
                    'skysanctuary': 'skysanctuary', 'houseofthedead': 'houseofthedead', 'goldenaxe': 'goldenaxe',
                    'burningrangers': 'burningrangers', 'allstarfinale': 'asnfinale', 'samba': 'sunshinetour',
                    'classic_b': 'tokyoto', 'classic_a': 'casinopark', 'classic_c': 'deathegg', 'outrun': 'outrun',
                    'arena_afterburner_ld': 'afterburnerarena', 'arena_houseofthedead_ld': 'houseofthedeadarena',
                    'arena_jetsetradio_ld': 'jetsetradioarena', 'arena_monkeyball_ld': 'supermonkeyballarena',
                    'arena_starlightcarnival_ld': 'starlightarena'}
LOADING_W, LOADING_H, LOADING_PAGE = 512, 256, 1024
LOADING_BOX = (1024 * 4 / 3, 768)  # canvas units of the background object: 16:9, the canvas height (owner, 2026-11-09:
# keep the pictures 16:9; black bars on wider screens are fine - runtime/gles_host.cpp clears black around it)
LOADING_BACKGROUND = 0x2c744033  # iOSFruitMachine's background image object (mobile's clouds)
# Outrun Bay (Quick Race only): its PC file is another layout - a sharp 1280 x 720 shot at the top left of a 2048 x 1024
# DXT3 page (the PC blurs it when drawing): the 2:1 middle of the shot, blurred here like the others
LOADING_SHARP = {'outrun': (0, 40, 1280, 640)}
# What shows before the runtime knows the track (it learns it when the race starts building the track, ~1 s in; owner,
# 2026-11-09: the slots showed for a split second, clouds and 'PLAY TO WIN' stayed): the background's own picture is a
# black one (SAARTPLUS_LOADBG_BLACK) instead of mobile's clouds, the title text is blank, and every part of the reels
# (group 0x3abc5561) and of the ring / star counter (0x17cb15a9) has its keyframe alpha 0, so none is ever drawn.
LOADING_BLACK = 'SAARTPLUS_LOADBG_BLACK'
LOADING_TITLE_TEXT = 0x738d29e9  # 'PLAY TO WIN'
LOADING_TITLE_ROOM = 24  # characters (the longest name, SHIBUYA DOWNTOWN / SEASONAL SHRINES, is 16)
# Track names (owner's list, 2026-11-09, without the game each comes from; + Outrun Bay, Quick Race only, its PC name),
# in this scene's own text table as SAARTPLUS_TRACKNAME_<folder>: the title looks its string up there (a runtime string
# from SiffTextManager::GetString drew one glyph, captures 1109_load5 / _load6). The runtime switches the title to the key
# of the track being loaded (runtime/overrides.cpp fruit_screen_dress). The title's own string is LOADING_TITLE_ROOM
# W's (its glyphs are sized from it at load; the runtime keeps it hidden until the name is set).
LOADING_NAMES = {'seasidehill2': 'OCEAN VIEW', 'classic_d': 'SAMBA STUDIOS', 'afterburner': 'CARRIER ZONE',
                 'panzerdragoon': 'DRAGON CANYON', 'monkeyball': 'TEMPLE TROUBLE', 'starlightcarnival': 'GALACTIC PARADE',
                 'shinobi': 'SEASONAL SHRINES', 'skiesofarcadia': "ROGUE'S LANDING", 'nights': 'DREAM VALLEY',
                 'billyhatcher': 'CHILLY CASTLE', 'jetsetradio': 'GRAFFITI CITY', 'skysanctuary': 'SANCTUARY FALLS',
                 'houseofthedead': 'GRAVEYARD GIG', 'goldenaxe': "ADDER'S LAIR", 'burningrangers': 'BURNING DEPTHS',
                 'allstarfinale': 'RACE OF AGES', 'samba': 'SUNSHINE TOUR', 'classic_b': 'SHIBUYA DOWNTOWN',
                 'classic_a': 'ROULETTE ROAD', 'classic_c': 'EGG HANGAR', 'outrun': 'OUTRUN BAY'}
LOADING_HIDDEN_GROUPS = (0x3abc5561, 0x17cb15a9)
_loading_pages = None


def pc_loading_picture(pc_name):
    """(rgb bytes, w, h) of the PC build's loading picture of a track (English file; the picture has no text)."""
    stz = vita_pack.read_file(PC, 'ui/frontend/loading_worldtour/loading_%s_en.stz' % pc_name)
    cpu = ui_tiles.stz_sections(stz)[3]
    dds = cpu.index(b'DDS ')
    h, w = struct.unpack_from('<2I', cpu, dds + 12)
    four = cpu[dds + 84:dds + 88]
    if four == b'DXT1':
        px = vc.decode_dxt(cpu[dds + 128:dds + 128 + w * h // 2], w, h, 0x85)
    elif four == b'DXT3':  # colour blocks laid out as DXT5's (the alpha half is not used)
        px = vc.decode_dxt(cpu[dds + 128:dds + 128 + w * h], w, h, 0x87)
    else:
        raise SystemExit('%s: loading picture is %r' % (pc_name, four))
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = px[0::4], px[1::4], px[2::4]
    return bytes(rgb), w, h


def area_resize(rgb, w, h, x0, y0, cw, ch, ow, oh):
    """The (x0, y0, cw, ch) crop of an RGB picture averaged down to ow x oh."""
    out = bytearray(ow * oh * 3)
    xs = [(x0 + cw * i // ow, max(x0 + cw * (i + 1) // ow, x0 + cw * i // ow + 1)) for i in range(ow)]
    for j in range(oh):
        ya, yb = y0 + ch * j // oh, max(y0 + ch * (j + 1) // oh, y0 + ch * j // oh + 1)
        rows = [rgb[3 * w * y:3 * w * (y + 1)] for y in range(ya, yb)]
        for i, (xa, xb) in enumerate(xs):
            n = (yb - ya) * (xb - xa)
            for c in range(3):
                out[3 * (j * ow + i) + c] = (sum(r[3 * x + c] for r in rows for x in range(xa, xb)) + n // 2) // n
    return out


def box_blur(rgb, w, h, r, passes=3):
    """Separable box blur (3 passes ~ a gaussian), edges clamped."""
    a = bytearray(rgb)
    for _ in range(passes):
        for horiz in (True, False):
            out = bytearray(len(a))
            n, m = (w, h) if horiz else (h, w)
            for line in range(m):
                for c in range(3):
                    at = (lambda i: 3 * (line * w + i) + c) if horiz else (lambda i: 3 * (i * w + line) + c)
                    vals = [a[at(i)] for i in range(n)]
                    acc = sum(vals[min(max(i, 0), n - 1)] for i in range(-r, r + 1))
                    for i in range(n):
                        out[at(i)] = (acc + r) // (2 * r + 1)
                        acc += vals[min(i + r + 1, n - 1)] - vals[max(i - r, 0)]
            a = out
    return a


def scene_objects(cpu):
    """{hash: (type tag, record offset in cpu)} of a stz scene (OBJS chunk: body {0, 0, n, seeds, pairs}, pairs
    {hash, type tag, offset from the body, 0})."""
    o = 0
    while o + 16 <= len(cpu):
        tag, size = struct.unpack_from('<4sI', cpu, o)
        if tag == b'OBJS':
            b = o + 16
            n, po = struct.unpack_from('<I4xI', cpu, b + 8)
            out = {}
            for i in range(n):
                h, t, off, _ = struct.unpack_from('<4I', cpu, b + po + 16 * i)
                out[h] = (struct.pack('<I', t), b + off)
            return out
        if size == 0:
            break
        o += size
    raise SystemExit('stz scene without OBJS')


def scene_descendants(cpu, objects, root):
    """Every object under a group (GROP records: child count at +28, children from +36)."""
    out = []
    t, at = objects[root]
    if t == b'GROP':
        n = struct.unpack_from('<I', cpu, at + 28)[0]
        for c in struct.unpack_from('<%dI' % n, cpu, at + 36):
            out.append(c)
            out += scene_descendants(cpu, objects, c)
    return out


def hide_keys(cpu, at, kc):
    """Alpha 0 in an object's keyframes at cpu[at:]. A key is 40 bytes with its RGBA at +8; kind 2 (kc >> 16: gradient boxes, GORD) has 56,
    its four corner colours at +40. (Stepped in 40s for both, a box's second key stayed visible: the blue panel left of MORE GAMES on
    the results screen, owner 2026-12-25.) -> keys"""
    size = 56 if kc >> 16 == 2 else 40
    for j in range(kc & 0xffff):
        for a in (11, 43, 47, 51, 55) if size == 56 else (11,):
            cpu[at + size * j + a] = 0
    return kc & 0xffff


def invisible_groups(stz, groups):
    """A stz with every object under the given groups at keyframe alpha 0 (never drawn; their touch areas are the
    runtime's to switch off). -> (stz, objects, keys)"""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu = s[3]
    objects = scene_objects(bytes(cpu))
    hidden = set()
    for g in groups:
        hidden |= set(scene_descendants(bytes(cpu), objects, g))
    o = 0
    while o + 16 <= len(cpu):
        tag, size = struct.unpack_from('<4sI', cpu, o)
        if tag == b'KFRM':
            break
        o += size
    kb, keys = o + 16, 0
    for i in range(struct.unpack_from('<I', cpu, kb)[0]):
        h, ko, kc = struct.unpack_from('<3I', cpu, kb + 4 + 20 * i)
        if h in hidden:
            keys += hide_keys(cpu, kb + ko, kc)
    s[3] = cpu
    return ui_tiles.stz_pack(s), len(hidden), keys


# Pause menu (owner, 2026-11-09): no GET MORE RINGS? and no MORE GAMES (groups in PauseMenu's OBJS; their touch areas
# 0x29..0x2c are switched off in runtime/overrides.cpp pause_area_released)
PAUSE_HIDDEN_GROUPS = (0xac63d67f, 0x6bc04452)
# Final results screen (owner, 2026-11-19, captures 9027-9120: '+ MORE GAMES' above PLAY AGAIN / CONTINUE): the button group
# (3 images, layout, label 0x02a9ae3c 'MORE\nGAMES', touch pointer) in iOSResultsStandard's OBJS
RESULTS_HIDDEN_GROUPS = (0xccfaf638,)


def loading_screen_data(stz):
    """iOSFruitMachine as shown before the track is known (LOADING_BLACK etc.)."""
    import ui_text
    from sumo_hash import sumo_hash
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu = s[3]
    objects = scene_objects(bytes(cpu))
    t, at = objects[LOADING_BACKGROUND]
    struct.pack_into('<I', cpu, at, sumo_hash(LOADING_BLACK))  # TXTR record word 0: its image
    hidden = set()
    for g in LOADING_HIDDEN_GROUPS:
        hidden |= set(scene_descendants(bytes(cpu), objects, g))
    o = 0
    while o + 16 <= len(cpu):
        tag, size = struct.unpack_from('<4sI', cpu, o)
        if tag == b'KFRM':
            break
        o += size
    kb, keys = o + 16, 0
    for i in range(struct.unpack_from('<I', cpu, kb)[0]):
        h, ko, kc = struct.unpack_from('<3I', cpu, kb + 4 + 20 * i)
        if h in hidden:
            keys += hide_keys(cpu, kb + ko, kc)
    s[3] = cpu
    print('loading screen: %d slot machine / counter parts invisible (%d keys)' % (len(hidden), keys))
    # blank but as long as the longest name: a text object's glyphs are sized from its string when the scene loads (a
    # single space left room for one letter: the name set at run time did not show, owner 2026-11-09)
    texts = {LOADING_TITLE_TEXT: b'W' * LOADING_TITLE_ROOM}
    texts.update({sumo_hash('SAARTPLUS_TRACKNAME_' + f): n.encode() for f, n in LOADING_NAMES.items()})
    return ui_text.set_texts(ui_tiles.stz_pack(s), texts)


def loading_box_key(stz):
    """iOSFruitMachine with the background object's keys set to LOADING_BOX, centred on the canvas (KFRM keys:
    40 bytes {curve, frame, RGBA, x, y, sx, sy, ...}; the object's own size is the two floats of its KFRM entry, as a
    fraction of the canvas; x, y = top left in canvas fractions)."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu = s[3]
    o = 0
    while o + 16 <= len(cpu):
        tag, size = struct.unpack_from('<4sI', cpu, o)
        if tag == b'KFRM':
            break
        o += size
    else:
        raise SystemExit('iOSFruitMachine: no KFRM')
    kb = o + 16
    for i in range(struct.unpack_from('<I', cpu, kb)[0]):
        h, ko, kc, fw, fh = struct.unpack_from('<3I2f', cpu, kb + 4 + 20 * i)
        if h != LOADING_BACKGROUND:
            continue
        bw, bh = LOADING_BOX
        for k in range(kc):
            struct.pack_into('<4f', cpu, kb + ko + 40 * k + 12, (512 - bw / 2) / 1024, (384 - bh / 2) / 768,
                             bw / (fw * 1024), bh / (fh * 768))
        return ui_tiles.stz_pack(s)
    raise SystemExit('iOSFruitMachine: no background object %08x' % LOADING_BACKGROUND)


LOADING_DIR = 'data/hd/saartplus/loading/'
LOADING_PLACEHOLDER = 64  # the scene's own background picture: black, 64 x 64 (2048 bytes of ETC1: enough for a key)


def loading_placeholder_page():
    """(colour, mask, size, cells) for ui_tiles.add_pages: the black placeholder (LOADING_BLACK, UV 0..1) the runtime
    draws the track picture over, and its texture key (texture_key, as runtime/gles_host.cpp computes it)."""
    import ui_upscale
    from sumo_hash import sumo_hash
    n = LOADING_PLACEHOLDER
    colour = ui_upscale.etc1_encode(bytes(3 * n * n), n, n)
    mask = ui_upscale.etc1_encode(bytes([255]) * (3 * n * n), n, n)
    return (colour, mask, n, [(sumo_hash(LOADING_BLACK), 0.0, 0.0, 1.0, 1.0)]), texture_key(colour, n, n, len(colour))


def dxt1_encode(rgb, w, h):
    out = bytearray()
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            out += dxt1_block([tuple(rgb[3 * ((by + y) * w + bx + x):3 * ((by + y) * w + bx + x) + 3]) for y in range(4) for x in range(4)])
    return bytes(out)


def loading_picture_files():
    """{add-on path: 'LDB1' + placeholder key, w, h, byte count + DXT1 level 0} per LOADING_PICTURES track: the PC's own
    picture data (a 16:9 shot squeezed into 1024 x 512; drawn 16:9 it is undistorted), Outrun's made the same way
    (its sharp 1280 x 720 shot squeezed to 1024 x 512, blurred, DXT1)."""
    _, key = loading_placeholder_page()
    cache = os.path.join(ROOT, 'out', 'cache', 'loading_bg')
    os.makedirs(cache, exist_ok=True)
    out = {}
    for folder, pc_name in LOADING_PICTURES.items():
        stz = vita_pack.read_file(PC, 'ui/frontend/loading_worldtour/loading_%s_en.stz' % pc_name)
        cpu = ui_tiles.stz_sections(stz)[3]
        dds = cpu.index(b'DDS ')
        h, w = struct.unpack_from('<2I', cpu, dds + 12)
        if cpu[dds + 84:dds + 88] == b'DXT1' and (w, h) == (1024, 512):
            data = bytes(cpu[dds + 128:dds + 128 + w * h // 2])
        else:  # Outrun
            f = os.path.join(cache, '%s_1024x512_v4.dxt1' % pc_name)
            if not os.path.exists(f):
                rgb, sw, sh = pc_loading_picture(pc_name)
                x0, y0 = LOADING_SHARP.get(folder, (0, 0, sw, sh))[:2]
                pic = box_blur(area_resize(rgb, sw, sh, x0, 0, 1280, 720, 1024, 512), 1024, 512, 3)
                open(f, 'wb').write(dxt1_encode(pic, 1024, 512))
            data, w, h = open(f, 'rb').read(), 1024, 512
        out[LOADING_DIR + folder + '.bin'] = b'LDB1' + struct.pack('<4I', key, w, h, len(data)) + data
    print('loading screen: %d track pictures (PC, full size), placeholder key %08x' % (len(out), key))
    return out


# English only (owner, 2026-11-08): the UI files of the other languages are not written (iOSMainFE alone was 35 MB per
# language, ~600 MB in all); those languages keep mobile's originals, without the add-on's menu changes
UI_LANGUAGES = {'EN'}
_ui_skipped = []


def write_ui(z, name, data):
    """Write a UI stz into the add-on, its pages upscaled if its folder is in UI_UPSCALE."""
    import ui_upscale
    m = re.search(r'_([A-Z]{2})\.stz$', name)
    if m and m.group(1) not in UI_LANGUAGES:
        _ui_skipped.append(name)
        return
    folder = name.split('/')[-2]
    if folder == 'iOSPopups':
        # the CHARACTER UNLOCKED popup reads its line from its own file (mobile's 'Joe Musashi is now available in the Garage!' is
        # here), not iOSCommonStrings: the new racers' lines there never showed (owner, 2026-11-06: Pudding's empty, Joe's fine)
        import ui_text
        data = ui_text.set_texts(data, {**racer_unlock_texts(), **mobile_tour_locked_texts(), **gp_mirror_texts()[1], **gp_mirror_texts()[2]})
    if folder in UI_UPSCALE:
        data, n = ui_upscale.upscale_stz(data)
        print('  %s: %d pages upscaled' % (os.path.basename(name), n))
    if folder == 'iOSMainFE':
        import ui_text
        # the MOBILE TOUR button's label (the Daily Challenge bubble, runtime/overrides.cpp invite_slot; two lines as
        # 'DAILY\nCHALLENGE'); its font has the letters
        data = ui_text.set_texts(data, {sumo_hash('SAARTPLUS_MOBILE_TOUR'): b'MOBILE\nTOUR', **gp_mirror_texts()[0]})
        data = title_logo(data)
        data = shop_gear(data)
        data = ui_tiles.add_pages(data, reward_portrait_pages() + [quick_race_flag_page(data)])  # (after the upscale: these are HD already)
    if folder == 'iOSHUD_Elements':
        data = allstar_icon(data)
        data = pc_racer_icons(data)
    if folder == 'PauseMenu':
        data, n, keys = invisible_groups(data, PAUSE_HIDDEN_GROUPS)
        print('  %s: GET MORE RINGS / MORE GAMES invisible (%d objects, %d keys)' % (os.path.basename(name), n, keys))
    if folder == 'iOSResultsStandard':
        data, n, keys = invisible_groups(data, RESULTS_HIDDEN_GROUPS)
        print('  %s: MORE GAMES invisible (%d objects, %d keys)' % (os.path.basename(name), n, keys))
    if folder == 'iOSFruitMachine':
        data = ui_tiles.add_pages(loading_screen_data(loading_box_key(data)), [loading_placeholder_page()[0]])
        if LOADING_DIR not in _ui_written:
            for path, b in loading_picture_files().items():  # stored: runtime addon_read reads stored entries only
                z.writestr(zipfile.ZipInfo(path), b, compress_type=zipfile.ZIP_STORED)
            _ui_written.add(LOADING_DIR)
    z.writestr(name, data)
    _ui_written.add(name)


# The info strip's shopping cart becomes the Options gear (owner, 2026-11-13): object 0xb2c56d86's picture (TXTR record word
# 0) 0x748015f8 (cart) -> 0x1b61a342 (the main menu OPTIONS button's gear, same file); its tap opens Options
# (runtime/overrides.cpp info_go_to_sub_screen).
SHOP_GEAR = (0xb2c56d86, 0x748015f8, 0x1b61a342)
SHOP_GEAR_SIZE = 0.6  # of the square: the strip's card, ring and star are 0.60 - 0.63 of theirs


def shop_gear(stz):
    obj, cart, gear = SHOP_GEAR
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    objs = scene_objects(bytes(s[3]))
    t, at = objs[obj]
    if t != b'TXTR' or struct.unpack_from('<I', s[3], at)[0] != cart:
        raise SystemExit('iOSMainFE: the info strip cart (%08x) not as expected' % obj)
    tex, _base, imgs = ui_tiles.ptex_images(bytes(s[3]))
    if gear not in {h for h, _, _ in imgs}:
        raise SystemExit('iOSMainFE: no gear image %08x' % gear)
    # the gear picture is cut tight, the strip's other icons have room around them on the same ball: over the whole square it hid the ball's
    # ring (owner, 2026-12-25: "resized to be inline with other icons"). Its own picture, the gear SHOP_GEAR_SIZE of the square.
    from sumo_hash import sumo_hash
    import ui_upscale
    uv, ti = next((u, p) for h, u, p in imgs if h == gear)
    mask, w, _h = ui_tiles.texture_rgb(s[5], tex[ti + 1])
    x0, y0, x1, y1 = (int(round(v * w)) for v in (min(uv[0::2]), min(uv[1::2]), max(uv[0::2]), max(uv[1::2])))
    cell = int(round(max(x1 - x0, y1 - y0) / SHOP_GEAR_SIZE))
    size = next(n for n in (128, 256, 512, 1024) if n >= cell + 4)
    out = bytearray(3 * size * size)
    ox, oy = (cell - (x1 - x0)) // 2, (cell - (y1 - y0)) // 2
    for y in range(y1 - y0):
        o = 3 * ((oy + y) * size + ox)
        out[o:o + 3 * (x1 - x0)] = mask[3 * ((y0 + y) * w + x0):3 * ((y0 + y) * w + x1)]
    h = sumo_hash('saartplus_strip_gear')
    struct.pack_into('<I', s[3], at, h)
    white = ui_upscale.etc1_encode(b'\xff' * (3 * size * size), size, size)
    print('  iOSMainFE: info strip cart -> Options gear (%d px in a square of %d)' % (x1 - x0, cell))
    return ui_tiles.add_pages(ui_tiles.stz_pack(s), [(white, ui_upscale.etc1_encode(bytes(out), size, size), size, [(h, 0.0, 0.0, cell / size, cell / size)])])


# UI files whose objects are made invisible (every keyframe colour's alpha 0; KFRM keys are 40 bytes {curve, frame,
# RGBA, x, y, sx, sy, flags, 0, 0}, tools/ui_bkg.py). Android_GooglePlayButton: the main menu's Google+ SIGN IN
# button (owner, 2026-10-23: remove it); its press handler (cAndroidGooglePlayHelper::TouchMenu_AreaPressed) acts only
# when m_bEnabled is set, which this port never does, so the invisible button does nothing.
UI_HIDDEN = {'Android_GooglePlayButton'}


def hide_ui(stz):
    import ui_upscale
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu = s[3]
    o, size, used = ui_upscale._chunks(bytes(cpu))[b'KFRM']
    body = o + 16
    n = struct.unpack_from('<I', cpu, body)[0]
    keys = 0
    for k in range(n):
        h, koff, nk = struct.unpack_from('<3I', cpu, body + 4 + 20 * k)
        for j in range(nk & 0xffff):
            cpu[body + koff + 40 * j + 11] = 0  # alpha
            keys += 1
    s[3] = cpu
    return ui_tiles.stz_pack(s), keys


def hide_ui_files(z):
    import layout_learn
    obb = layout_learn.obb()
    for n in sorted(obb.namelist()):
        if n.endswith('.stz') and n.split('/')[-2] in UI_HIDDEN:
            data, keys = hide_ui(obb.read(n))
            z.writestr(n, data)
    print('UI hidden:', sorted(UI_HIDDEN))


# Start-up logos (owner, 2026-12-26: "swap out the SEGA splash and SUMO splash for clean ones"): the mod's names are
# painted on the texture pages of every iOSStartup language file; the untouched pages lie next to them in the owner's
# OBB as iOSStartup_XX.gpu, with the identical layout (XX.dat = the language files' CPU section). 2x like the menus.
STARTUP = 'data/common/data/ui/felores/iOSStartup/iOSStartup_'


def clean_startup_files(z):
    import layout_learn
    import ui_upscale
    obb = layout_learn.obb()
    cpu, gpu = obb.read(STARTUP + 'XX.dat'), obb.read(STARTUP + 'XX.gpu')
    done = {}
    for n in sorted(obb.namelist()):
        if not (n.startswith(STARTUP) and n.endswith('.stz')):
            continue
        stz = obb.read(n)
        if stz not in done:
            s = ui_tiles.stz_sections(stz)
            if s[3] != cpu or len(s[5]) != len(gpu):
                raise ValueError('%s: layout differs from iOSStartup_XX' % n)
            s[5] = gpu
            done[stz] = ui_upscale.upscale_stz(ui_tiles.stz_pack(s))[0]
        z.writestr(n, done[stz])
    print('start-up logos: clean pages in', len([n for n in z.namelist() if n.startswith(STARTUP)]), 'files')


# Title-screen logo (owner, 2026-10-25: "Replace the Title Screen logo with the logo i dropped into renders"): image
# 0xd60cd5ea of every iOSMainFE language file (the mod's "GD EDITION" logo, 900 x 416) is drawn from the owner's PNG,
# after the 2x upscale (tools/ui_logo.py). Cached by stz + PNG + code in out/cache/ui_logo.
TITLE_LOGO_PNG = os.path.expanduser('~/SAART/renders/RacingTransformedLogo.png')
TITLE_LOGO_IMAGE = 0xd60cd5ea
# 100%, centred (owner, 2026-10-27: the earlier PNG itself had its bottom cut off; replaced in renders/)
TITLE_LOGO_FIT = 1.0


_TITLE_LOGO_DONE = []


def title_logo(data):
    """An iOSMainFE stz (already upscaled) with image TITLE_LOGO_IMAGE drawn from TITLE_LOGO_PNG; cached by
    stz + PNG + code in out/cache/ui_logo. Unchanged without the PNG or the image."""
    import hashlib
    import ui_logo
    if not os.path.exists(TITLE_LOGO_PNG):
        return data
    tex, base, imgs = ui_tiles.ptex_images(ui_tiles.stz_sections(data)[3])
    if not any(h == TITLE_LOGO_IMAGE for h, uv, ti in imgs):
        return data
    png = open(TITLE_LOGO_PNG, 'rb').read()
    code = open(os.path.join(ROOT, 'tools', 'ui_logo.py'), 'rb').read()
    cache_dir = os.path.join(ROOT, 'out', 'cache', 'ui_logo')
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, hashlib.sha1(data + png + code + repr(TITLE_LOGO_FIT).encode()).hexdigest()[:20] + '.stz')
    if os.path.exists(path):
        out = open(path, 'rb').read()
    else:
        out = ui_logo.replace_image(data, TITLE_LOGO_IMAGE, TITLE_LOGO_PNG, TITLE_LOGO_FIT)
        open(path, 'wb').write(out)
    _TITLE_LOGO_DONE.append(1)
    return out


# The All-Star's item-slot icon (owner, 2026-10-26: the slot showed the pufferfish, image 0xacfe538e, picked by
# mistake): renders/allstar.webp (the owner's gold star, converted to PNG here) is added to every iOSHUD_Elements
# atlas as a new image ALLSTAR_ICON_IMAGE, in a free square the size of the item icons (ui_logo.add_image);
# runtime/overrides.cpp hud_change_weapon_texture shows it for the All-Star.
ALLSTAR_ICON_WEBP = os.path.expanduser('~/SAART/renders/allstar.webp')
ALLSTAR_ICON_IMAGE = 0x5a4a5753
# shaped like the other item icons (0xebec9a6c, 87 x 66 before the upscale: the pufferfish's own rectangle is square,
# so the star came out stretched; owner, 2026-10-26), star at 80% of the height: inside the item circle
ALLSTAR_ICON_LIKE = 0xebec9a6c
ALLSTAR_ICON_FIT = 0.8


def allstar_icon(data):
    import hashlib
    import subprocess
    import ui_logo
    if not os.path.exists(ALLSTAR_ICON_WEBP):
        return data
    cache_dir = os.path.join(ROOT, 'out', 'cache', 'ui_logo')
    os.makedirs(cache_dir, exist_ok=True)
    png = os.path.join(cache_dir, 'allstar.png')
    src = open(ALLSTAR_ICON_WEBP, 'rb').read()
    if not os.path.exists(png) or os.path.getmtime(png) < os.path.getmtime(ALLSTAR_ICON_WEBP):
        subprocess.run(['sips', '-s', 'format', 'png', ALLSTAR_ICON_WEBP, '--out', png], check=True, capture_output=True)
    code = open(os.path.join(ROOT, 'tools', 'ui_logo.py'), 'rb').read()
    path = os.path.join(cache_dir, hashlib.sha1(data + src + code + b'allstar2').hexdigest()[:20] + '.stz')
    if os.path.exists(path):
        return open(path, 'rb').read()
    out, spot = ui_logo.add_image(data, ALLSTAR_ICON_IMAGE, png, ALLSTAR_ICON_LIKE, ALLSTAR_ICON_FIT)
    open(path, 'wb').write(out)
    return out


# The racers' faces on the name tags and the map (Racers.dat MiniMapIcon): the PC HUD's own 64 x 64 heads instead of the AI
# upscale of mobile's (owner, 2026-12-25: some "look creepy" - MeeMee's and Gilius's were 32 x 32 on mobile), enlarged
# by a plain cubic filter. {image: PC image}; the same hashes, Ryo's differs.
PC_RACER_ICONS = {h: h for h in (
                  0x445903a6, 0xf44141dc, 0xfdbbc912, 0x59159774, 0xde910e9f, 0x1c8ce764, 0x3f7d2a35, 0x3e922788,
                  0x065c6365, 0x6457a807, 0x808fad13, 0x465ea44c, 0x704e54a5, 0xa093b453, 0xce113507, 0x04c46a93,
                  0x4984d840, 0xbf8a87c8, 0xb6b178f9, 0x8e26be79, 0xa5e02adb, 0x039444dd, 0x546e12f3)}
PC_RACER_ICONS[0xf9acd012] = 0x21a5a1fd


def pc_hud_pictures(hashes):
    """{hash: (rgba, w, h)} from the PC's hud_elements: PTEX = image count, page count, ?, 40-byte image records {hash, 8 uv, page},
    then the pages as DDS files (the heads' are DXT3)."""
    c = bytes(ui_tiles.stz_sections(vita_pack.read_file(PC, 'ui/frontend/hud_elements/hud_elements_en.stz'))[3])
    n = struct.unpack_from('<I', c, 0x10)[0]
    recs = {r[0]: r for r in (struct.unpack_from('<I8fI', c, 0x1c + 40 * k) for k in range(n))}
    dds = [m.start() for m in re.finditer(re.escape(b'DDS ' + struct.pack('<I', 124)), c)]
    pages, out = {}, {}
    for h in hashes:
        r = recs[h]
        if r[9] not in pages:
            o = dds[r[9]]
            ph, pw = struct.unpack_from('<2I', c, o + 12)
            if c[o + 84:o + 88] != b'DXT3':
                raise SystemExit('PC hud_elements page %d is not DXT3' % r[9])
            body = c[o + 128:o + 128 + pw * ph]
            pages[r[9]] = (body, vc.decode_dxt(body, pw, ph, 0x87), pw, ph)
        body, px, pw, ph = pages[r[9]]
        x0, y0, x1, y1 = (int(round(v)) for v in (r[1] * pw, r[2] * ph, r[5] * pw, r[6] * ph))
        pic = bytearray()
        for y in range(y0, y1):
            for x in range(x0, x1):
                i = 4 * (y * pw + x)
                a = body[16 * (y // 4 * (pw // 4) + x // 4) + y % 4 * 2 + x % 4 // 2] >> 4 * (x & 1) & 15  # DXT3's 4-bit alpha
                pic += bytes((px[i], px[i + 1], px[i + 2], a * 17))
        out[h] = (bytes(pic), x1 - x0, y1 - y0)
    return out


_pc_racer_heads = None


def pc_racer_icons(data):
    global _pc_racer_heads
    import hashlib
    import ui_logo
    if _pc_racer_heads is None:
        got = pc_hud_pictures(PC_RACER_ICONS.values())
        _pc_racer_heads = {h: got[p] for h, p in PC_RACER_ICONS.items()}
    code = open(os.path.join(ROOT, 'tools', 'ui_logo.py'), 'rb').read()
    key = hashlib.sha1(data + code + repr(sorted(_pc_racer_heads.items())).encode()).hexdigest()[:20]
    path = os.path.join(ROOT, 'out', 'cache', 'ui_logo', key + '.stz')
    if os.path.exists(path):
        return open(path, 'rb').read()
    out = ui_logo.fill_images(data, _pc_racer_heads)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, 'wb').write(out)
    return out


def upscale_remaining_ui(z):
    """UI_UPSCALE files the build did not otherwise change: written upscaled from the OBB."""
    import layout_learn
    obb = layout_learn.obb()
    for n in sorted(obb.namelist()):
        if (n.endswith('.stz') and '/ui/felores/' in n and n.split('/')[-2] in UI_UPSCALE | {'iOSFruitMachine'} and
                n not in _ui_written):
            write_ui(z, n, obb.read(n))


# the owner's own iOS copy (read only): original/ (the owner's files, gitignored), else where it was first put
IOS_IPA = next((p for p in (os.path.join(ROOT, 'original', 'Sonic Transformed v1.7.ipa'),
                            os.path.expanduser('~/SAART/iOS/Sonic Transformed v1.7.ipa')) if os.path.exists(p)),
               os.path.join(ROOT, 'original', 'Sonic Transformed v1.7.ipa'))
FE3D_ORIGINAL = ('BlueSky folder', 'BlueSkySun light', 'Sky Sanctuary cloud root')


def ios_fe3d_cpu():
    """The front-end scene's CPU stream from the owner's iOS v1.7 .ipa (hd pack, frontend/fe3d/fe3d.mux.sip, MuxFDMR
    v2), or None without the .ipa."""
    import zipfile
    if not os.path.exists(IOS_IPA):
        return None
    z = zipfile.ZipFile(IOS_IPA)
    base = 'Payload/SegaSonicTransformed.app/data/pack/data/'
    key, magic = vita_pack.key_and_magic()
    tmp = os.path.join(ROOT, 'out', 'tmp')
    os.makedirs(tmp, exist_ok=True)
    toc = os.path.join(tmp, 'ios_hd.toc')
    open(toc, 'wb').write(z.read(base + 'hd.toc'))
    ent = {p: (o, n) for p, d, o, n in vita_pack.entries(vita_pack.load_toc(toc, key, magic)) if not d}
    o, n = ent['frontend/fe3d/fe3d.mux.sip']
    with z.open(base + 'hd.M00') as f:
        f.seek(o)
        return vita_pack.mux_streams(f.read(n))[0]


def fe3d_original_menu():
    """Fe3d with the original menu sky (owner, 2026-10-23). The owner's modded OBB changed the front-end scene; the
    owner's iOS v1.7 copy has it unmodded (same resources in the same order, version 39; iOS-only differences are its
    textures, shaders and shader hashes). Resource by resource the mod: switched the BlueSky folder off (0x2186),
    gave it SpaceSky's id (69aa0220, original 8fbbc100) and moved / scaled it; re-aimed the BlueSkySun, SnowSkySun and
    SpaceSkySun lights; zeroed a reference in the Sky Sanctuary cloud root entity (the rolling clouds' link: restoring
    only the folder showed a blue sky without clouds, 2026-10-22); shortened the shadow ranges; doubled some sky
    materials' colour multipliers. Taken from iOS here: FE3D_ORIGINAL (the menu's sky set). The other sky sets, the
    shadow node and the materials stay as the mod has them. None without the .ipa (the mod's Fe3d stays)."""
    import layout_learn
    ios_cpu = ios_fe3d_cpu()
    if ios_cpu is None:  # silently falling back brought the mod's starfield back once (2026-10-23): stop instead
        raise SystemExit('no iOS copy at %s: the original menu sky needs it (move it back or update IOS_IPA)' % IOS_IPA)
    z = layout_learn.obb()
    res = vc.read_scene(z.read(FE3D_CPU), z.read(FE3D_CPU.replace('.cpu.', '.gpu.')))
    ios = vc.read_scene(ios_cpu, b'')
    if len(res) != len(ios) or any(a.type != b.type for a, b in zip(res, ios)):
        raise SystemExit('Fe3d: the iOS scene does not line up with the OBB one')
    names = {int(l.split()[0], 16): l.split()[1] for l in open(os.path.join(ROOT, 'analysis', 'resource_type_names.txt'))}
    picked = []
    for k, (a, b) in enumerate(zip(res, ios)):
        t = names.get(a.type, '')
        what = None
        if t == 'SeInstanceFolderNode' and b'BlueSky\0' in a.payload and b'BlueSky\0' in b.payload:
            what = 'BlueSky folder'
        elif t == 'SeInstanceLightNode' and b'BlueSkySun' in b.payload:
            what = 'BlueSkySun light'
        elif t == 'SeInstanceEntityNode' and b'skysanctuaryclouds_entity.mb:se_entity_root_skysanctuaryclouds.model' in a.payload:
            what = 'Sky Sanctuary cloud root'
        if what and a.payload != b.payload:
            res[k] = vc.Resource(b.type, b.version, b.header, b.payload, list(b.fixups), a.gpu)
            res[k].fixup_size = getattr(b, 'fixup_size', 0)
            picked.append(what)
    if sorted(picked) != sorted(FE3D_ORIGINAL):
        raise SystemExit('Fe3d: restored %s, expected %s' % (picked, FE3D_ORIGINAL))
    # the BlueSky set's panorama (podiumbluesky_diff, 256 x 256: "very low quality", owner 2026-10-25) -> the
    # 4096 x 1024 dome picture made for it on 2026-10-23 (menu_sky_texture), now under the rolling clouds
    tex = [j for j, r in enumerate(res) if r.type == vc.TEXTURE_TYPE and b'skydome/sourceimages/podiumbluesky_diff.tga' in r.payload[0x40:0x140]]
    if len(tex) != 1:
        raise SystemExit('Fe3d menu sky: %d podiumbluesky_diff textures' % len(tex))
    res[tex[0]] = menu_sky_texture(res[tex[0]])
    tmp = os.path.join(ROOT, 'out', 'tmp')
    os.makedirs(tmp, exist_ok=True)
    vc.write_scene(res, os.path.join(tmp, 'fe3d_c'), os.path.join(tmp, 'fe3d_g'))
    return open(os.path.join(tmp, 'fe3d_c'), 'rb').read(), open(os.path.join(tmp, 'fe3d_g'), 'rb').read()


MENU_SKY_SIZE = (4096, 1024)
MENU_SKY_COPIES = 4  # mirrored copies of the picture around the dome (90 degrees each)


def dxt1_block(px):
    """16 (r, g, b) -> 8-byte DXT1 4-colour block: endpoints = the block's per-channel min / max (inset by 1/16),
    texels projected onto the endpoint line (fast; fine for soft cloud art)."""
    lo = [min(p[c] for p in px) for c in range(3)]
    hi = [max(p[c] for p in px) for c in range(3)]
    ins = [(hi[c] - lo[c]) / 16.0 for c in range(3)]
    lo = [lo[c] + ins[c] for c in range(3)]
    hi = [hi[c] - ins[c] for c in range(3)]

    def q(c):
        return (int(c[0] * 31 / 255 + 0.5) << 11) | (int(c[1] * 63 / 255 + 0.5) << 5) | int(c[2] * 31 / 255 + 0.5)
    c0, c1 = q(hi), q(lo)
    if c0 == c1:
        return struct.pack('<2HI', c0, c1, 0)
    if c0 < c1:
        c0, c1, hi, lo = c1, c0, lo, hi
    d = [hi[c] - lo[c] for c in range(3)]
    dd = d[0] * d[0] + d[1] * d[1] + d[2] * d[2] or 1.0
    bits = 0
    for i, p in enumerate(px):
        t = ((p[0] - lo[0]) * d[0] + (p[1] - lo[1]) * d[1] + (p[2] - lo[2]) * d[2]) / dd  # 0 = c1 .. 1 = c0
        k = int(t * 3 + 0.5)
        k = 0 if k < 0 else 3 if k > 3 else k
        bits |= (1, 3, 2, 0)[k] << (2 * i)  # palette: 0 = c0, 1 = c1, 2 = 2/3 c0 + 1/3 c1, 3 = 1/3 c0 + 2/3 c1
    return struct.pack('<2HI', c0, c1, bits)


def menu_sky_texture(template):
    """The menu dome's texture (replaces podiumbluesky_diff, 256 x 256: blurry on the menu, owner 2026-10-23).
    Picture: mobile's own cloud picture from the slot-machine loading screen (iOSFruitMachine page 0, image 960 x 540;
    nothing in the owner's files has the panorama larger). Dome mapping (podiumbluesky_sky vertices): u = azimuth
    0..1 once around, v = 0 zenith .. 0.98 horizon (linear in elevation). A single wrap stretched the picture 4x and
    put its fog band where the menu camera looks (almost all white, owner trace 1193). Now MENU_SKY_COPIES mirrored
    copies, 90 degrees each, keep the picture's own proportions (16:9 -> 50.6 degrees of elevation) with its bottom
    at the horizon; above it the sky continues as the picture's top colour deepening to the zenith.
    MENU_SKY_SIZE, DXT1 (engine format 4) with a full mip chain; cached in out/cache."""
    import layout_learn
    import ui_tiles
    W, H = MENU_SKY_SIZE
    cache = os.path.join(ROOT, 'out', 'cache', 'menu_sky_%dx%d_x%d_f22.bin' % (W, H, MENU_SKY_COPIES))
    mips = max(W, H).bit_length()
    if os.path.exists(cache):
        gpu = open(cache, 'rb').read()
    else:
        z = layout_learn.obb()
        s = ui_tiles.stz_sections(z.read('data/common/data/ui/felores/iOSFruitMachine/iOSFruitMachine_EN.stz'))
        tex, base, imgs = ui_tiles.ptex_images(s[3])
        h, uv, ti = next(i for i in imgs if i[0] == 0xdfc7ee09)  # the cloud picture (UV 0..0.938, 0..0.527 of page 0)
        rgb, tw, th = ui_tiles.texture_rgb(s[5], tex[ti])
        x0, y0, x1, y1 = uv[0] * tw, uv[1] * th, uv[4] * tw - 2, uv[5] * th - 1  # not the edge texels
        sw, sh = x1 - x0, y1 - y0

        def sample(fx, fy):
            fx, fy = min(max(fx, 0), tw - 1.001), min(max(fy, 0), th - 1.001)
            ix, iy = int(fx), int(fy)
            ax, ay = fx - ix, fy - iy
            i00, i01 = 3 * (iy * tw + ix), 3 * ((iy + 1) * tw + ix)
            return [(rgb[i00 + c] * (1 - ax) + rgb[i00 + 3 + c] * ax) * (1 - ay) +
                    (rgb[i01 + c] * (1 - ax) + rgb[i01 + 3 + c] * ax) * ay for c in range(3)]
        top = [sum(sample(x0 + sw * k / 63, y0 + 2)[c] for k in range(64)) / 64 for c in range(3)]
        zenith = [top[0] * 0.55, top[1] * 0.65, top[2] * 0.9]
        v_top = 1.0 - (90.0 * 9 / 16) / 90.0  # the picture's top edge (v); its bottom at the horizon (0.98)
        v_hor = 0.981
        feather = 0.22  # the picture's top edge cuts through clouds: a long fade into the sky above
        cw = W // MENU_SKY_COPIES
        level = [None] * (W * H)
        for y in range(H):
            v = (y + 0.5) / H
            t = (v - v_top) / (v_hor - v_top)
            for x in range(W):
                k, lx = divmod(x, cw)
                u = (lx + 0.5) / cw
                if k % 2:
                    u = 1.0 - u
                if t >= 0:
                    c = sample(x0 + u * sw, y0 + min(t, 1.0) * sh)
                    if t < feather:
                        f = t / feather
                        c = [top[i] * (1 - f) + c[i] * f for i in range(3)]
                else:
                    f = min(1.0, -t * (v_hor - v_top) / v_top)
                    f = f * f * (3 - 2 * f)
                    c = [top[i] * (1 - f) + zenith[i] * f for i in range(3)]
                level[y * W + x] = c
        gpu, lw, lh = bytearray(), W, H
        while True:
            lvl = bytearray()
            for by in range(0, max(lh, 4), 4):
                for bx in range(0, max(lw, 4), 4):
                    lvl += dxt1_block([level[min(by + j, lh - 1) * lw + min(bx + i, lw - 1)] for j in range(4) for i in range(4)])
            gpu += lvl + vc.guard(len(lvl))
            if lw == 1 and lh == 1:
                break
            nw, nh = max(lw // 2, 1), max(lh // 2, 1)
            nxt = [None] * (nw * nh)
            for y in range(nh):
                y0_, y1_ = min(2 * y, lh - 1), min(2 * y + 1, lh - 1)
                for x in range(nw):
                    x0_, x1_ = min(2 * x, lw - 1), min(2 * x + 1, lw - 1)
                    a_, b_, c_, d_ = level[y0_ * lw + x0_], level[y0_ * lw + x1_], level[y1_ * lw + x0_], level[y1_ * lw + x1_]
                    nxt[y * nw + x] = [(a_[i] + b_[i] + c_[i] + d_[i]) / 4 for i in range(3)]
            level, lw, lh = nxt, nw, nh
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        open(cache, 'wb').write(bytes(gpu))
    p = template.payload
    name = p[0x40:p.index(b'\0', 0x40)]
    out = bytearray(0x40)
    struct.pack_into('<16I', out, 0, template.name_hash, 1, 0x40, W, H, 1, 4, mips, 0, 0, 0xb4000017, 0, 0, 0, len(gpu), 0)
    out += name + b'\0'
    return vc.Resource(vc.TEXTURE_TYPE, template.version, template.header, bytes(out), [(0x8, 0), (0x24, 0), (0x34, 0x10)],
                       bytes(gpu))


def fe3d_menu_sky():
    """Fe3d with a cloudy menu sky (owner, 2026-10-23). The menus draw the SpaceSky set (the owner's modded Fe3d; its
    lighting is kept: restoring BlueSky's folder changed the character-select lighting and still showed no clouds,
    2026-10-22). The Vita has no menu sky to take: its BlueSky dome texture is a 16 x 8 placeholder and its clouds are
    particle layers around the floating islands. Mobile's own sky is reused:
      - SpaceSky's dome model (se_sky_starlightcarnival: tilted cards made for a starfield; a panorama on them came
        out as a kaleidoscope, owner trace 1767) is replaced by a copy of the podium's blue-sky dome
        (podiumbluesky_sky, podiumbluesky_diff_mat) under SpaceSky's model hash (sky nodes name their model; it is
        found by hash); its texture podiumbluesky_diff (also the podium's) becomes menu_sky_texture;
      - the milky-way band and the planet instances switched off (flags 0x2187 -> 0x2186)."""
    import layout_learn
    z = layout_learn.obb()
    res = vc.read_scene(z.read(FE3D_CPU), z.read(FE3D_CPU.replace('.cpu.', '.gpu.')))
    models = {}
    for k, r in enumerate(res):
        if r.type == vc.MODEL_TYPE:
            m = re.search(rb'scenes/(\w+)\.mb:', r.payload)
            if m:
                models.setdefault(m.group(1).decode(), []).append(k)
    if len(models.get('spacesky_sky', [])) != 1 or len(models.get('podiumbluesky_sky', [])) != 1:
        raise SystemExit('Fe3d menu sky: dome models not as expected')
    k, src = models['spacesky_sky'][0], res[models['podiumbluesky_sky'][0]]
    p = bytearray(src.payload)
    struct.pack_into('<I', p, 0, res[k].name_hash)
    copy = vc.Resource(src.type, src.version, src.header, bytes(p), list(src.fixups), src.gpu)
    copy.fixup_size = getattr(src, 'fixup_size', 0)
    res[k] = copy
    tex = [j for j, r in enumerate(res) if r.type == vc.TEXTURE_TYPE and b'skydome/sourceimages/podiumbluesky_diff.tga' in r.payload[0x40:0x140]]
    if len(tex) != 1:
        raise SystemExit('Fe3d menu sky: %d podiumbluesky_diff textures' % len(tex))
    res[tex[0]] = menu_sky_texture(res[tex[0]])
    off = [r for r in res if r.type == ENTITY_INSTANCE_TYPE and struct.unpack_from('<2I', r.payload, 12) == (0x2187, 0x2187)
           and re.search(rb'scenes/(spaceplanet_entity\.mb:se_entity_root_spaceplanet|spacemilkyway_entity\.mb:se_entity_root_milkyway)\.model',
                         r.payload[:0x300])]
    if len(off) != 2:
        raise SystemExit('Fe3d menu sky: %d planet/milky-way instances (expected 2)' % len(off))
    for r in off:
        p = bytearray(r.payload)
        struct.pack_into('<2I', p, 12, 0x2186, 0x2186)
        r.payload = bytes(p)
    tmp = os.path.join(ROOT, 'out', 'tmp')
    os.makedirs(tmp, exist_ok=True)
    vc.write_scene(res, os.path.join(tmp, 'fe3d_c'), os.path.join(tmp, 'fe3d_g'))
    return open(os.path.join(tmp, 'fe3d_c'), 'rb').read(), open(os.path.join(tmp, 'fe3d_g'), 'rb').read()


# Grand Prix: the console's cups replace mobile's (owner, 2026-10-23, option 1). GameDatabase::SetupReloadSpreadSheets
# (ELF 0x4dbd64) loads GameData\GP_%d.dat for 1..20 and keeps the ones that exist (m_uNumGPS = their count); a cup's
# events are its GPEvents rows (GPInfo holds up to ~11, 0x28 bytes each from +0x54; GameDatabase::SetupGPData).
# Vita gp_1..5 = 5 cups of 4 races (gp_6..10 repeat them); mobile had 7 of 3. Each new GP_k keeps mobile GP_k's GPInfo
# (rewards, unlocks, trophy, audio) and gets the Vita cup's 4 events; GP_6 and GP_7 are deleted (OBB overlay marker).
CONSOLE_GP_CUPS = 5
# Cups whose tracks come from another console cup (owner, 2026-11-10: swap the Arcade and Console cups' tracks): {cup:
# console cup it takes its four tracks from}. The cup itself (name, trophy, unlocks, the Arcade Cup -> Outrun Bay in
# Quick Race check) stays.
GP_TRACKS_FROM = {4: 5, 5: 4}
# unlocks of the removed mobile cups moved onto a console cup: {cup: [(mobile cup, its unlock slot)]} into the cup's free
# slots. Mobile: GP1-4 upgrade tiers 1-4, GP5 Eggman, GP6 Metal Sonic, GP7 Shadow (+ each cup's trophy); owner,
# 2026-10-23: the 5th cup unlocks Eggman and Metal Sonic (Shadow moved to World Tour chapter 2, owner 2026-10-23).
GP_MOVED_UNLOCKS = {5: [(6, 1)]}
# characters a console cup unlocks in addition, {cup: [character]} into its free unlock slots (Unlock<n>_Type
# 'character', _Item its hash, as mobile GP5 unlocks Eggman). Ryo (no Vita route: the Vita has no Ryo; mobile unlocked
# him by weekly challenges) unlocks with the Arcade Cup (owner, 2026-10-28: locked from the start, unlocked by a cup).
GP_CHARACTER_UNLOCKS = {4: ['dragon']}
# testing (owner, 2026-10-23): every console cup unlocked (GPInfo 0xa35d16a4 = 1, as cup 1 has; the column that opened
# the World Tour chapters). Set False to restore the progression.
GP_TEST_UNLOCK_ALL = False  # owner, 2026-10-24: progression relocked (was True for testing)
GP_DAT = 'data/common/data/Gamedata/GP_%d.dat'
OBB_DELETE = 'SAARTPLUS_DELETE/'  # runtime/obb_overlay.cpp: an empty add-on entry here hides that OBB file
VITA_GP_TRACK = {'samba': 'classic_d', 'classic_d': 'samba'}  # Vita track -> SAART+ Tracks.dat row (TRACK_RENAMES ...)


ALT_DEFAULT = 0x6f6ec300  # Tracks.dat AltTrackImageHash of rows mobile has no cup picture for (also SumoToolIconHash)


def _mobile_gp_values(column):
    """{track hash: value of `column`} from mobile's own cup events (first seen)."""
    import layout_learn
    import ssrt
    from sumo_hash import sumo_hash
    obb, out, k = layout_learn.obb(), {}, 1
    while (GP_DAT % k) in obb.namelist():
        for t, p in ssrt.parse_all(obb.read(GP_DAT % k))[1]:
            for r in t.rows:
                if r.get(sumo_hash('Track')) is not None:
                    out.setdefault(r.get(sumo_hash('Track')), r.get(column))
        k += 1
    return out


def _console_cup_rows():
    """[[SAART+ Tracks.dat row]] per console cup, in race order."""
    import ssrt
    from sumo_hash import sumo_hash
    import layout_learn
    names = [r.name.decode() for t, p in ssrt.parse_all(layout_learn.obb().read(TRACKS_DAT))[1] for r in t.rows]
    by_hash = {sumo_hash(n): n for n in names}
    cups = []
    for cup in range(1, CONSOLE_GP_CUPS + 1):
        rows = []
        for t, p in ssrt.parse_all(vita_pack.read_file(VITA, 'gamedata/gp_%d.dat' % GP_TRACKS_FROM.get(cup, cup)))[1]:
            for r in t.rows:
                v = r.get(sumo_hash('Track'))
                if v is not None:
                    vname = by_hash.get(v)
                    rows.append(VITA_GP_TRACK.get(vname, vname))
        cups.append(rows)
    return cups


def gp_alt_pictures():
    """{Tracks.dat row: Vita art track} for console cup tracks with no square cup picture (neither a mobile cup event's
    nor a real one in Tracks.dat): ui_tracks makes them from the Vita's next-race art."""
    import ssrt
    import layout_learn
    from sumo_hash import sumo_hash
    alt = sumo_hash('AltTrackImageHash')
    mobile = _mobile_gp_values(alt)
    rows = {r.name.decode(): r for t, p in ssrt.parse_all(layout_learn.obb().read(TRACKS_DAT))[1] for r in t.rows}
    art = {v: k for k, v in VITA_GP_TRACK.items()}  # SAART+ row -> Vita track (its art)
    out = {}
    for cup in _console_cup_rows():
        for row in cup:
            if sumo_hash(row) in mobile or rows[row].get(alt) not in (None, ALT_DEFAULT):
                continue
            out[row] = art.get(row, row)
    return out


def merge_rows(*dicts):
    """{row: {column: value}} dicts merged per row (later ones win per column, not per row)."""
    out = {}
    for d in dicts:
        for row, cols in d.items():
            out.setdefault(row, {}).update(cols)
    return out


def console_gp_cups(tracks_dat):
    """{OBB entry: data} for the console cups (GP_1..CONSOLE_GP_CUPS) and the deletion markers of mobile's others.
    Event fields: Track = the SAART+ row; AltTrackImageHash and the name text from that Tracks.dat row (as mobile's
    events match theirs); 0xbb5490a9 (not a UI image; per track, differs between the builds) from a mobile event of the
    same track if there is one, else from the Vita event; order (0x81aa7db7) 1..4; the rest as mobile's first event."""
    import layout_learn
    import ssrt
    from sumo_hash import sumo_hash
    obb = layout_learn.obb()
    TRACK, ALT, NAME, X, ORDER = (sumo_hash('Track'), sumo_hash('AltTrackImageHash'), sumo_hash('TrackNameHash'),
                                  0xbb5490a9, 0x81aa7db7)
    MIRRORED = sumo_hash('Mirrored')
    rows = {r.name.decode(): r for t, p in ssrt.parse_all(tracks_dat)[1] for r in t.rows}
    mobile_x = {}
    k = 1
    while (GP_DAT % k) in obb.namelist():
        for t, p in ssrt.parse_all(obb.read(GP_DAT % k))[1]:
            for r in t.rows:
                if r.get(TRACK) is not None:
                    mobile_x.setdefault(r.get(TRACK), r.get(X))
        k += 1
    mobile_cups = k - 1
    mobile_alt = _mobile_gp_values(ALT)
    out = {}
    for cup in range(1, CONSOLE_GP_CUPS + 1):
        vita = []
        for t, p in ssrt.parse_all(vita_pack.read_file(VITA, 'gamedata/gp_%d.dat' % GP_TRACKS_FROM.get(cup, cup)))[1]:
            for r in t.rows:
                if r.get(TRACK) is not None:
                    vita.append(r)
        head, tabs = ssrt.parse_all(obb.read(GP_DAT % cup))
        new_tabs = []
        for t, pool in tabs:
            if t.name == b'GPInfo' and GP_TEST_UNLOCK_ALL:
                t.rows[0].set(0xa35d16a4, 1)
            if t.name == b'GPInfo' and cup in GP_MOVED_UNLOCKS:
                info = t.rows[0]
                free = [i for i in range(1, 6) if info.get(sumo_hash('Unlock%d_Type' % i)) == sumo_hash('default')]
                for (src_cup, slot), dst in zip(GP_MOVED_UNLOCKS[cup], free):
                    src = next(x for tt, pp in ssrt.parse_all(obb.read(GP_DAT % src_cup))[1] if tt.name == b'GPInfo' for x in tt.rows)
                    for part in ('Type', 'Item'):
                        info.set(sumo_hash('Unlock%d_%s' % (dst, part)), src.get(sumo_hash('Unlock%d_%s' % (slot, part))))
                if len(free) < len(GP_MOVED_UNLOCKS[cup]):
                    raise SystemExit('GP%d: not enough free unlock slots' % cup)
            if t.name == b'GPInfo' and cup in GP_CHARACTER_UNLOCKS:
                info = t.rows[0]
                free = [i for i in range(1, 6) if info.get(sumo_hash('Unlock%d_Type' % i)) == sumo_hash('default')]
                if len(free) < len(GP_CHARACTER_UNLOCKS[cup]):
                    raise SystemExit('GP%d: not enough free unlock slots for %s' % (cup, GP_CHARACTER_UNLOCKS[cup]))
                for name, dst in zip(GP_CHARACTER_UNLOCKS[cup], free):
                    if not (info.set(sumo_hash('Unlock%d_Type' % dst), UNLOCK_CHARACTER) and
                            info.set(sumo_hash('Unlock%d_Item' % dst), sumo_hash(name))):
                        raise SystemExit('GP%d: no Unlock%d columns' % (cup, dst))
            if t.name != b'GPEvents':
                new_tabs.append((t, pool))
                continue
            pool = bytearray(pool)
            tmpl = t.rows[0]
            events = []
            for i, v in enumerate(vita, 1):
                name = 'gp%dev%d' % (cup, i)
                old = next((r for r in t.rows if r.name == name.encode()), None)
                vt = v.get(TRACK)
                vname = next((n for n in rows if sumo_hash(n) == vt), None)
                row_name = VITA_GP_TRACK.get(vname, vname) if vname else None
                if row_name not in rows:
                    raise SystemExit('GP%d event %d: Vita track %08x has no SAART+ Tracks.dat row' % (cup, i, vt))
                tr = rows[row_name]
                th = sumo_hash(row_name)
                fields = []
                for c, ty, val in (old or tmpl).fields:
                    if isinstance(val, tuple):
                        if old is None:  # Parameter / DisplayName strings: this event's name
                            val = ('pool', len(pool))
                            pool += name.encode() + b'\0'
                    elif c == TRACK:
                        val = th
                    elif c == ALT:
                        val = mobile_alt.get(th, tr.get(ALT) if tr.get(ALT) is not None else val)
                    elif c == NAME:
                        val = tr.get(NAME) if tr.get(NAME) is not None else v.get(NAME)
                    elif c == X:
                        val = mobile_x.get(th, v.get(X))
                    elif c == ORDER:
                        val = i
                    elif c == MIRRORED:  # the console event's (owner, 2026-11-10: cups 3-5 raced mirrored - mobile's
                        val = v.get(MIRRORED) or 0  # own later cups mirror some races; the console's cups 1-5 none)
                    elif old is None and c == sumo_hash('SumoToolRefHash'):
                        val = sumo_hash(name)
                    fields.append([c, ty, val])
                events.append(ssrt.Row(old.hash if old else sumo_hash(name), name.encode(), fields))
            new_tabs.append((ssrt.Table(t.hash, t.name, t.extra, events), bytes(pool)))
        out[GP_DAT % cup] = ssrt.pack_all(head, new_tabs)
    if GP_MIRROR_CUPS:
        out.update(gp_mirror_cups(out))
    for cup in range(CONSOLE_GP_CUPS + 1 + (CONSOLE_GP_CUPS if GP_MIRROR_CUPS else 0), mobile_cups + 1):
        out[OBB_DELETE + GP_DAT % cup] = b''
    print('console Grand Prix cups:', CONSOLE_GP_CUPS, '(mobile had %d)' % mobile_cups)
    return out


# Mirror cups (owner, 2026-11-10: "duplicate the Grand Prix pamphlets ... '--- Cup Mirror' with the mirrored tracks"):
# GP_6..10 = cups 1..5 again, every race Mirrored, named '<CUP> CUP MIRROR'. The game takes up to 20 GP files
# (GameDatabase m_uNumGPS), its save keeps 20 cup records by GPInfo row hash (cASNProfile::OnLoad2 0x473f34..), the cup
# screen has 20 header slots and 80 rows (ciOSEventSelectGrandPrix::SetupAccordionForGrandPrix; 10 cups x 6 = 60), and
# HandleUnlockGP (0x48f440) knows the items 'gp1'..'gp10'. A cup's name is the text of its row hash (iOSMainFE: 'GP4' =
# ARCADE CUP); column 0x65882d17 is its unlock popup's line (iOSPopups), HowToUnlockDescHash its locked popup's line.
# Rewards: none (no upgrade tiers, trophies or racers; rings and stars as any race). Order (owner): the CONSOLE CUP
# opens the first mirror cup, each mirror cup the next - an unlock of type GP (0xc73d441f) in the previous cup's GPInfo;
# runtime/mobile_tour.cpp gives it on load for cups already finished, and counts only cups 1..5 for the Mobile Tour.
GP_MIRROR_CUPS = True
UNLOCK_GP = 0xc73d441f
GP_POPUP_LINE = 0x65882d17


def gp_mirror_name(cup):
    return '%s CUP MIRROR' % GP_CUP_NAMES[cup]


def gp_mirror_texts():
    """{hash: bytes}: the mirror cups' names (iOSMainFE), unlock popup lines (iOSPopups), locked lines (common strings)."""
    names, popup, locked = {}, {}, {}
    for cup in range(1, CONSOLE_GP_CUPS + 1):
        m = cup + CONSOLE_GP_CUPS
        names[sumo_hash('GP%d' % m)] = gp_mirror_name(cup).encode()
        popup[sumo_hash('SAARTPLUS_GP%d_AVAILABLE' % m)] = ('The %s Grand Prix is now available!' % gp_mirror_name(cup)).encode()
        prev = '%s CUP' % GP_CUP_NAMES[CONSOLE_GP_CUPS] if cup == 1 else gp_mirror_name(cup - 1)
        locked[sumo_hash('SAARTPLUS_GP%d_LOCKED' % m)] = ('Unlock this GRAND PRIX by finishing the %s on the podium!' % prev).encode()
    return names, popup, locked


def gp_mirror_cups(out):
    """{OBB entry: data}: GP_6..10 from the console cups already in out (their GP_1..5 entries are given their unlock)."""
    import ssrt
    UNLOCKED, DEFAULT, MIRRORED = 0xa35d16a4, sumo_hash('default'), sumo_hash('Mirrored')
    HOW_DESC = 0x24374f96
    add = {}
    def unlocks_next(data, nxt):
        head, tabs = ssrt.parse_all(data)
        for t, pool in tabs:
            if t.name != b'GPInfo':
                continue
            info = t.rows[0]
            free = [i for i in range(1, 6) if info.get(sumo_hash('Unlock%d_Type' % i)) == DEFAULT]
            if not free:
                raise SystemExit('GP%d: no free unlock slot' % (nxt - 1))
            info.set(sumo_hash('Unlock%d_Type' % free[0]), UNLOCK_GP)
            info.set(sumo_hash('Unlock%d_Item' % free[0]), sumo_hash('gp%d' % nxt))
        return ssrt.pack_all(head, tabs)
    for cup in range(1, CONSOLE_GP_CUPS + 1):
        m = cup + CONSOLE_GP_CUPS
        head, tabs = ssrt.parse_all(out[GP_DAT % cup])
        new_tabs = []
        for t, pool in tabs:
            pool = bytearray(pool)
            rows = []
            for r in t.rows:
                if t.name == b'GPInfo':
                    name = 'GP%d' % m
                elif t.name == b'GPEvents' and r.get(sumo_hash('Track')) is not None:
                    name = r.name.decode().replace('gp%dev' % cup, 'gp%dev' % m, 1)
                    if name == r.name.decode():
                        raise SystemExit('GP%d: event row %r not named gp%dev..' % (cup, r.name, cup))
                else:
                    rows.append(r)
                    continue
                at = len(pool)
                pool += name.encode() + b'\0'
                fields = [[c, ty, ('pool', at) if isinstance(v, tuple) else v] for c, ty, v in r.fields]
                row = ssrt.Row(sumo_hash(name), name.encode(), fields)
                if t.name == b'GPInfo':
                    row.set(UNLOCKED, 0)
                    for i in range(1, 6):
                        row.set(sumo_hash('Unlock%d_Type' % i), DEFAULT)
                        row.set(sumo_hash('Unlock%d_Item' % i), DEFAULT)
                    if not (row.set(GP_POPUP_LINE, sumo_hash('SAARTPLUS_GP%d_AVAILABLE' % m)) and
                            row.set(HOW_DESC, sumo_hash('SAARTPLUS_GP%d_LOCKED' % m))):
                        raise SystemExit('GP%d: GPInfo has no popup line columns' % m)
                elif not row.set(MIRRORED, 1):
                    raise SystemExit('GP%d: event %s has no Mirrored column' % (m, name))
                rows.append(row)
            new_tabs.append((ssrt.Table(t.hash, t.name, t.extra, rows), bytes(pool)))
        add[GP_DAT % m] = ssrt.pack_all(head, new_tabs)
    out[GP_DAT % CONSOLE_GP_CUPS] = unlocks_next(out[GP_DAT % CONSOLE_GP_CUPS], CONSOLE_GP_CUPS + 1)  # (copies made first:
    for m in range(CONSOLE_GP_CUPS + 1, 2 * CONSOLE_GP_CUPS):                                       # no unlock copied)
        add[GP_DAT % m] = unlocks_next(add[GP_DAT % m], m + 1)
    print('mirror Grand Prix cups: GP_%d..%d' % (CONSOLE_GP_CUPS + 1, 2 * CONSOLE_GP_CUPS))
    return add


# Vita tracks that replace a mobile track rather than being added: {Vita track: (mobile level folder, scene file
# stem)}. Mobile's Samba is built from the Classic D level files with its performers and props removed; the console
# version (performers kept) replaces it (owner, 2026-10-22). Its navigation is byte-identical to mobile's, so mobile's
# nav, ghosts and game mode data stay, and mobile's own lighting.dat (baked for this course) is used.
TRACK_REPLACES = {'classic_d': ('samba', 'Samba')}
# ... and the rest of mobile's tracks (VITA_REPLACED_TRACKS), each over its own mobile folder / scene stem. Ten of the
# twelve have navigation byte-identical to the Vita's (checked 2026-10-24), so mobile's nav, ring-race / water-race
# navs, ghosts and mode data stay as for Samba. Panzer Dragoon (+0x80 bytes) and Seaside Hill (79k bytes differ, same
# size; mobile also re-baked its lighting) differ: TRACK_VITA_NAV ships the Vita's main nav with the Vita scene.
TRACK_REPLACES.update({'afterburner': ('afterburner', 'Afterburner'), 'allstarfinale': ('allstarfinale', 'AllStarFinale'),
                       'classic_a': ('classic_a', 'Classic_A'), 'classic_c': ('classic_c', 'Classic_C'),
                       'goldenaxe': ('goldenaxe', 'GoldenAxe'), 'jetsetradio': ('jetsetradio', 'JetSetRadio'),
                       'outrun': ('outrun', 'Outrun'), 'panzerdragoon': ('panzerdragoon', 'PanzerDragoon'),
                       'seasidehill2': ('seasidehill2', 'SeasideHill2'), 'shinobi': ('shinobi', 'Shinobi'),
                       'skysanctuary': ('skysanctuary', 'SkySanctuary'),
                       'starlightcarnival': ('starlightcarnival', 'StarlightCarnival')})
TRACK_VITA_NAV = {'panzerdragoon', 'seasidehill2'}
# Entities of a replaced track that only the Vita has and mobile's version of the track left out (payload substrings).
# Dragon Canyon's waterfall rapids (panzerdragoon_water.mb: the entity, its two models and the water3 foam material,
# watersurfacefoam_diff): drawn on mobile as solid light-blue foam over the ground before the cliff drop and large
# cyan sheets by the falls (owner's captures 10102 / 10577 / 12007, 2026-10-24); mobile has none of it.
# Dragon Canyon's waterfall rapids, dropped 2026-10-24 (light-blue sheet), restored 2026-10-26 (owner): the mobile
# vertex-colour shader ignored the vertex alpha the foam fades out with; runtime/gles_host.cpp patch_vertex_alpha_fs.
MOBILE_DROPPED_ENTITIES = {}
# ... and on every converted track ('*'): the Vita's star pickups (pickupstar_entity.mb: entity, models, nodes,
# material; 39-79 resources a track, nothing outside the group refers to them), which have no use on mobile (owner,
# 2026-10-24).
MOBILE_DROPPED_ENTITIES['*'] = (b'pickupstar_entity.mb',)
# Ocean View's Vita-only reduced palms (palmtrees_vita: node, model, 2 materials; nothing outside refers to them), replaced by
# mobile's full palms (MOBILE_VEGETATION)
MOBILE_DROPPED_ENTITIES['seasidehill2'] = (b'palmtrees_vita',)
# AfterBurner with the PC's environment bake (TRACK_PC_MODELS): the Vita's carrier bake (se_entity_afterburn_bakeddefinition_
# assets_..._carrier_entity.mb_se_entity_root_carrier, 86b5a9cb, 346 KB) - the PC's environment holds the carrier too
# (owner's recording 15-54-00, 2026-11-28: the deck flipping between planks and grey frame to frame, big shadows on / off)
# (dropped in round 3, undone the same day - owner: "ground is invisible and everyone falls through it": the entity carries the
# carrier's collision / ground, not only the drawn bake. Kept; the duplicate deck is to be dealt with on the drawing side.)
# MOBILE_DROPPED_ENTITIES['afterburner'] = (b'bakeddefinition_assets_default_levels_afterburner_scenes_carrier_entity',)
STAR_POD_TYPE, STAR_POD_MESSAGE = 0x01e95dc8, 0x54d8412f
# Vita tracks stored under another mobile track row: {Vita track: mobile row / level folder}. The Vita's own samba
# (Samba Studios: levels/samba models, its own navigation) is not in mobile at all; mobile's 'samba' row is Classic D
# (above), so Samba Studios takes the now unused 'classic_d' row (its leftover Overtake/Pursuit/Versus mode data was
# made for the Classic D course: use it for races / hot laps until P5 sorts the modes).
TRACK_RENAMES = {'samba': 'classic_d'}
# Picture columns (tools/ui_tracks.py) exchanged between two rows: mobile's 'samba' row (now the console Classic D,
# Sunshine Tour) carries the Samba Studios pictures (pirate ship and sun: the Vita's own gp_next_race_samba art) and the
# 'classic_d' row (now Samba Studios) the other; owner saw them reversed (2026-10-22).
PICTURE_SWAPS = [('samba', 'classic_d')]
PICTURE_COLUMNS = ['TrackSelectImageHash', 'GPAccordionCardRef', 'WTAccordionCardRef', 'DiffSelectScreenshotRef',
                   # ... and the name text key, World Tour island string and loading screen: the classic_d row (Samba
                   # Studios) was still named SUNSHINE TOUR (SumoToolRefString TRACK_CLASSICSAMBA) on the Grand Prix card
                   # and loaded Sunshine Tour's loading screen (owner, 2026-10-23)
                   'SumoToolRefString', 'WT2DIslandString', 'LoadingScreenFile',
                   # ... and every other per-content value: the cards' race name (SumoToolAccordionNameRef ->
                   # TrackInfo +0x168, the GP card text; cup 5 race 1 still said SAMBA STUDIOS, owner 2026-10-23), the
                   # carousel icon, the announcer's name for the track, the loading screen texture / scene
                   'SumoToolAccordionNameRef', 'CarouselIconHash', 'AnnouncerNameHash', 'AnnouncerNameMirrorHash',
                   'LoadingScreenTexture', 'LoadingScreenScene']
# ... and the audio: Samba Studios played Sunshine Tour's music (Play_Classic_Samba_Music, bank
# ASN_Track_Classic_Samba), which has no water section, so the music stopped in Samba Studios' water sections
# (owner, 2026-10-22). Every console music bank is in the mobile SoundBanks.pck (ASN_Track_Samba 306 KB).
AUDIO_COLUMNS = ['SoundBank', 'MusicPlay', 'MusicStop', 'PlayAmbience', 'StopAmbience']


def swapped_pictures(tracks):
    """{row: {column: value}} exchanging the picture and audio columns of PICTURE_SWAPS rows (when both are built)."""
    import layout_learn
    import ssrt
    head, tables, pool = ssrt.parse(layout_learn.obb().read(TRACKS_DAT))
    rows = {r.name.decode(): r for r in tables[0].rows}
    built = {TRACK_REPLACES[t][0] if t in TRACK_REPLACES else TRACK_RENAMES.get(t, t) for t in tracks}
    out = {}
    for a, b in PICTURE_SWAPS:
        if a in built and b in built:
            for x, y in ((a, b), (b, a)):
                out[x] = {c: rows[y].get(sumo_hash(c)) for c in PICTURE_COLUMNS}
            # audio, both ways: Samba Studios (classic_d row) gets mobile Samba's music (its water transitions work), Sunshine Tour (samba
            # row) its own, Play_Classic_Samba_Music / ASN_Track_Classic_Samba (owner, 2026-12-23: "This track uses sambas music which is
            # incorrect"). One way only from 2026-10-23, when it was silent on the device - with mobile's sound packages; the Vita's, shipped since
            # 2026-10-25, hold its event, 59 segments and their streams (its own theme 146781c5, 6.5 MB)
            for x, y in ((a, b), (b, a)):
                out[x].update({c: rows[y].get(sumo_hash(c)) for c in AUDIO_COLUMNS})
    return out


# Tracks whose racer lighting grid is flattened to its average (sun direction terms kept): on the converted
# Afterburner the road is shaded with the grid sample of one place that follows the player (one gLightAmbient for
# every road draw of a frame, 1.21/1.19/1.08 in capture 2430 vs 1.47/1.67/1.86 in 4513), so the whole deck pulsed
# brighter / darker while driving (owner, 2026-10-25). Mobile's own road was lightmapped and never showed it.
SH_FLAT_TRACKS = {'afterburner'}


def flat_sh(r):
    """An SlShData resource with one sample: the mean of r's samples (all 12 terms)."""
    p, D = r.payload, 16
    n = struct.unpack_from('<I', p, D + 4)[0]
    sp, sn, clamp, cell = struct.unpack_from('<4f', p, D + 8)
    C = D + 0x30 + 8 * n
    mean = [0.0] * 12
    for i in range(n + 1):
        for k, b in enumerate(struct.unpack_from('<12b', p, C + 12 * i)):
            mean[k] += b * (sp if b >= 0 else sn) / (n + 1)
    pos = max(max(mean), 1e-6) / 127
    neg = max(-min(mean), 1e-6) / 127
    q = [max(-127, min(127, round(v / (pos if v >= 0 else neg)))) for v in mean]
    data = struct.pack('<2I4f2I3If', 1, 1, pos, neg, clamp, cell, 1, 3, 0, 0, 0, 1.0)
    data += struct.pack('<2I', 0, 0xffffffff) + struct.pack('<12b', *q) * 2
    payload = struct.pack('<4I', 0x5c0ffee1, 1, 16 + len(data), 0) + data + b'lighting.dat\0'
    header = (SH_DATA_TYPE, 39, 0, 0, 0, 0) + tuple(r.header[6:8])
    return vc.Resource(SH_DATA_TYPE, 39, header, payload, [(8, 0)], b'')


def mobile_sh_data(folder, stem):
    """The mobile scene's own SlShData (lighting.dat), or None."""
    import layout_learn
    z = layout_learn.obb()
    name = 'data/hd/data/levels/%s/%s.etc.cpu.sao' % (folder, stem)
    return next((r for r in vc.read_scene(z.read(name), b'') if r.type == SH_DATA_TYPE), None)


EXPOSURE_TYPES = (0x086c1273, 0x0288446e)  # SeMobileExposureDefinitionNode, SeMobileExposureInstanceNode
EXPOSURE_DEFAULT = ('seasidehill2', 'SeasideHill2')


def mobile_exposure_nodes(folder, stem):
    """The mobile scene's exposure definition + instance (every stock track has one pair; mobile-only: the Vita has
    none). Root nodes: the instance names only its definition (by id at +312), no parent."""
    import layout_learn
    z = layout_learn.obb()
    res = vc.read_scene(z.read('data/hd/data/levels/%s/%s.etc.cpu.sao' % (folder, stem)), b'')
    out = [r for t in EXPOSURE_TYPES for r in res if r.type == t]
    if len(out) != 2:
        raise SystemExit('%s: %d exposure nodes' % (stem, len(out)))
    return out


_SHARED_DEFS = None
_DEF_LABEL = re.compile(rb'(SeDefinition[A-Za-z]+_[A-Za-z0-9_]+|assets/default/[ -~]+?\.(?:mb|tga|dds)[ -~]*)')


def _def_label(r):
    m = _DEF_LABEL.search(r.payload[:0x400])
    return m.group(1) if m else None


def instance_types():
    """Resource type ids of instance nodes (analysis/resource_type_names.txt: FNV-1 >> 4 of every class name)."""
    out = set()
    for line in open(os.path.join(ROOT, 'analysis', 'resource_type_names.txt')):
        h, name = line.split()
        if 'Instance' in name:
            out.add(int(h, 16))
    return out


def shared_scene_definitions():
    """(names defined by the shared effect scenes (genericfx, vanityfx, weapons), names stock tracks keep anyway).
    Definition nodes carry no name hash, so shared_scene_resources() does not see them."""
    global _SHARED_DEFS
    if _SHARED_DEFS is None:
        import layout_learn
        z = layout_learn.obb()
        shared, kept = set(), set()
        for n in z.namelist():
            if n.endswith('.cpu.sao') and any(k in n.lower() for k in ('genericfx', 'vanityfx', 'weapons')):
                shared |= {_def_label(r) for r in vc.read_scene(z.read(n), b'')} - {None}
        for n in z.namelist():
            if n.startswith('data/hd/data/levels/') and n.endswith('.etc.cpu.sao'):
                kept |= {_def_label(r) for r in vc.read_scene(z.read(n), b'')} & shared
        _SHARED_DEFS = (shared, kept)
    return _SHARED_DEFS


WATER_SHADER5 = 0x0b5f60fb  # WaterShader5DefinitionNode (the Water13 surfaces' shader on the Vita tracks)
# WaterShader5 nodes are kept exactly as on the Vita. Three attempts to retune their fields for mobile (absolute
# mobile values; then only 0xc0 / 0xc4 as glint sharpness / intensity) all left Samba Studios' water white (owner,
# 2026-10-22), while the untouched nodes drew it correctly apart from a repeating glint pattern. The field meanings
# were guessed, not traced; tracing OnUpdateMaterial 0x405a0c is the way to fix the glint (NOTES.md).


# Water normal maps: the mobile exporter replaced the Vita's on every shared track (Shinobi, Panzer Dragoon:
# normal_speckle_and_noise -> normal_speckle_and_noise4; Seaside Hill, OutRun: water_normal_with_noise_in_alpha ->
# water_normal_with_noise_in_alpha2), smoother 512 x 512 maps. The mobile water shader reads the map's x / y as the
# ripple normal; the Vita 128 x 128 maps are grainy there (neighbour difference 11.6 vs 5.4), and every grain became
# a tiny sun glint, repeated over the whole water (owner, 2026-10-22). The converted tracks get the same swap: the
# mobile texture's data under the Vita texture's name and hash (the water nodes find it by name).
# Not used since the owner's test (2026-10-22): the smooth mobile maps removed the glints ("very flat"); the owner wants
# the Vita's glints and waves, at the right density (WATER_GLINT_GAP below). Kept for reference.
MOBILE_WATER_NORMALS = {b'normal_speckle_and_noise.tga': ('panzerdragoon', b'normal_speckle_and_noise4.tga'),
                        b'water_normal_with_noise_in_alpha.tga': ('seasidehill2', b'water_normal_with_noise_in_alpha2.tga')}
WATER_NORMAL_SWAPS = {}
# Glint density: the mobile water shader's sparkle is colour x max(Ry x A - B, 0) (A, B = WaterShader5 +0xc0, +0xc4;
# Ry = the reflection's vertical part off the map normal pushed by +0x12c), saturated wherever Ry > B / A. Simulated
# over Samba Studios' water view with its own map and settings (tmp sim, NOTES.md 2026-10-22): B / A = 0.96 lights
# 3.0% of the water, the console video's open water 0.7-1.1%; 0.986 gives 1.0%. The gap 1 - B / A is scaled by
# WATER_GLINT_GAP on every WaterShader5 node of the converted tracks (only B changes; fewer glints, never brighter).
WATER_GLINT_GAP = 1.0   # 0.35 (B / A 0.986) left no glints on the device (frame 4115 vs 4087 at 0.96): the simulation's
                        # camera over-counted; the Vita's own threshold kept (no change), size fixed via WATER13_UV_SCALE


# Ripple size cap: the owner approved Samba Studios' water (normal-map scale +0xb0 = 20 x 30 / 20 x 3 with
# WATER13_UV_SCALE 1/192). NiGHTS' 60 x 15 drew ripples and glints 3x finer, a dense sparkle (owner + device traces,
# 2026-10-23). A WaterShader5 node whose larger scale exceeds WATER_SCALE_MAX gets both scales multiplied by
# WATER_SCALE_MAX / max(x, y) (aspect kept); scroll velocity (+0xb8, +0xbc) unchanged.
WATER_SCALE_MAX = 30.0


def cap_water_scale(res, report):
    for r in res:
        if r.type == WATER_SHADER5 and len(r.payload) >= 0x130:
            sx, sy = struct.unpack_from('<2f', r.payload, 0xb0)
            m = max(abs(sx), abs(sy))
            if m > WATER_SCALE_MAX:
                p = bytearray(r.payload)
                struct.pack_into('<2f', p, 0xb0, sx * WATER_SCALE_MAX / m, sy * WATER_SCALE_MAX / m)
                r.payload = bytes(p)
                report['water ripple scale capped'] += 1


# Per-track glint gap (Vita track name): NiGHTS' cave water showed dense pixel sparkle against its dark surface at the
# Vita threshold (owner + traces 8655/8692/8725, 2026-10-23): gap halved (0.97 -> 0.985). Also a test: if the dots do
# not thin out, they come from another layer drawn over the water.
WATER_GLINT_GAP_TRACK = {'nights': 0.5}
# The same dense pixel sparkle on Dragon Canyon's dark river (owner, capture 30989, 2026-10-24: "almost all tracks but
# Samba Studios"): NiGHTS' approved fix, the halved gap, on every converted water; Samba Studios (Vita 'samba') keeps
# the Vita threshold the owner approved there.
WATER_GLINT_GAP_TRACK = dict.fromkeys(NEW_TRACKS, 0.5)
WATER_GLINT_GAP_TRACK['samba'] = WATER_GLINT_GAP


# Glint strength (A, +0xc0; the mobile water shader, program "m_hSparkleParam": sparkle colour x max(R x A - B, 0)):
# Samba Studios' main water, the one the owner approved (2026-10-22), has the Vita's A = 1000; every other converted
# water has 10000, so every ripple peak past the threshold saturates to a hard white dot: the dense repeating speckle
# still seen on almost every track (owner, Dragon Canyon, 2026-10-24). A larger A is brought down to Samba's, with B
# scaled by the same factor (each track's own threshold ratio B / A kept; the glint gap below then applies).
WATER_GLINT_A = None  # tried 1000 (Samba Studios' value) on every track: Dragon Canyon's water lost its glints and looked flat (owner, 2026-10-24); off


def retune_water_glints(res, report, track=None):
    gap = WATER_GLINT_GAP_TRACK.get(track, WATER_GLINT_GAP)
    for r in res:
        if r.type == WATER_SHADER5 and len(r.payload) >= 0x130:
            a, b = struct.unpack_from('<2f', r.payload, 0xc0)
            if WATER_GLINT_A and a > WATER_GLINT_A:
                b, a = b * WATER_GLINT_A / a, WATER_GLINT_A
                p = bytearray(r.payload)
                struct.pack_into('<2f', p, 0xc0, a, b)
                r.payload = bytes(p)
                report['water glint strength set to Samba Studios\' (A 1000)'] += 1
            if a > 0 and 0 < b < a:
                p = bytearray(r.payload)
                struct.pack_into('<f', p, 0xc4, a * (1 - gap * (1 - b / a)))
                r.payload = bytes(p)
                report['water glint threshold raised'] += 1
_MOBILE_TEX = {}


TEXREF_TYPE = 0x007b0aae
_MOBILE_SCENE = {}


def mob_scene_resources(level):
    """A mobile track scene's resources (the OBB, cached)."""
    if level not in _MOBILE_SCENE:
        import layout_learn
        z = layout_learn.obb()
        n = [x for x in z.namelist() if re.match(r'data/hd/data/levels/%s/[^/]+\.etc\.cpu\.sao$' % level, x)][0]
        _MOBILE_SCENE[level] = vc.read_scene(z.read(n), z.read(n.replace('.cpu.', '.gpu.')))
    return _MOBILE_SCENE[level]


def mobile_texture(level, name):
    """A mobile track's texture resource whose path ends with `name` (the OBB scene, cached)."""
    key = (level, name)
    if key not in _MOBILE_TEX:
        import layout_learn
        z = layout_learn.obb()
        n = [x for x in z.namelist() if re.match(r'data/hd/data/levels/%s/[^/]+\.etc\.cpu\.sao$' % level, x)][0]
        res = vc.read_scene(z.read(n), z.read(n.replace('.cpu.', '.gpu.')))
        _MOBILE_TEX[key] = next(r for r in res if r.type == vc.TEXTURE_TYPE and re.search(rb'/' + re.escape(name) + rb'\.texture', r.payload))
    return _MOBILE_TEX[key]


def swap_water_normals(res, report):
    for k, r in enumerate(res):
        if r.type != vc.TEXTURE_TYPE:
            continue
        for vita_name, (level, mob_name) in WATER_NORMAL_SWAPS.items():
            if re.search(rb'/' + re.escape(vita_name) + rb'\.texture', r.payload):
                m = mobile_texture(level, mob_name)
                tail = r.payload[0x40:]   # our name string (the hash and name stay the Vita texture's)
                head = bytearray(m.payload[:0x40])
                struct.pack_into('<I', head, 0, struct.unpack_from('<I', r.payload, 0)[0])
                res[k] = vc.Resource(r.type, r.version, r.header, bytes(head) + tail, r.fixups, m.gpu)
                report['water normal maps swapped for the mobile ones'] += 1


# Material texture choices the mobile build made on shared track furniture, applied to the converted copies:
# {material name suffix: {Vita texture hash: mobile texture hash}}. The air boost ring's dark_purple_arrow_mat samples
# gatearrowsgrey_a_diff on the Vita: drawn through mobile's shader it showed a red arrow inside every Skies of Arcadia
# ring (owner, trace 49452, 2026-10-23); every mobile track's copy (Sky Sanctuary, Afterburner, ...) uses
# cmn_metal_ms_ring_spec instead (the same colour constants 2, 0, 1, 0.66).
MOBILE_MATERIAL_TEXTURES = {b'boostpadair_entity.mb:dark_purple_arrow_mat.material': {0x00d9ea27: 0x7f3fb7c8}}


def mobile_material_textures(res, report):
    for r in res:
        if r.type != vc.MATERIAL_TYPE:
            continue
        for suffix, swaps in MOBILE_MATERIAL_TEXTURES.items():
            if suffix not in r.payload:
                continue
            p = bytearray(r.payload)
            for o, i in r.fixups:
                if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE:
                    h = struct.unpack_from('<I', p, o)[0]
                    if h in swaps:
                        struct.pack_into('<I', p, o, swaps[h])
                        report['material textures set to the mobile choice'] += 1
            r.payload = bytes(p)


# Vita tracks whose lightmaps get the lights the Vita adds at run time baked in (tools/lightbake.py): point and spot
# lights whose footprint does not show up in the lightmap (Samba Studios: 64 of 251, mostly blue fills and white
# stage lights), scaled with the unit measured on the baked ones. Owner's choice (2026-10-22): bake all of them.
LIGHT_BAKE_TRACKS = {'samba', 'monkeyball', 'billyhatcher', 'burningrangers', 'classic_b', 'houseofthedead', 'nights',
                     'classic_d'}  # all converted tracks with run-time lights (Skies of Arcadia has none), 2026-10-23
LIGHT_BAKE_TRACKS |= set(VITA_REPLACED_TRACKS)  # replaced mobile tracks too (2026-10-24); none-lit ones bake nothing
# (Samba Studios out, 2026-11-24: its lightmap is the sky light's openness map now - AMBIENT_OPENNESS; the PC lamps are run-time)
LIGHT_BAKE_TRACKS.discard('samba')
# ... but not Afterburner: its 20 run-time lights baked with the pooled unit (k 150, too few own baked lights to
# measure) left patches of the roads far too bright (owner, 2026-10-25)
LIGHT_BAKE_TRACKS -= {'afterburner'}
# ... nor Shibuya Downtown (classic_b): 7 lights at the pooled unit k 150, a road lane washed out white (owner
# captures 13208 / 13461, 2026-10-25)
LIGHT_BAKE_TRACKS -= {'classic_b'}


# Lights inside folders a trigger switches (Samba Studios' Lap_1-3) are not in the bake: not added, and the Vita's baked
# share taken out (lightbake.runtime_light unbake) - the PC lamps light them at run time, following the switch (owner,
# 2026-11-12: "PC style" lap lighting, hangars as dark as PC)
UNBAKE_TRACKS = {'samba'}


def register_light_bake(track):
    """Set vita_convert.LIGHTMAP_PATCHES for the track's lightmap pages (patched levels cached in out/cache)."""
    import hashlib
    import pickle
    import lightbake
    res = lightbake.scene(track)
    for r in res:
        m = re.search(rb'(\w+_LightMap_(\d+))', r.payload[:0x100]) if r.type == vc.TEXTURE_TYPE else None
        if not m:
            continue
        name, page = m.group(1), int(m.group(2))
        unbake = track in UNBAKE_TRACKS
        key = hashlib.sha1(r.gpu + open(lightbake.__file__, 'rb').read() + (b'unbake' if unbake else b'')).hexdigest()[:16]
        cache = os.path.join(ROOT, 'out', 'cache', 'lightbake_%s_%s.pkl' % (track, key))
        if os.path.exists(cache):
            patched = pickle.load(open(cache, 'rb'))
        else:
            w = struct.unpack_from('<17I', r.payload, 0)
            W = w[3]
            lvl = vc.unswizzle_level(r.gpu[:vc.level_size(W, W, 16, True)], W, W, 16, True)
            add, k, run = lightbake.runtime_light(res, page, unbake=unbake)
            patched = lightbake.patch_level(lvl, W, add, 2048)
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            pickle.dump(patched, open(cache, 'wb'))
            print('%s: %d run-time lights baked into %s (k %.0f)' % (track, len(run), name.decode(), k))
        vc.LIGHTMAP_PATCHES[name] = lambda lvl, w, patched=patched: patched


# Converted tracks are cached (owner, 2026-10-23: every build re-converted all eight, ~minutes): out/cache/tracks/.
# Key: the track, the source of track_files and of every function / constant of this module it reaches (names
# followed through code objects), the whole source of the converter modules, and the size + mtime of the OBB and the
# Vita packs. A miss converts as before; the conversion report and shader fallbacks are stored with the files.
TRACK_CACHE = os.path.join(ROOT, 'out', 'cache', 'tracks')
# (+ pc_model, 2026-12-05: missing - its changes reached a track only when something else rebuilt it; the same-name PC model
# pairing for Afterburner's capsule glass came from the cache)
TRACK_CACHE_MODULES = ['vita_convert', 'lightbake', 'sh_grid', 'shader_map', 'layout_learn', 'vita_pack', 'ssrt',
                       'sumo_hash', 'res_graph', 'ui_tiles', 'etc1', 'sky_sphere', 'pc_model',
                       'pc_anim', 'anim_emu', 'native']  # (pc_anim: the PC animations under pc_rig_swap - left out until 2026-12-17, a converter fix came from the cache)


def _stable_repr(v):
    """repr with sets and dicts in sorted order (their own order changes from run to run with hash randomization)."""
    if isinstance(v, (set, frozenset)):
        return '{' + ', '.join(sorted(_stable_repr(x) for x in v)) + '}'
    if isinstance(v, dict):
        return '{' + ', '.join(sorted('%s: %s' % (_stable_repr(k), _stable_repr(x)) for k, x in v.items())) + '}'
    if isinstance(v, (list, tuple)):
        return '[' + ', '.join(_stable_repr(x) for x in v) + ']'
    return repr(v)


_TRACK_KEY = None


def _track_code_key():
    """Computed once per build, before any conversion: conversion fills module-level caches (dicts), which must not
    change the key (it did, so only the first track ever came from the cache)."""
    global _TRACK_KEY
    if _TRACK_KEY is None:
        _TRACK_KEY = _compute_track_code_key()
    return _TRACK_KEY


def _compute_track_code_key(roots=('track_files',)):
    import hashlib
    import inspect
    import types
    g = globals()
    seen, parts, todo = set(), [], list(roots)
    while todo:
        name = todo.pop()
        if name in seen or name not in g:
            continue
        seen.add(name)
        v = g[name]
        if isinstance(v, types.FunctionType) and v.__module__ == __name__:
            parts.append(inspect.getsource(v))
            codes = [v.__code__]
            while codes:
                c = codes.pop()
                todo.extend(c.co_names)
                codes.extend(x for x in c.co_consts if isinstance(x, types.CodeType))
        elif name.isupper() and isinstance(v, (int, float, str, bytes, tuple, list, dict, set, frozenset, bool, type(None))):
            parts.append('%s=%s' % (name, _stable_repr(v)))  # constants only (ALL_CAPS), never caches
    h = hashlib.sha1('\n'.join(sorted(parts)).encode())
    for m in TRACK_CACHE_MODULES:
        f = os.path.join(ROOT, 'tools', m + '.py')
        if os.path.exists(f):
            h.update(open(f, 'rb').read())
    import layout_learn
    for f in [layout_learn.obb().filename] + sorted(
            os.path.join(VITA, x) for x in os.listdir(VITA) if x.endswith(('.toc', '.M00'))):
        if f and os.path.exists(f):
            st = os.stat(f)
            h.update(('%s %d %d' % (os.path.basename(f), st.st_size, int(st.st_mtime))).encode())
    return h.hexdigest()[:20]


# Test-track build (owner, 2026-12-21: "builds are getting long" - "do 1"): --only=<track> converts that track alone; every other track is
# taken from its newest cache entry whatever its code key (a shared code change reaches them at the next full build - run one before a
# commit). The add-on is complete either way. ONLY_TRACK is the converted folder (Vita name), e.g. skiesofarcadia.
ONLY_TRACK = None


def track_cache_path(track):
    path = os.path.join(TRACK_CACHE, '%s_%s.pkl' % (track, _track_code_key()))
    if ONLY_TRACK and track != ONLY_TRACK and not os.path.exists(path) and os.path.isdir(TRACK_CACHE):
        olds = [os.path.join(TRACK_CACHE, f) for f in os.listdir(TRACK_CACHE) if f.endswith('.pkl') and f.rsplit('_', 1)[0] == track]
        if olds:
            return max(olds, key=os.path.getmtime)
    return path


# Parallel track conversion (owner, 2026-10-24: build times). One track takes ~30-60 s on one core; this Mac has 10
# cores and 16 GB. The tracks missing from TRACK_CACHE are converted by forked workers (they inherit the main process's
# SceneConverter: building one takes ~44 s and ~1 GB), each writing its cache entry; the main loop then reads every
# track from the cache as before, so the add-on's content and order do not change. --jobs=N (default TRACK_JOBS);
# 1 = the old sequential conversion. Each worker peaks at ~1-2 GB: 4 keeps well inside 16 GB.
TRACK_JOBS = 4
_WORKER_CONV = None


_WORKER_PID = None


def _track_worker(track):
    import time
    global _WORKER_PID
    if _WORKER_PID != os.getpid():  # the OBB handle inherited through fork shares its file position: own one
        import layout_learn
        _WORKER_PID = os.getpid()
        if getattr(_WORKER_CONV.ctx, 'z', None) is not None:
            _WORKER_CONV.ctx.z = layout_learn.obb()
    t0 = time.time()
    del vc.MATERIAL_ISSUES[:]
    files, cached = cached_track_files(_WORKER_CONV, track)
    if not cached:  # the substitute materials of this track (write_material_fallbacks)
        with open(os.path.join(TRACK_CACHE, 'material_issues_%s.tsv' % track), 'w') as f:
            f.writelines('\t'.join((track,) + r) + '\n' for r in sorted(set(vc.MATERIAL_ISSUES)))
    return track, cached, time.time() - t0


def prepare_tracks(conv, tracks, jobs):
    """Convert the tracks not yet in TRACK_CACHE with `jobs` forked workers (each writes its cache entry)."""
    global _WORKER_CONV
    _track_code_key()  # computed once, before forking (the workers inherit it)
    missing = [t for t in tracks if not os.path.exists(track_cache_path(t))]
    if jobs < 2 or len(missing) < 2:
        return
    import multiprocessing
    import time
    _WORKER_CONV = conv
    t0 = time.time()
    print('converting %d tracks with %d workers: %s' % (len(missing), min(jobs, len(missing)), missing), flush=True)
    # slowest first by the last measured time, so a long one does not end up last on a single worker (2026-12-21: classic_a, 238 s, started
    # a quarter of the way in by file size); a track never timed counts as slow
    import json
    times_path = os.path.join(TRACK_CACHE, 'times.json')
    try:
        times = json.load(open(times_path))
    except (OSError, ValueError):
        times = {}
    missing.sort(key=lambda t: -times.get(t, 1e9))
    with multiprocessing.get_context('fork').Pool(min(jobs, len(missing)), maxtasksperchild=4) as pool:
        for track, cached, dt in pool.imap_unordered(_track_worker, missing):
            print('  %s converted in %.0f s (worker)' % (track, dt), flush=True)
            times[track] = round(dt, 1)
    with open(times_path, 'w') as f:
        json.dump(times, f, indent=1, sort_keys=True)
    _WORKER_CONV = None
    print('parallel track conversion: %.0f s' % (time.time() - t0), flush=True)


def cached_track_files(conv, track):
    """(track_files(conv, track), from cache?) through TRACK_CACHE."""
    import pickle
    path = track_cache_path(track)
    if os.path.exists(path):
        files, report, fallbacks = pickle.load(open(path, 'rb'))
        conv.report.update(report)
        conv.ctx.fallbacks.update(fallbacks)
        return files, True
    before = dict(conv.report)
    files = track_files(conv, track)
    conv.ctx.hide_materials = set()  # (track_files' PC_HIDDEN_MATERIALS: that track only)
    report = {k: v - before.get(k, 0) for k, v in conv.report.items() if v != before.get(k, 0)}
    os.makedirs(TRACK_CACHE, exist_ok=True)
    tmp = path + '.tmp'
    pickle.dump((files, report, dict(conv.ctx.fallbacks)), open(tmp, 'wb'))
    os.replace(tmp, path)
    # older entries of this track (other code keys) are never read again: removed (334 stale entries had grown the
    # cache to 21 GB, owner's disk full, 2026-10-25)
    keep = os.path.basename(path)
    for f in os.listdir(TRACK_CACHE):
        if f.endswith('.pkl') and f.rsplit('_', 1)[0] == track and f != keep:
            os.remove(os.path.join(TRACK_CACHE, f))
    return files, False


# Racer scenes are cached like tracks (owner, 2026-10-25: build times; 23 racer scenes were converted on every build):
# out/cache/racers/<racer>_<kind>_<key>.pkl, key = the source of scene_files and everything of this module it reaches,
# the converter modules and the OBB / Vita pack stamps (the track key's recipe). Older entries are removed.
RACER_CACHE = os.path.join(ROOT, 'out', 'cache', 'racers')
_RACER_KEY = None


def _racer_code_key():
    global _RACER_KEY
    if _RACER_KEY is None:
        import hashlib  # tools/pc_model.py and vita_convert.py are outside this module's reach: their changes must rebuild the racers too
        src = b''.join(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), f), 'rb').read() for f in ('pc_model.py', 'vita_convert.py'))
        _RACER_KEY = hashlib.sha1(_compute_track_code_key(('scene_files',)).encode() + src).hexdigest()[:20]
    return _RACER_KEY


def cached_scene_files(conv, vpath, racer, kind):
    """scene_files(conv, vpath, racer, kind) through RACER_CACHE: (cpu, gpu, from cache?)."""
    import hashlib
    import pickle
    stem = '%s_%s_%s' % (racer, kind, hashlib.sha1(vpath.encode()).hexdigest()[:6])
    path = os.path.join(RACER_CACHE, '%s_%s.pkl' % (stem, _racer_code_key()))
    if ONLY_TRACK and not os.path.exists(path) and os.path.isdir(RACER_CACHE):  # (a one-track build: as the other tracks, track_cache_path)
        olds = [os.path.join(RACER_CACHE, f) for f in os.listdir(RACER_CACHE) if f.endswith('.pkl') and f.rsplit('_', 1)[0] == stem]
        path = max(olds, key=os.path.getmtime) if olds else path
    if os.path.exists(path):
        cpu, gpu, report = pickle.load(open(path, 'rb'))
        conv.report.update(report)
        return cpu, gpu, True
    before = dict(conv.report)
    cpu, gpu = scene_files(conv, vpath, racer, kind)
    report = {k: v - before.get(k, 0) for k, v in conv.report.items() if v != before.get(k, 0)}
    os.makedirs(RACER_CACHE, exist_ok=True)
    tmp = path + '.tmp'
    pickle.dump((cpu, gpu, report), open(tmp, 'wb'))
    os.replace(tmp, path)
    for f in os.listdir(RACER_CACHE):
        if f.endswith('.pkl') and f.rsplit('_', 1)[0] == stem and f != os.path.basename(path):
            os.remove(os.path.join(RACER_CACHE, f))
    return cpu, gpu, False


# Run-time lights (owner, 2026-10-25: Starlight Carnival's disco hall had none of its interior lighting). The Vita
# applies its point / spot lights at run time; the mobile shaders use one light. Lights whose footprint reaches no
# lightmapped surface (lightbake.classify: no footprint; 105 of Starlight's 130, the hall's 15 cyan lights, plasma
# beams, red points) are exported per track as data/hd/saartplus/lights/<level folder>.bin and lit by the runtime's
# light pass (runtime/gl_ssao.cpp) on pixels without a lightmap. Lights with a lightmap footprint stay out (baked by the
# Vita, or by tools/lightbake.py). Format: 'LGT1', count, then per light 16 floats: position, range, colour x
# intensity, falloff, spot axis, cos inner, cos outer, kind (2 point, 3 spot), 0, 0. Cached in out/cache/lights.
LIGHTS_DIR = 'data/hd/saartplus/lights/'
RUNTIME_LIGHT_TRACKS = None  # every track (owner, 2026-10-26: after Starlight and Dragon Canyon - the kart 'feels more grounded')


# Tracks whose run-time lights that a PC lamp doubles leave the run-time pass (marked objects-only, which the pass skips):
# their track and object shaders light from the PC lamps (full sun mode, per-object lamp choice).
# Every track on the full sun with PC lamps (owner, 2026-11-14: "use what you learned lighting wise from Samba Studios":
# the built files had run-time lights at the same spot as a PC lamp still lighting surfaces - Sunshine Tour 71, Panzer
# Dragoon 102, NiGHTS 58, Shinobi 37, Classic B 34, Monkey Ball 33, Sky Sanctuary 19, Afterburner 16, Ocean View 1 - each
# surface lit twice, as Samba Studios' Wild West pools before. Vita names: 'samba' is Samba Studios (folder classic_d),
# 'classic_d' Sunshine Tour (folder samba). tuning_files raises if one of these has no PC lamps (its run-time lights
# would then light nothing).
RUNTIME_LIGHT_DEDUPE = set()  # (was {'samba'} - Samba Studios' bake is no longer shown, 2026-11-24: every PC lamp at run time)
# (2026-11-14: widened to every full-sun track, then narrowed back the same day - owner: Dragon Canyon's cave lamps made
# no pools any more, Starlight Carnival's disco room dark again. The run-time copies were what drew those pools: in our
# track shader the PC lamps are scaled to each track's sun and come out faint, as the Wild West showed. Only Samba
# Studios, checked by the owner, keeps the dedupe.)
# ... except inside these boxes, where the run-time copies stay at this strength (owner, 2026-11-13: the Wild West's spot
# pools 'completely gone instead of reduced' without them - the PC lamps alone barely show; x the zone's 0.5 at run time)
# Run-time lights kept off the surfaces by colour (objects only: karts and racers still take their light) - Afterburner's 16
# magenta boost-pad lamps (owner, 2026-12-05: "the megenta circles baked in the texture gone. if the pads give a true glow on the
# asphalt that can stay"): the Vita's copies, colour 1.0 0.3 0.8 x intensity, drew hard pools on the deck; the PC's own, ~0.22
# 0.08 0.17 in the track shader, keep the glow on the asphalt
RUNTIME_LIGHT_OBJECTS_ONLY = {'afterburner': 'magenta'}
# Tracks whose world has no lightmap any more (the PC environment's bakes): the Vita lightmap's footprints say nothing, so no lamp is
# objects-only by them (owner, 2026-12-18, Samba Studios: "the lamps are still missing" once the GI was loaded - 164 of its 248 lamps were
# objects-only (a footprint on the Vita's samba_LightMap pages, which no longer draw): they lit karts / racers, never the PC world's
# surfaces. Dragon Canyon does the same at run time (gl_ssao objects_only))
NO_LIGHTMAP_LAMP_TRACKS = {'samba'}
PCWATER_BOX_UNSHADOWED = {'monkeyball'}  # (back 2026-12-19 with the surface's sun shadowed in the box - gl_pcwater 'split'; was out again - owner: the whirlpool water "still the ugly brightened color, change it back"; was {'monkeyball'})  # (the water inside a shade box keeps its light unshadowed - Temple Trouble's whirlpool, 2026-12-19)  # (Temple Trouble tried 2026-12-19, out the same day: every lamp at run time blew out its sunlit floors)
RUNTIME_LIGHT_KEEP = {}  # (was Samba Studios' Wild West box - with RUNTIME_LIGHT_DEDUPE, 2026-11-24)  # (0.4 until 2026-11-16: the run-time pass now rolls off)


def pc_lamp_positions(track):
    if not os.path.isdir(PC):
        return []
    res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    out = []
    for r in res:
        if r.type == vc.LIGHT_TYPE and len(r.payload) >= 400:
            w = struct.unpack_from('<100I', r.payload)
            f = struct.unpack_from('<100f', r.payload)
            if w[88] & 3 in (2, 3) and f[91] > 0:
                out.append((f[76], f[77], f[78]))
    return out


def track_light_file(track):
    import hashlib
    import lightbake
    import inspect
    # (the key also covers this track's settings here: the dedupe, the keep boxes and the lamp tweaks with their colour
    # tests - owner, 2026-11-14: widening RUNTIME_LIGHT_DEDUPE changed nothing, the cache keyed on lightbake.py alone)
    tweaks = [(t[0], t[1], t[3], t[4], inspect.getsource(t[2]).strip()) for t in LAMP_TWEAKS.get(track, ())]
    boost = [(b, inspect.getsource(t).strip()) for b, t in BOOST_ONLY_LAMPS.get(track, ())]  # (2026-11-19: missed at first)
    settings = repr(('pcfall1', track in NO_LIGHTMAP_LAMP_TRACKS, track in RUNTIME_LIGHT_DEDUPE, RUNTIME_LIGHT_KEEP.get(track), tweaks, LAMP_DESAT.get(track), boost,
                     RUNTIME_LIGHT_OBJECTS_ONLY.get(track)) + ((PC_LAMP_FOLDERS_DROPPED[track],) if track in PC_LAMP_FOLDERS_DROPPED else ())).encode()
    key = hashlib.sha1(open(lightbake.__file__, 'rb').read() + track.encode() + b'v7' + settings).hexdigest()[:16]
    cache = os.path.join(ROOT, 'out', 'cache', 'lights', '%s_%s.bin' % (track, key))
    if os.path.exists(cache):
        return open(cache, 'rb').read()
    res = lightbake.scene(track)
    L = lightbake.lights(res)
    tags, _ = lightbake.switch_groups(res)  # word 15: the switched folder holding the light (track_switch_table index + 1)
    pc_lamps = pc_lamp_positions(track) if track in RUNTIME_LIGHT_DEDUPE else []
    table = [h for h, _ in track_switch_table(track)]
    out = []
    pages = sorted({int(m.group(1)) for r in res if r.type == vc.TEXTURE_TYPE
                    for m in [re.search(rb'_LightMap_(\d+)', r.payload[:0x100])] if m})
    no_fp = {id(l) for l in L}
    for page in pages:  # a light with a footprint on any page is lightmap territory
        tm = lightbake.texel_map(res, page, 2048)
        lm = lightbake.lightmap_rgb(res, page, 2048)
        for l, fp, corr, slope in lightbake.classify(L, lightbake.TexelGrid(tm), lm):
            if corr is not None:
                no_fp.discard(id(l))
    # (the copied lighting folder is on the Vita too, under the same id: off the karts and racers as off the road)
    dropped = pc_folder_lamps(res, PC_LAMP_FOLDERS_DROPPED[track]) if track in PC_LAMP_FOLDERS_DROPPED else set()
    for l in L:
        if l['kind'] not in (2, 3) or l['range'] <= 0 or l['intensity'] <= 0 or id(l['res']) in dropped:
            continue
        # lights the lightmap already holds: objects only (word 14 = 1; runtime/gl_ssao.cpp kFsLights) - karts and racers
        # take the light of the pools they drive through (owner, 2026-11-12: Samba Studios' first hangar, the kart the
        # same shade in and out of the spotlights)
        objects_only = 0.0 if id(l) in no_fp or track in NO_LIGHTMAP_LAMP_TRACKS else 1.0
        # ... and none where a PC lamp stands at the same spot on a track whose shaders light from the PC lamps (owner,
        # 2026-11-13: Samba Studios' Wild West spot pools over-exposed; LIGHT DEBUG 'NO RUN-TIME' cleared them - 241 of its
        # 248 run-time lights double the PC lamps, 81 of them lit surfaces twice)
        keep = next((k for box, k in RUNTIME_LIGHT_KEEP.get(track, ())
                     if all(box[a] <= l['pos'][a] <= box[a + 3] for a in range(3))), None)
        if keep is None and track in RUNTIME_LIGHT_DEDUPE and any(math.dist(l['pos'][:3], q) < 0.5 for q in pc_lamps):
            objects_only = 1.0
        c0 = l['colour']
        if RUNTIME_LIGHT_OBJECTS_ONLY.get(track) == 'magenta' and c0[0] > 1.5 * c0[1] and c0[2] > 1.5 * c0[1]:
            objects_only = 1.0
        ax = lightbake.spot_axis(l) if l['kind'] == 3 else [0.0, 1.0, 0.0]
        ci = math.cos(math.radians(l['cone'][0] / 2)) if l['kind'] == 3 else -1.0
        co = math.cos(math.radians(l['cone'][1] / 2)) if l['kind'] == 3 else -2.0
        # the falloff (word 7): on the PC-environment tracks the PC's own - full strength out to the falloff start (payload f[90], which
        # lightbake reads as 'falloff') then pow(1 - (d - start) / (range - start), exponent) with the exponent f[99], as the SUN3 lamps
        # (the PC's light pass, out/pc_shaders/exe/00700720_ps.asm); packed as exponent + 16 x round(255 x start / range) - gl_ssao
        # kFsLights decodes it (owner, 2026-12-18, Samba Studios' moon set: "lamps still missing" - the two orange spots under the sauce,
        # start 2 / exponent 1, were drawn with exponent 2: 1 % instead of 11 % at the river). Other tracks as before (start as the exponent)
        fall = max(l['falloff'], 0.01)
        if track in NO_LIGHTMAP_LAMP_TRACKS:
            pe = struct.unpack_from('<f', bytes(l['res'].payload), 99 * 4)[0]
            pe = min(max(pe if pe > 0 else 1.0, 0.01), 15.9)
            fall = pe + 16.0 * round(255.0 * min(max(l['falloff'], 0.0) / max(l['range'], 1e-3), 1.0))
        out.append(list(l['pos'][:3]) + [l['range']] + [c * (keep if keep is not None else 1.0) for c in lamp_tweak(track, l['pos'], l['range'], [c * l['intensity'] for c in l['colour']])] +
                   [fall] + list(ax) + [ci, co, float(l['kind']), objects_only,
                                                           float(lamp_group(track, l['pos'], l['colour'], table.index(tags[id(l['res'])]) + 1
                                                                            if tags.get(id(l['res'])) in table else 0))])
    data = b'LGT1' + struct.pack('<I', len(out)) + b''.join(struct.pack('<16f', *v) for v in out)
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    open(cache, 'wb').write(data)
    return data


# Vita tone mapping (owner, 2026-10-26: Dragon Canyon too saturated, Seaside Hill without its bright-sun haze, against
# Vita shots). The Vita's scenes have a ToneMapper node (0x0b834868, dropped as MOBILE_ABSENT_TYPES) with the filmic
# curve constants (Hable / Uncharted 2: +0xb0 A .. +0xc8 W = 0.22 0.3 0.1 0.2 0.01 0.3 11.2), +0xec 2.2 (gamma), +0x84
# Bloom_Scale (1.0 / 1.2 on Starlight; read as a saturation at first) and a 16x16 colour-grading table (not used yet); the post shaders live in the
# Vita executable, so the rest of the node is not decoded. Exported per track as data/hd/saartplus/tonemap/<folder>.bin:
# 'TMP2' + 16 floats (A B C D E F W gamma Bloom_Scale, exposure min max key adapt, Bloom_Offset Bloom_Threshold
# ExposureMul); runtime/gles_host.cpp applies the
# curve in the game's final pass instead of its Reinhard curve.
TONEMAP_DIR = 'data/hd/saartplus/tonemap/'
TONEMAP_TRACKS = None  # every converted track with a ToneMapper node (owner, 2026-10-26; prototyped on panzerdragoon, seasidehill2)
TONEMAPPER_TYPE = 0x0b834868
# The PC's auto-exposure key where it differs (owner, 2026-12-09, Burning Rangers: the PC clip's darks deeper and highlights brighter,
# ours flat - the curves identical, the PC's key 0.35 to the Vita's 0.2, its fill far lower)
TONEMAP_PC_KEY = {'burningrangers', 'panzerdragoon', 'classic_b'}
TONEMAP_PC_CURVE = set()  # (tracks with the PC's own filmic curve too: Adder's Lair)
TONEMAP_PC_BRIGHT = {'classic_b'}
# Auto exposure per track (owner, 2026-12-18, Samba Studios: "a track we may need to use auto exposure on to achieve the proper brightnesses
# in the different areas. Auto Exposure will be implemented per track with no settings toggle"): a 17th float 1.0 in the track's tonemap
# file; the runtime adapts with the file's key / range / speed (the PC's, TONEMAP_PC_KEY). Dragon Canyon keeps its own switch (gl_ssao).
AUTO_EXPOSURE_TRACKS = {'samba'}
# (the PC's bloom offset and threshold - owner, 2026-12-20, Casino Highway: "there are tons of lights on this track and almost zero bloom.
# Can we add some? It would have to be subtle": its PC ToneMapper 60 / 0.2 against the Vita's 90 / 0.3 - more of the lights over the bloom's
# threshold, the PC's own amount)
TONEMAP_PC_BLOOM = {'classic_a'}
# (tracks whose Vita scene has no ToneMapper at all: the PC's whole. OutRun Bay, the only one - race or1, 2026-12-24: the game's own tone map, no
# shoulder: the beach sand at 1.19 of white)
TONEMAP_PC_ONLY = set()
TONEMAP_OFFSETS = (0xb0, 0xb4, 0xb8, 0xbc, 0xc0, 0xc4, 0xc8, 0xec, 0x84, 0xd0, 0xd4, 0xe4, 0xa4, 0x88, 0x8c, 0xcc)
TONEMAP_PC_ALL = set()  # (Shibuya 2026-12-17 A/B - owner: the kart trim grey since; back to the Vita curve + the PC key / range, as DC)  # (the PC's whole ToneMapper - the PC environment from Shibuya on; the approved tracks keep key / range only)  # (Ocean View out 2026-12-16: back to its 2026-12-09 approved state)
#  # (+ Dragon Canyon, PC environment 2026-12-12)
#  # (+ the exposure range: Ocean View's PC 0.4 - 2.0 to the Vita's 0.3 - 4.0, key 0.27 / 0.2)


def track_tonemap_file(track):
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    for r in vc.read_scene(s[0], b''):
        if r.type == TONEMAPPER_TYPE:
            f = lambda o: struct.unpack_from('<f', r.payload, o)[0]
            # A..F, W, gamma (0xec), Bloom_Scale (0x84), Minimum / Maximum_Exposure (0xd0 / 0xd4), ExposureKeyValue
            # (0xe4), AdaptSpeed (0xa4), Bloom_Offset (0x88), Bloom_Threshold (0x8c), ExposureMul (0xcc)
            vals = [f(o) for o in (0xb0, 0xb4, 0xb8, 0xbc, 0xc0, 0xc4, 0xc8, 0xec, 0x84, 0xd0, 0xd4, 0xe4, 0xa4,
                                   0x88, 0x8c, 0xcc)]
            if track in TONEMAP_PC_ALL:  # the PC build's whole curve (Shibuya - owner, 2026-12-16: sky and ground overexposed; the Vita's +0x84 1.3, the PC's 1.0)
                pc = next((x for x in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
                           if x.type == TONEMAPPER_TYPE), None)
                if pc is not None:
                    vals = [struct.unpack_from('<f', pc.payload, o)[0] for o in (0xb0, 0xb4, 0xb8, 0xbc, 0xc0, 0xc4, 0xc8, 0xec, 0x84, 0xd0, 0xd4,
                                                                                  0xe4, 0xa4, 0x88, 0x8c, 0xcc)]
                    return b'TMP2' + struct.pack('<16f', *vals)
            if track in TONEMAP_PC_KEY:  # the PC build's own key (its ToneMapper +0xe4)
                pc = next((x for x in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
                           if x.type == TONEMAPPER_TYPE), None)
                if pc is not None:
                    if track in TONEMAP_PC_CURVE:  # (+ the PC's filmic curve A - F, +0xb0)
                        vals[:6] = struct.unpack_from('<6f', pc.payload, 0xb0)
                    vals[11] = struct.unpack_from('<f', pc.payload, 0xe4)[0]
                    vals[9], vals[10] = struct.unpack_from('<2f', pc.payload, 0xd0)  # the exposure range (BR's: the same on both)
                    if track in TONEMAP_PC_BRIGHT:  # (+ the PC's brightness, +0x84: Shibuya's Vita 1.3 overexposed it)
                        vals[8] = struct.unpack_from('<f', pc.payload, 0x84)[0]
                    if track in TONEMAP_PC_BLOOM:  # (+ the PC's bloom offset / threshold, +0x88 / +0x8c - Casino Highway, 2026-12-20)
                        vals[13], vals[14] = struct.unpack_from('<2f', pc.payload, 0x88)
            return b'TMP2' + struct.pack('<16f', *vals) + (struct.pack('<f', 1.0) if track in AUTO_EXPOSURE_TRACKS else b'')
    if track in TONEMAP_PC_ONLY:
        for r in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b''):
            if r.type == TONEMAPPER_TYPE:
                return b'TMP2' + struct.pack('<16f', *[struct.unpack_from('<f', r.payload, o)[0] for o in TONEMAP_OFFSETS]) + (
                    struct.pack('<f', 1.0) if track in AUTO_EXPOSURE_TRACKS else b'')
    return None


# Colour grading (owner, 2026-10-31): the PC build's tracks carry a 16x16x16 grading table (levels/colourgrading/*.dds,
# BGRA volume texture) and their ToneMapper node's ColourGrading (+0x11c) is 1; the Vita has one 16x16 slice and 0
# there (the Vita does not grade). The console's final pass (analysis/pc_postprocess.md) looks the gamma colour up
# in the table and blends by that amount. Exported per track as data/hd/saartplus/grading/<folder>.bin: 'GRD1',
# float amount, 256 x 16 RGB (the 16 blue slices side by side: x = 16 b + r, y = g); runtime/gles_host.cpp applies
# it after the tone curve (Diagnostics 'Colour grading (PC)').
PC = os.path.join(ROOT, 'pc_data')
GRADING_DIR = 'data/hd/saartplus/grading/'


def track_grading_file(track):
    """'GRD1' + amount + the strip, from the PC build's own track (same folder name as the Vita's), or None."""
    if not os.path.isdir(PC):
        return None
    try:
        cpu = vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track))
        gpu = vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track))
    except FileNotFoundError:
        return None
    res = vc.read_scene(cpu, gpu)
    amount = next((struct.unpack_from('<f', r.payload, 0x11c)[0] for r in res if r.type == TONEMAPPER_TYPE), 0.0)
    lut = None
    for r in res:
        if r.type != vc.TEXTURE_TYPE:
            continue
        p = r.payload
        w32 = struct.unpack_from('<17I', p, 0)
        name = p[w32[1]:p.index(b'\0', w32[1])]
        if b'/colourgrading/' in name and (w32[3], w32[4], w32[5]) == (16, 16, 16) and len(r.gpu) >= 16384:
            g = r.gpu[128:] if r.gpu[:4] == b'DDS ' else r.gpu  # the PC's texture data is a whole .dds (128-byte header)
            lut = g[:16384] if len(g) >= 16384 else None
            break
    if lut is None or not amount > 0:
        return None
    strip = bytearray(256 * 16 * 3)
    for z in range(16):
        for y in range(16):
            for x in range(16):
                b, g, rr = lut[((z * 16 + y) * 16 + x) * 4:((z * 16 + y) * 16 + x) * 4 + 3]
                o = (y * 256 + z * 16 + x) * 3
                strip[o:o + 3] = bytes((rr, g, b))
    return b'GRD1' + struct.pack('<f', min(amount, 1.0)) + bytes(strip)


# Run-time sun lighting (owner, 2026-10-31; experiment on Seaside Hill): the PC build lights its tracks with no
# lightmaps (sun x N.L x real-time shadow + ambient), so its shadows take away the sun only. On the tracks listed the
# lightmapped shaders compute that instead of reading the lightmap (runtime/gles_host.cpp patch_sunlit_*), with an
# ambient and a sun measured from the track's own (converted) lightmap, so that open ground keeps today's brightness:
#   ambient = mean colour of the used texels between the 40th and 60th percentile of brightness (sky-lit shade:
#             Seaside Hill (42, 84, 147), as blue as the PC's AmbientLight 0.12 0.13 0.56)
#   sun     = mean of the 80th-95th percentile (sunlit ground: (213, 206, 166), warm like the PC's sun
#             0.98 0.88 0.59) minus the ambient: the sun on flat ground (the run time divides by the sun's height).
# Unused atlas texels (flat grey 24, black after the lift) are left out. data/hd/saartplus/sunlit/<folder>.bin:
# 'SUN1' + ambient RGB + flat-ground sun RGB (6 floats, lightmap units: the shaders draw albedo x 2 x value).
DROP_SPEED_LINES = False
SUNLIT_DIR = 'data/hd/saartplus/sunlit/'
SUNLIT_TRACKS = None  # every track (owner, 2026-10-31, after the Seaside Hill test); or a set of Vita track names


def pc_lights_summary(track):
    """(sun intensity, sun colour, median point/spot light intensity x luminance) of the PC scene, or None."""
    if not os.path.isdir(PC):
        return None
    try:
        res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    except (OSError, KeyError, ValueError):
        return None
    lum = lambda c: 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    sun, pts = None, []
    for r in res:
        if r.type != vc.LIGHT_TYPE or len(r.payload) < 400:
            continue
        w = struct.unpack_from('<100I', r.payload)
        f = struct.unpack_from('<100f', r.payload)
        if w[88] & 3 == 1 and w[88] & 0x80 and sun is None:
            sun = (f[89], f[92:95])
        elif w[88] & 3 in (2, 3):
            pts.append(f[89] * lum(f[92:95]))
    if sun is None:
        return None
    pts.sort()
    return sun[0], sun[1], pts[len(pts) // 2] if pts else 0.0


# Two ways, chosen per track from the data (survey of all 21, 2026-10-31):
# - full (mode 1): the Seaside Hill way above, plus the PC point lights. For tracks with a strong warm PC sun
#   (intensity >= 4, red >= blue) whose brightest lightmap texels are sunlit ground (sunlit - ambient luminance >= 0.25):
#   Seaside Hill, Samba Studios, Sunshine Tour (classic_d), Shinobi, Dragon Canyon, Afterburner, Sky Sanctuary, Monkey
#   Ball, classic_b.
# - hybrid (mode 2): the rest (night, space, sunset, indoor tracks lit by lamps or a weak / coloured sun: Burning
#   Rangers' PC sun is 0.5 against 651 lamps). There the brightest texels are lamp-lit, and measuring a sun from them
#   would invent one. The lightmap stays (it holds every lamp); a shadow takes away the PC sun's share of the light,
#   share = sun / (sun + median lamp) by luminance, clamped to 0.15..0.7, only where the lightmap is bright (dark texels
#   are in the bake's shade already: roofs and caves cannot darken twice). Shadows on karts scale with it (share / 0.7).
# data/hd/saartplus/sunlit/<folder>.bin: 'SUN3', u32 mode, ambient RGB, sun RGB (flat ground), kart shadow scale,
# hybrid share, u32 n, n x (x y z range r g b exponent).
# Tracks kept on the hybrid whatever the survey says: Samba Studios (Vita 'samba'; owner 2026-11-01: its intro area
# over-exposed with the full mode, fine with Sun lighting off - indoors the full mode relies on the roof's real-time
# shadow, and roofs the fly-by camera never drew cast none; its lightmap holds the studios' shade and stage lights)
# Sunshine Tour too (Vita 'classic_d', folder samba; owner, 2026-11-10 against PC footage: outdoor streets covered in shadow,
# light popping in the 'boxing ring', the transition tubes white): the same half-indoor layout, kept on its bake.
# (owner, 2026-11-10: Sunshine Tour back on the full mode once its dome's shadow was found, gl_shadows kTrackReach)
# (owner, 2026-11-11, against PC footage: Samba Studios' outdoor streets and canal not sunny - the hybrid keeps the Vita bake's
# dull tones. Back on the full mode now that the studio roofs reach (gl_shadows kTrackReach) and out-of-view casters are kept;
# Sunshine Tour, the same half-indoor layout, looks right on it.)
SUNLIT_HYBRID = set()  # was {'samba'}
# Tracks left on their bake alone (no run-time sun): Sunshine Tour (Vita 'classic_d', folder samba; owner 2026-11-10, second
# look against footage of the original: even hybrid shades the start street's sunlit buildings, and the tubes wash out white).
SUNLIT_OFF = set()  # was {'classic_d'} (Sunshine Tour) until the dome's shadow was found, 2026-11-10


# Dream Valley (owner, 2026-11-02, against PC footage: "doesn't look sunny", wrong shadows on the ceiling): its PC sun is weak
# (0.8; SpringValley_Sun) and the valley is nearly flat-lit, textures at about full colour, ceilings as bright as the ground,
# so the survey above called it hybrid and the Vita lightmap's dull tones and baked blotches stayed. Full mode with a large
# ambient and that small warm sun: ambient, flat-ground sun in lightmap units (the shaders draw albedo x 2 x value, so 0.5 is
# full colour). The values are set by eye against the footage, not measured.
SUNLIT_FLAT = {'nights': ((0.40, 0.43, 0.42), (0.16, 0.15, 0.10)),
               # Graveyard Gig (owner, 2026-11-14: "the track itself is still too dark"): the moon x1.0 of the PC's colour, but
               # the survey's ambient (lightmap level - moon) fell to its 0.05 floor - every shaded surface darker. Set by hand:
               # a slightly purple night sky light above the earlier 0.06 0.11 0.35, the moon as SUNLIT_PC_SUN 1.0 gave
               # ... then the PC's balance (owner, 2026-11-16, final lap vs PC clip 3:02: ours purple-violet everywhere, the PC's
               # cellars and interiors warm amber; PC scene: ambient 0.03 against a moon of 5, no lightmaps - the lamps carry the
               # look, auto exposure brightens): ambient about a quarter, the lamps x2 (TRACK_TONE), auto exposure lifts it
               'houseofthedead': ((0.03, 0.035, 0.10), (0.11, 0.23, 0.88)),
               # Burning Rangers (owner, 2026-12-01, against PC clip 9Ywo80RxT9g: "our build is very flat"; the PC start grid's
               # floor near white beside hard shadows): PC scene - sun 0.5 x 0.34 0.55 1.0 (Default_Sun_Blend_01), ambient 0.05 x
               # 0.05 0.10 0.23, about 50:1; ours measured sky 0.08 0.17 0.24 against that same sun, 2:1 - every shadow and lamp
               # pool washed flat and lilac-grey. The sun as the PC's, the ambient a quarter in the PC's blue (as Graveyard Gig):
               # the 651 lamps carry the look, auto exposure lifts it
               'burningrangers': ((0.025, 0.045, 0.09), (0.17, 0.27, 0.50))}
# Light colour desaturation per track (owner, 2026-11-17: "a strong blue hue" - Graveyard Gig captures 4347 / 4942 vs the
# owner's clip Ly2YjFtllhE 0:16-0:22: its moonlit cobbles lilac-grey (RGB ~99 92 145, blue 1.5x red), ours 18 22 83 (4.6x);
# the kart 24 33 153 vs 86 99 184. Galactic Parade's start room (7522) the same, racer ambient 0.73 0.85 1.91). The PC's blue
# moon (5 x 0.11 0.23 0.88) is compressed toward lilac by its HDR curve; ours stays in the linear range. Each light colour
# (moon / sun, sky ambient, the racer lighting's SH terms) moves this far toward its own luminance - brightness kept, the
# lamps' colours left alone. Set by eye: 0.7 takes the moon's 8:1 blue to about 2:1.
LIGHT_DESAT = {'houseofthedead': 0.7, 'starlightcarnival': 0.6}


# The share of the run-time sun moved into the ambient, per track (full mode). Galactic Parade (owner, 2026-11-17: intro
# "still very blue" vs PC clip -Mbq7YGiBLI 0:09 - its start-room floor 52 93 167, ours 11 12 33): the room is roofed, so
# all of it lies in the sun's cast shadow, and the shadow composite (gl_ssao.cpp, sun-lit tracks: the sun's share taken,
# the ambient x shadow_ambient 0.55) left the floor x0.3 (capture 2324: 0.147 0.155 0.225 -> 0.038 0.046 0.083, shade
# image 38/255 = x0.3; the sun's share ~0.45 of a weak space sun 0.09 0.09 0.18). The room's colour at a quarter of its
# light read as deep blue. Moved to the ambient, the shadow has little to take; karts keep their own shadow term.
SUN_TO_AMBIENT = {'starlightcarnival': 0.8}


def desat(c, s):
    """A light colour moved s of the way toward its luminance (0.3 0.59 0.11)."""
    lum = 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    return [lum + (x - lum) * (1.0 - s) for x in c]


# OutRun Bay's PC sun is as strong and warm as Seaside Hill's (6.5, no local lights), but its Vita lightmap is nearly flat, so
# no sun can be measured from it and the survey called it hybrid. Full mode with the PC sun's colour x this, the rest of the
# lightmap's sunlit level as ambient (open ground keeps today's brightness). 0.5 is about Seaside Hill's sun; set by eye.
PC_SUN_COLOUR = {'panzerdragoon', 'classic_b'}
PC_LIGHT_CAL = {'panzerdragoon': (1.0, 1.55)}  # (sky x 2.0 for one add-on - owner: 'shadows too high', the shade measured ~ the PC's already)
PC_SKY_GI = {'panzerdragoon', 'classic_b'}  # (+ Shibuya 2026-12-17 - owner: 'many areas look dark/purplish'; saart_gisky 0.352 0.387 0.856 (blue / red 2.4) from the Vita lightmap estimate, the PC GI open-air level 1.03 1.04 1.26 (1.2))
FOLIAGE_PC_KEYS = {'panzerdragoon', 'classic_b'}  # (the foliage table also under the PC copies' keys - track_foliage_file)
DC_GLOW_EXPOSURE = 4.0  # (the cave machines' glow x this, linear - our exposure is fixed where the PC's lifts the cave; track_pc_shine)  # (the sky's hue from the PC's GI open-air level, not the Vita lightmap - track_sunlit_file)  # (sky, sun) x - measured against PC frames (track_sunlit_file)  # (the sun's colour from the PC's directional light, not the Vita lightmap - track_sunlit_file)
PC_SUN_FROM_INTENSITY = set()  # (+ monkeyball below)
PC_SUN_PER_INTENSITY = 0.142  # (display-terms sun luminance a unit of PC sun intensity: Dragon Canyon 0.143, Shibuya 0.140)
SUNLIT_PC_SUN = {'outrun': 0.5,
                 # Graveyard Gig (owner, 2026-11-14: "convert graveyard gig to full lights"): the PC lights it live - a blue
                 # moon as the sun (5.0 x 0.11 0.23 0.88), 379 point lamps, almost no ambient (0.03); on the hybrid until
                 # now (lightmap kept, no PC lamps). 0.5 as OutRun: moonlight ~0.06 0.12 0.44 on flat ground; set by eye
                 'houseofthedead': 1.0,  # (0.5 first; owner, 2026-11-14: "moonlight outside also" too dark vs PC)
                 # ... and every other hybrid track (owner, 2026-11-14: "switch all of them to full lights"): night / indoor
                 # tracks lit by lamps on PC (weak, cool suns) and Skies of Arcadia (a strong warm sun, but a flat lightmap);
                 # same first value, set by eye on device later
                 'billyhatcher': 0.5, 'burningrangers': 0.5, 'skiesofarcadia': 0.5, 'allstarfinale': 0.5, 'classic_a': 0.5,
                 'classic_c': 0.5, 'goldenaxe': 0.5, 'jetsetradio': 0.5, 'starlightcarnival': 0.5}


# Normal maps on the track surfaces (owner, 2026-11-08: the PC's depth comes from its normal maps; the mobile track shaders
# read none). The mobile materials have no normal slot, so the runtime pairs them: data/hd/saartplus/normals/<folder>.bin,
# 'NRM1', u32 n, n x {u32 colour key, u32 normal key}. A key identifies a texture by its converted level 0 as the game uploads
# it (FNV-1a of its first 1024 bytes, xor width << 16 | height; textures whose level 0 is under 1024 bytes are skipped);
# runtime/gles_host.cpp keys the uploads the same way and binds the normal map of a draw's colour texture. Pairs: the Vita
# materials naming one _diff and one _norm texture.
NORMALS_DIR = 'data/hd/saartplus/normals/'


def texture_key(gpu, w, h, level0):
    """FNV-1a of level 0's first 1024 bytes and of 1024 bytes sampled across it (byte i * 2654435761 mod n; the first 1024
    alone matched 67 different textures that start with the same rows, 2026-11-08), xor w << 16 | h. Same as
    runtime/gles_host.cpp texture_key."""
    n = min(level0, len(gpu))
    if n < 1024:
        return None
    x = 0x811c9dc5
    for b in gpu[:1024]:
        x = ((x ^ b) * 0x01000193) & 0xffffffff
    for i in range(1024):  # spread (an even stride hit one column and channel of power-of-two widths)
        x = ((x ^ gpu[(i * 2654435761) % n]) * 0x01000193) & 0xffffffff
    return x ^ (((w & 0xffff) << 16) | (h & 0xffff))


# Version 3 (owner, 2026-11-08: the start plaza 'missing the stone texture'): the PC draws it with stoneplatform_a_detail
# (sand_detail colour and normal over stone_platform_a), a material the Vita does not have. Pairs now also carry the detail
# colour texture and the detail UV transform; textures a layout (1 normal DXT5, 2 colour DXT1, 3 colour DXT5).
# 'NRM3': as NRM2, pairs {u32 colour key, i32 normal, i32 detail normal, i32 detail colour, f32 u row[4], v row[4]}.
# Version 2 (owner, 2026-11-08: no visible change - the Vita gives normal maps to stone and rock only, 3.7% of the sunlit
# draws; the PC's roads have tracksurface_*_norm plus a tiled sand_detail_norm, the grain of its plaza): the PC's normal maps
# themselves, shipped in the file and uploaded by the runtime. 'NRM2', u32 textures, each {u32 w, h, mips, layout (1 = DXT5
# with x in alpha and y in green, the PC's), bytes, the DXT5 mip chain}, u32 pairs, each {u32 colour key, i32 normal, i32
# detail normal} (texture indices, -1 none). Pairs: the PC materials (one _diff with a _norm, and sand-style _detail_norm).
NORMAL_PC_TRACKS = None  # every track (owner, 2026-11-08); a set limits it
# (called with the Vita level name; the tuning loop writes it under the add-on folder: Vita samba -> 'classic_d' and back)


# 'NRM4' (owner, 2026-12-04: Burning Rangers' tiles "just flat, no specularity", the panels matte): as NRM3, each pair + i32
# specular map (texture index, -1 none; the PC material's _spec, colour layout) - the PC's lit shaders scale their highlights
# by its red (fam. vp_vn_vt_vtg_tnv_ttv_ct_nt_st_..._8fbe3e0f, Lit1Light: specmap.x x gSpecularColour.x x (R.V)^w). Pairs also
# for materials with a specular map and no normal map. Only these tracks (the runtime's PC lit path reads them).
PC_SPEC_MAP_TRACKS = {'burningrangers', 'afterburner', 'panzerdragoon', 'classic_b'}  # (Ocean View out 2026-12-16: its 2026-12-09 state)
#  # (+ Dragon Canyon 2026-12-12)
#  # (seasidehill2: 2026-12-10, the PC environment treatment, as AfterBurner)
#  # (afterburner: owner, 2026-12-07, "move on to materials" - with gles_host g_pc_sun)


def track_normals_pc(track):
    import lightbake
    vit = {r.name_hash: r for r in lightbake.scene(track) if r.type == vc.TEXTURE_TYPE}
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    ptex = {r.name_hash: r for r in pc if r.type == vc.TEXTURE_TYPE}

    def name(r):
        m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(r.payload))
        return m.group(1).decode() if m else ''
    keys, texs, index = {}, [], {}

    def colour_key(h):
        if h not in keys:
            keys[h] = None
            r = vit.get(h)
            if r is not None:
                keys[h] = final_key(track, r)  # (as shipped: the PC / mobile copy where swapped)
            elif track in ('monkeyball', 'shinobi', 'goldenaxe') and h in ptex and ptex[h].gpu and ptex[h].gpu[:4] == b'DDS ':
                # (a PC-only texture, shipped as the PC's own DDS by the model swap - owner, 2026-12-19, Temple Trouble's gold "the detail
                # is still missing": goldenwalltile_b_diff is not in the Vita scene, so its pair had no key; run-time key ed861a52 = this)
                d = ptex[h].gpu
                try:
                    ph, pw = struct.unpack_from('<2I', d, 12)
                    fourcc = struct.unpack_from('<4s', d, 84)[0]
                    pf = DDS_ENGINE[fourcc][0] if fourcc in DDS_ENGINE else None
                    keys[h] = texture_key(d[128:], pw, ph, _level0(pf, pw, ph)) if pf is not None else None
                except (struct.error, KeyError, ValueError):
                    keys[h] = None
        return keys[h]

    def tex_index(h):
        if h in index:
            return index[h]
        d = ptex[h].gpu
        index[h] = -1
        if d[:4] != b'DDS ' or d[84:88] not in (b'DXT5', b'DXT1'):
            return -1
        # (a _spec map is a colour layout: the runtime reads its red as the PC shaders do)
        colour = name(ptex[h]).endswith('_diff') or name(ptex[h]).endswith('_spec')
        layout = 1 if not colour else (3 if d[84:88] == b'DXT5' else 2)
        if layout == 1 and d[84:88] != b'DXT5':
            return -1
        bs = 16 if d[84:88] == b'DXT5' else 8
        hh, w = struct.unpack_from('<2I', d, 12)
        mips = max(1, struct.unpack_from('<I', d, 28)[0])
        n = sum(((max(w >> m, 1) + 3) // 4) * ((max(hh >> m, 1) + 3) // 4) * bs for m in range(mips))
        if 128 + n > len(d):
            return -1
        texs.append(struct.pack('<5I', w, hh, mips, layout, n) + d[128:128 + n])
        index[h] = len(texs) - 1
        return index[h]
    pairs = {}
    diff_key, n_alias = {}, [0]  # (colour texture hash -> its key; aliases added)
    n_dl = [0]  # (detaillambert pairs with their detail normal)
    for r in pc:
        if r.type != vc.MATERIAL_TYPE:
            continue
        hs = [struct.unpack_from('<I', r.payload, o)[0] for o, i in r.fixups if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE]
        hs = [h for h in hs if h in ptex]
        nm = {h: name(ptex[h]) for h in hs}
        diffs = [h for h in hs if nm[h].endswith('_diff') and 'detail' not in nm[h]]
        norms = [h for h in hs if nm[h].endswith('_norm') and 'detail' not in nm[h]]
        dnorms = [h for h in hs if nm[h].endswith('_norm') and 'detail' in nm[h]]
        ddiffs = [h for h in hs if nm[h].endswith('_diff') and 'detail' in nm[h]]
        specs = [h for h in hs if nm[h].endswith('_spec') and 'detail' not in nm[h]] if track in PC_SPEC_MAP_TRACKS or (track == 'shinobi' and b'blinnfresnel_detail_ddnse' in r.payload) else []
        if track in STATUE_CUBES and b'blinnfresnel_detail_ddnse' in r.payload:  # (its reflection cube, city_ref2_diff, is no colour texture)
            diffs = [h for h in diffs if nm[h] not in ('city_ref2_diff', 'templereflection_diff')]
        if len(diffs) != 1 or (not norms and not dnorms and not specs):
            continue
        k = colour_key(diffs[0])
        if k is None:
            continue
        diff_key[diffs[0]] = k
        a = tex_index(norms[0]) if norms else -1
        b = tex_index(dnorms[0]) if dnorms else -1
        c = tex_index(ddiffs[0]) if ddiffs else -1
        sp = tex_index(specs[0]) if specs else -1
        # the detail UV transform (detailblinn_ddnns materials: two float4 rows at 0x600, u' = row0.xy . uv + row0.z, the
        # w the detail colour's weight, as the mobile shaders' gDetailUVTransMtxU / V)
        xf = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        p = bytes(r.payload)
        if (b >= 0 or c >= 0) and b'detailblinn_ddnns' in p and len(p) >= 0x620:
            t = struct.unpack_from('<8f', p, 0x600)
            if all(abs(x) < 64 for x in t) and 0.0 <= t[3] <= 1.0 and (t[0] or t[1]) and (t[4] or t[5]):
                xf = t
            else:
                b = c = -1
        elif track in ('monkeyball', 'shinobi', 'goldenaxe') and c >= 0 and b'blinnfresnel_detail_ddnse' in p and len(p) >= 0x670:
            # (Temple Trouble's gold - owner, 2026-12-19, PC frame 88301: "some embossing on the gold too thats missing on our end": the
            # PC's blinnfresnel_detail_ddnse (04aba500_ps) multiplies the albedo by tiledetail_diff, mix(1, detail, gDetailUVTransMtxV.w);
            # the transform rows at 0x650 / 0x660 (goldenwalltile_b: tiling 4, weight 0.85). Colour only (no detail normal in this family);
            # the weight goes in the U row's w, as the runtime reads it (saart_dxu.w))
            t = list(struct.unpack_from('<8f', p, 0x650))
            if all(abs(x) < 64 for x in t) and 0.0 <= t[7] <= 1.0 and (t[0] or t[1]) and (t[4] or t[5]):
                t[3] = t[7]
                xf, b = tuple(t), -1
            else:
                b = c = -1
        elif track == 'panzerdragoon' and (b >= 0 or c >= 0) and 0x2f60094a in [struct.unpack_from('<I', p, o)[0] for o, i in r.fixups] and len(p) >= 0x5e0:
            # (Dragon Canyon's detaillambert_waterline materials, cbdesc 2f60094a: gDetailUVTransMtxU / V at 0x5c0 - canyon_d_01 tiling 8,
            # rock_abc 0.5, cavemouth_01 10, strength .w 1; gColourMul 1.3 at 0x620 as known. The PC shader 05631500_ps adds the detail
            # normal x U.w to the normal map's. Owner, 2026-12-14: the walls' fine relief. The detail colour stays the mobile shader's own
            # (it applies gDetailAlbedoTexture itself): normal only)
            t = struct.unpack_from('<8f', p, 0x5c0)
            if all(abs(x) < 64 for x in t) and 0.0 <= t[3] <= 1.0 and (t[0] or t[1]) and (t[4] or t[5]):
                xf, c = t, -1
                n_dl[0] += 1 if b >= 0 else 0
            else:
                b = c = -1
        elif b >= 0 or c >= 0:
            b = c = -1
        if a < 0 and b < 0 and sp < 0:
            continue
        if k in pairs:
            o = pairs[k]
            if o[1] >= 0 and b < 0:
                if o[4] < 0 and sp >= 0:
                    pairs[k] = o[:4] + (sp,)
                continue  # a material with the detail layer wins over a plain one for the same colour texture
            if track == 'goldenaxe' and o[2] >= 0 and c < 0:  # (nor a plain material the metal's detail colour: frameholder_diff)
                continue
            if a < 0 and o[0] >= 0:  # (a spec-only material does not take the normal map away)
                pairs[k] = o[:4] + (sp if sp >= 0 else o[4],)
                continue
            if sp < 0:
                sp = o[4]
        pairs[k] = (a, b, c, xf, sp)
    # (+ the same pair under the key of the PC's own copy of the colour texture: the PC-model swap ships the PC's texture under the Vita's
    # hash where final_key predicts the Vita's - owner, 2026-12-13, Dragon Canyon's walls "missing all the dips and ledges" against the PC:
    # the runtime keyed the walls' colour textures by the PC copies (rock_abc_diff 8b18bebd, canyon_d_01_area_diff ebca610b, 7b7845e2
    # e0ad7a25 - '[normals] ... n', unpaired) while the pairs were under the Vita keys (6d075997, c8f37808): no normal maps on the walls)
    # (+ Temple Trouble, 2026-12-19 - its gold had no normal / detail map at run time: saart_nm.x 0, saart_nd.w 0; the gold's colour key
    # ed861a52 not among the pairs - the PC copy's key, as Dragon Canyon's walls)
    pcs = _pc_scene_textures(track) if track in ('panzerdragoon', 'monkeyball', 'shinobi', 'goldenaxe') else {}  # (Dragon Canyon only since 2026-12-16)
    for h, k in list(diff_key.items()):
        d = pcs.get(h)
        if d is None or k not in pairs:
            continue
        try:
            ph, pw = struct.unpack_from('<2I', d, 12)
            fourcc = struct.unpack_from('<4s', d, 84)[0]
            pf = DDS_ENGINE[fourcc][0] if fourcc in DDS_ENGINE else None
            k2 = texture_key(d[128:], pw, ph, _level0(pf, pw, ph)) if pf is not None else None
        except (struct.error, KeyError, ValueError):
            k2 = None
        if k2 is not None and k2 != k and k2 not in pairs:
            pairs[k2] = pairs[k]
            n_alias[0] += 1
    if n_dl[0]:
        print('normal maps (PC) %s: %d detaillambert materials with their detail normal map' % (track, n_dl[0]))
    if n_alias[0]:
        print('normal maps (PC) %s: %d pairs also under the PC copies\' keys' % (track, n_alias[0]))
    if not pairs:
        return None
    v4 = track in PC_SPEC_MAP_TRACKS
    out = (b'NRM4' if v4 else b'NRM3') + struct.pack('<I', len(texs)) + b''.join(texs) + struct.pack('<I', len(pairs))
    out += b''.join(struct.pack('<I3i8f', k, a, b, c, *xf) + (struct.pack('<i', sp) if v4 else b'')
                    for k, (a, b, c, xf, sp) in sorted(pairs.items()))
    print('normal maps (PC) %s: %d textures, %d pairs (%d with detail colour, %d with a specular map), %.1f MB' % (
        track, len(texs), len(pairs), sum(1 for v in pairs.values() if v[2] >= 0), sum(1 for v in pairs.values() if v[4] >= 0),
        len(out) / 1e6))
    return out


# Decals (owner, 2026-11-08: House of the Dead's posters flicker as the kart nears them): the Vita draws decal materials
# (shader *_decal_*: ablightmap_decal_d, ...) over the surface they sit on; converted, they are plain opaque draws in the
# wall's plane and fight it for depth. decals/<folder>.bin: 'DCL1', u32 n, n x u32 colour key (texture_key of the converted
# texture, as the normal-map pairs); the runtime draws those with a polygon offset towards the camera.
DECALS_DIR = 'data/hd/saartplus/decals/'


# The key of a texture as shipped (owner, 2026-11-17, after the PC / mobile texture swaps: Fuji white again, the trees'
# harsh shadows back, rings grey, distant islands white - the runtime's tables (overrides, foliage, decals, normal-map pairs)
# were keyed from the Vita textures, the swapped ones upload other data). Same choice as the scene build: the converted
# Vita texture, mobile's copy if it has more pixels (mobile_larger_textures), the PC's .dds if more (pc_larger_textures);
# None where the runtime keys nothing (half-float). Level 0 as the runtime keys it (texture_key).
_PC_TEX = {}


def _pc_scene_textures(track):
    if track not in _PC_TEX:
        try:
            _PC_TEX[track] = {r.name_hash: r.gpu for r in vc.read_scene(
                vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
                if r.type == vc.TEXTURE_TYPE and r.gpu and r.gpu[:4] == b'DDS '}
        except (OSError, KeyError, ValueError, FileNotFoundError):
            _PC_TEX[track] = {}
    return _PC_TEX[track]


def _level0(fmt, w, h):
    blk = {4: 8, 25: 8, 5: 16, 6: 16}.get(fmt)
    return ((w + 3) // 4) * ((h + 3) // 4) * blk if blk else w * h * 4


def final_key(track, r):
    try:
        c = vc.convert_texture(r)
    except (NotImplementedError, ValueError, struct.error, KeyError):
        return None
    w0 = struct.unpack_from('<16I', c.payload)
    w, hh, fmt, gpu = w0[3], w0[4], w0[6], c.gpu
    name = c.payload[0x40:c.payload.index(b'\0', 0x40)].decode('latin-1') if len(c.payload) > 0x40 else ''
    if not w0[8] and '_norm' not in name:
        if track in TRACK_REPLACES:
            m = next((x for x in mob_scene_resources(TRACK_REPLACES[track][0]) if x.type == vc.TEXTURE_TYPE and
                      x.name_hash == r.name_hash and len(x.payload) > 0x40 and x.gpu), None)
            if m is not None:
                b = struct.unpack_from('<16I', m.payload)
                if not b[8] and b[3] * b[4] > w * hh and (fmt == b[6] or b[6] == 1 or (fmt == 4 and b[6] == 25)):
                    w, hh, fmt, gpu = b[3], b[4], b[6], m.gpu
        d = _pc_scene_textures(track).get(r.name_hash)
        if d is not None:
            ph, pw = struct.unpack_from('<2I', d, 12)
            flags, fourcc, bits = struct.unpack_from('<I4sI', d, 80)
            rmask = struct.unpack_from('<I', d, 92)[0]
            pf = DDS_ENGINE[fourcc][0] if fourcc in DDS_ENGINE else (1 if not flags & 4 and bits == 32 and rmask == 0x00ff0000 else None)
            if pf is not None and pw * ph > w * hh and not (fmt in (1, 5, 6) and pf == 4):
                w, hh, fmt, gpu = pw, ph, pf, d[128:]
    if fmt == 13:  # half-float RGBA: 8 bytes a pixel (the runtime keys these too since 2026-11-17)
        return texture_key(gpu, w, hh, w * hh * 8)
    return texture_key(gpu, w, hh, _level0(fmt, w, hh))


def vita_colour_key(r):
    try:
        c = vc.convert_texture(r)
        w, hh, fmt = struct.unpack_from('<I', c.payload, 12)[0], struct.unpack_from('<I', c.payload, 16)[0], struct.unpack_from('<I', c.payload, 24)[0]
        _f, elem, comp = vc.GXM_FORMATS[struct.unpack_from('<I', r.payload, 36)[0] >> 24]
        return texture_key(c.gpu, w, hh, w * hh * 4 if fmt == 1 else vc.level_size(w, hh, elem, comp))
    except (NotImplementedError, ValueError, struct.error, KeyError):
        return None


# ... and textures drawn in front by name, where two overlapping set pieces fight for the same pixels (owner, 2026-12-04: Burning
# Rangers' central column room walls flicker - captures 7806 / 14053: the atrium wall (atriumwall_a, prog 494) and the central
# section panel over it (centralsection_h, prog 583) at one depth, the winner changing frame to frame): the panel in front
DECAL_TEXTURES = {'burningrangers': {b'centralsection_h_diff'}}


def track_decals_file(track):
    import lightbake
    res = lightbake.scene(track)
    tex = {r.name_hash: r for r in res if r.type == vc.TEXTURE_TYPE}
    keys = set()
    for t in tex.values():
        m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(t.payload))
        if m and m.group(1) in DECAL_TEXTURES.get(track, ()):
            k = final_key(track, t)
            if k:
                keys.add(k)
            print('decal by name %s %s: key %s' % (track, m.group(1).decode(), '%08x' % k if k else 'none'))
    for r in res:
        if r.type != vc.MATERIAL_TYPE or b'_decal' not in bytes(r.payload):
            continue
        for o, i in r.fixups:
            if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE:
                h = struct.unpack_from('<I', r.payload, o)[0]
                t = tex.get(h)
                if t is None:
                    continue
                m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(t.payload))
                if m and (m.group(1).endswith(b'_spec') or m.group(1).endswith(b'_norm')):
                    continue
                k = final_key(track, t)
                if k:
                    keys.add(k)
    if not keys:
        return None
    return b'DCL1' + struct.pack('<I', len(keys)) + b''.join(struct.pack('<I', k) for k in sorted(keys))


# Foliage (owner, 2026-11-09: since the real-time sun and shadows the card foliage is ugly - 'a blob of shadow on the
# bottom and a bright highlight at the top' of each piece, worst on Seasonal Shrines; captures 23976.., log 1109_fol).
# The leaf cards' normals point out of each clump like a sphere's, so N.L darkens the lower cards and lights the upper
# ones, and the shadow composite adds the canopy's shadow. Their colour keys here; the runtime (gles_host sunlit_update)
# draws them with the baked lighting as it is and no sun share (no real-time shadow): foliage/<folder>.bin 'FOL1', u32 n,
# n keys. By texture name: leaves, blossoms, bushes, ferns, branches, ivy, grass blades - not trunks or ground grass.
FOLIAGE_DIR = 'data/hd/saartplus/foliage/'
FOLIAGE_NAME = re.compile(rb'leaf|leaves|blossom|bush|fern|branch|ivy|vine|foliage|frond|grassblades|plants_|flower|sakura|'
                          rb'pine|palmtree|bambooforest|treetop|hedge|shrub|^tree_|_tree_', re.I)
FOLIAGE_NOT = re.compile(rb'trunk|culm|bark|root|canopy|hotel|ground|road|rock|stone|garden|hillgrass|_norm|_spec|_emis', re.I)


def track_foliage_file(track):
    import lightbake
    keys, names = set(), []
    for r in lightbake.scene(track):
        if r.type != vc.TEXTURE_TYPE:
            continue
        m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(r.payload))
        if not m or not FOLIAGE_NAME.search(m.group(1)) or FOLIAGE_NOT.search(m.group(1)):
            continue
        k = final_key(track, r)
        if k:
            keys.add(k)
            names.append(m.group(1).decode())
    if track in FOLIAGE_PC_KEYS and os.path.isdir(PC):
        # (+ the keys of the PC's own copies as shipped - owner, 2026-12-14, Dragon Canyon's trees: "a blob shadow that sits at the bottom of
        # each bush of leaves"; taps 3404 / 3406 / 3438: pine_a_facecamera_diff drawn as the PC copy (key acba364f), the table had the Vita
        # copy's - not foliage, so the ordinary surfaces' shadow (sun share 0.6) on the leaves, as the normal-map pairs before)
        import pc_model
        pcs = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
        for r in pcs:
            if r.type != vc.TEXTURE_TYPE:
                continue
            m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(r.payload))
            if not m or not FOLIAGE_NAME.search(m.group(1)) or FOLIAGE_NOT.search(m.group(1)):
                continue
            try:
                c = pc_model.pc_texture(r)
                w0 = struct.unpack_from('<16I', c.payload)
                k = texture_key(c.gpu, w0[3], w0[4], _level0(w0[6], w0[3], w0[4]))
            except (ValueError, KeyError, struct.error, TypeError):
                continue
            if k and k not in keys:
                keys.add(k)
                names.append(m.group(1).decode() + ' (PC copy)')
    if not keys:
        return None
    print('  foliage %s: %s' % (track, ', '.join(sorted(set(names)))))
    return b'FOL1' + struct.pack('<I', len(keys)) + b''.join(struct.pack('<I', k) for k in sorted(keys))


# Per-texture overrides (owner, 2026-11-08: Shinobi's Mt Fuji solid white, and low-res once fixed; a cap on every bright
# material 'affected many areas', undone): named colour textures only. Each gets the PC's texture in its place and/or a
# cap on that draw's gColourMul (largest channel; the Fuji materials carry the PC / Vita HDR (9,7,7) (8,5,4.5)
# (7.5,9,10) and the snow went 4x past white). overrides/<folder>.bin 'OVR1': u32 ntex, textures as NRM3 (layout 2 colour
# DXT1, 3 colour DXT5), u32 n, n x {u32 colour key, i32 texture (-1 keep), f32 gColourMul cap (0 none)}.
OVERRIDES_DIR = 'data/hd/saartplus/overrides/'
# Per-track picture brightness (the tone curve's exposure bias; setting default 1.3) and saturation (setting 1.1), owner's
# values; None = the setting. data/hd/saartplus/tone/<folder>.bin: 'TON1' + 2 floats (0 = the setting). Keys: Vita names.
TONE_DIR = 'data/hd/saartplus/tone/'
# (brightness, saturation, local light strength, enclosed-space reference): the 3rd and 4th floats since 2026-11-11.
# The 4th (full sun mode only): where the lightmap's max channel is below ref the bake is used as it is (the hybrid's look),
# above ref + 0.15 the run-time sun / sky light / PC lamps, blended between - the bake's dark indoor spaces stay dark
# (runtime/gles_host.cpp kSunlitFsDecl).
TRACK_TONE = {'classic_a': (0.8, None, None, None),  # Roulette Road (owner, 2026-11-10: "Casino Highway" brightness 0.8)
              # Samba Studios (owner, 2026-11-11: brightness 1.0, local lights 1x; the hangars far darker on PC - full sun
              # mode lit them like the street)
              # (5th: the bake x this where it is used as it is - owner, 2026-11-12: the canal and western sets too dim / deep,
              # "brighter but not outside bright")
              # (owner, 2026-11-13, vs the PC clip: outdoors "feels like a cloudy day rather than sunny" - the canal capture
              # at ~57% of the PC frame's brightness, mid-tones less than half, more saturated (0.55 vs 0.31): exposure
              # SAMBA_EXPOSURE (the indoor zones' gains and every zone's lamps / SAMBA_EXPOSURE below: indoors unchanged),
              # saturation 0.9
              # saturation 1.1 (owner, 2026-11-13: "make saturation on samba 110")
              # (2026-11-24, the PC's model - analysis/samba_lighting.md: sky light x the bake's openness (AMBIENT_OPENNESS),
              # the sun with real-time shadows (roofs kept as casters), the PC lamps; the local light 1x, the enclosed
              # reference 0.3 and the bake gain 1.3 withdrawn with the zones; exposure and saturation kept)
              'samba': (1.6, 1.1, None, None, None),
              # Ocean View (owner, 2026-11-12: brightness 1.0; 0.7 since 2026-12-11 - owner: "compare overall brightness with frame 8089":
              # the sunlit road there 0.73 display, ours 0.86 - 0.90 (screenshot 19.07.07), ~1.43 x in linear light. The exposure key x 0.7
              # for build 001822 did nothing - "brightness looks exactly the same": the auto exposure is off in the owner's setup)
              # (local lights FIXED on the PC-environment tracks - owner, 2026-12-14: "turning local lights down fixed the cave opening ...
              # Seems like we should work around 1x for pc environments": the x 8 setting was for the Vita / mobile era's faint baked lamps;
              # the PC's lamps come at the PC's strength. Dragon Canyon x 1; the approved Ocean View / Afterburner at the x 8 they were approved
              # with (the setting now 1x); Burning Rangers in gles_host light_gain)
              'seasidehill2': (0.9, None, -8.0, None),  # (0.9 2026-12-16 - owner: "track exposure is just slightly too bright"; 1.0 the 2026-12-09 value)
              'afterburner': (None, None, -8.0, None),
              'panzerdragoon': (None, None, -1.0, None),
              'classic_b': (None, None, -1.0, None),  # (PC environment 2026-12-16: the PC's lamps at x 1)
              'nights': (1.0, None, -4.0, None),  # Dream Valley (owner, 2026-11-14: "a little too bright" at the 1.6 setting;
              # local lights fixed 4x - owner, 2026-11-28: "set NIghts local lights to 4x")
              # (Seasonal Shrines' brightness 1.0 out 2026-12-21: PC environment)
              # Dragon Canyon (owner, 2026-11-14, own clip vs PC clip 3V9UpjI3Wvs ~0:36: the pillar cave flat grey, its lamps
              # making no pools - "the pools were there when we had vita baked lights"): full mode lit the cave with the
              # open-air ambient (0.24 0.22 0.32) and its PC lamps are faint in our units (cyan ~0.2, range 25 - scaled to the
              # strong PC sun), so they vanish; on PC the cave is near black around them. As Samba Studios' hangars: the
              # enclosed-space reference - where the Vita lightmap is darker than 0.3 its bake (with the baked lamp pools)
              # is used as it is, the run-time sun / sky / lamps above 0.45
              # (off 2026-12-12 with the PC environment - runs auto_1212q-s: the PC geometry has no lightmap, so the 'bake below 0.3' rule
              # read nothing there: the cave and its approach black; the PC's cave is lit by its lamps and sky)
              # 'panzerdragoon': (None, None, None, 0.3),
              # Graveyard Gig: local lights 16 (twice the owner's 8 setting) - the PC balance with SUNLIT_FLAT's low ambient
              # (brightness 1.6; local lights FIXED: owner, 2026-11-16, "16x local lights default ... should replace whatever
              # setting I have chosen" - a negative value: that gain whatever the LOCAL LIGHTS setting, runtime light_gain;
              # -32 = base 16 x their setting 16 / 8, the look they approved)
              'houseofthedead': (1.6, None, -32.0, None),
              # Graffiti City (owner, 2026-11-23: "make jet set radio's local lights 4x"): base 4, x the LOCAL LIGHTS setting / 8;
              # FIXED 4 (owner, 2026-11-28: "set graffiti city to 4x local lights" - with their setting 4x it came out 2x)
              'jetsetradio': (None, None, -4.0, None),
              # Chilly Castle (owner, 2026-11-29: "set billy hatcher to 4x local lights locked like other courses"; vs the PC
              # clip the streets' lamp pools were missing at the 2x setting)
              'billyhatcher': (None, None, -4.0, None)}


# Indoor zones (owner, 2026-11-12: Samba Studios' hangars far brighter than PC - every set visible with its lap's
# spotlights off; the moon rock white): world boxes where the run-time lighting is the PC's indoors - the bake x gain (the
# Vita's dark studio bake; ours is lifted ~3.4x by LIGHTMAP_CURVE and x1.3) plus the PC lamps (which follow the lap
# switching), no street sky light and no sun (the PC's ambient is 0.03, its sun shadowed by the roofs). Boxes from the
# areas' geometry (5-95% of their vertices, + margin): (min x, min y, min z, max x, max y, max z, bake gain, lamp gain).
# analysis/samba_lighting.md
# A negative bake gain is a checker (owner, 2026-11-12: two builds with no visible change): every pixel / vertex the zone
# test catches is painted magenta (runtime/gles_host.cpp), so the test itself is seen on device.
# Outdoor zones (owner, 2026-11-12: "convert the outdoor areas to this lighting system" - the space set's lamp-lit props
# and its water too dim at local lights 1x, the streets over-exposed at 8x): bake gain 0 = the run-time lighting as before
# (sky light, sun, lamps), only the lamps x the zone's lamp gain - so each area's lamps are set apart. First match wins
# (indoor zones first); up to 4.
SAMBA_EXPOSURE = 1.6  # = TRACK_TONE['samba'] brightness over the 1.0 the zones were tuned at
# (Samba Studios' zones withdrawn 2026-11-24 - the PC's model instead (AMBIENT_OPENNESS, roof shadows); they were:
# TRACK_ZONES = {'samba': [(-250, -80, 250, -100, 160, 640, 1.3, 1.0),    # the start grid (-109, -40, 333), between the gorilla
#                          # and space sets: the bake as the hybrid had it on 2026-11-01 (x 1.3 brightness then; owner then:
#                          # intro over-exposed in full sun, fixed by the hybrid; the hybrid undone on 11-11 for sunnier
#                          # outdoors; owner, 2026-11-13: "the race countdown looks blown out ... bring that balanced race
#                          # start lighting back") - roofs the fly-by never draws cast no shadow, so full sun lit the grid
#                          (-600, -80, 255, -250, 160, 640, 0.35, 1.0),   # the gorilla set (kong area) - "finally dark"
#                          (-100, -80, 250, 700, 600, 900, 0.35, 2.0),    # the space set (scifi area): lamps 2x (owner, 2026-11-13; was 8x);
#                          # (box to x 700, y 600, z 900: a hanging planet at its edge was half indoor, half outdoor - owner's
#                          # capture 4122; no other zone reaches z > 250 at x > -250)
#                          (-400, -80, -300, 160, 160, 250, 0.0, 4.0),    # outdoors: the canal street (pirate area): lamps 4x (owner)
#                          (130, -80, -700, 700, 160, 250, 0.0, 1.0)]}    # outdoors: the Wild West set: lamps 1x (0.5x until 2026-11-16 - its white spot pools over-exposed; now rolled off)
# # (owner, 2026-11-12, after the packing fix: "Theater is finally dark!"; the magenta checker showed the space zone)
# # (the exposure raise compensated: bake gains and lamp gains / SAMBA_EXPOSURE - the dark sets and the lamps as approved)
# TRACK_ZONES['samba'] = [z[:6] + (z[6] / SAMBA_EXPOSURE, z[7] / SAMBA_EXPOSURE) for z in TRACK_ZONES['samba']])
TRACK_ZONES = {}
# Dragon Canyon's crystal cave (owner, 2026-11-17, recording 14-55-42 vs PC clip 3V9UpjI3Wvs 0:38: the chamber lit teal by
# its glowing crystals, the tunnel near black; ours dim violet throughout - captures 2295-2819: the floor 0.20 0.18 0.28 from
# the outdoor sky light 0.24 0.22 0.32, then the roofed cave darkened x0.5-0.7 by the sun-shadow rule). The box around the
# chamber's crystal lamps (PC: y ~3.5, x -78..72, z -85..35; the road at y ~-2): the Vita bake (its crystal light) + the PC
# lamps, no outdoor sky / sun (so no sun shadow). Owner's marks inside: (5, -1, -27), (6, -1, -28), (-1, -2, -8), (-3, -2, -5).
# (off 2026-12-12 with the PC environment, as the 0.3 reference above: the zone's 'Vita bake x gain' is black on the PC geometry,
# which has no lightmap - runs auto_1212q-s: the cave floor and the arch road black)
# TRACK_ZONES['panzerdragoon'] = [(-95, -20, -95, 80, 30, 45, 1.0, 1.0)]
# Ocean View's final tunnel (owner, 2026-12-10: "sonic is almost black in the tunnel which is correct, so it's the tunnel that's supposed to be
# dark too"; zone marks 115.5 -73 306.7 / 123.6 -72.1 311.3 under the arch, 143.2 -70.5 317.1 outside; the PC geometry's roof runs ~30 units
# before the first mark to ~25 after it): the vertex-lit pieces' probe fill x 0.3 inside (the PC: no sky or sun under the roof)
# (to the transform gate - owner, 2026-12-10: "i did see the tunnel dark towards the exit ... extend the box to the transform gate": the gate at
# 71.8 -78.5 177.2 (se_entity_transform_gate placement); the PC roof over the road from z ~190 to the exit, the road x ~62-121 to z 270, then
# ~73-160: two boxes along it)
# (x 0.7 since the cast-shadow ambient went 0.35 -> 0.15 (gles_host kOvShadowAmbient): the interior sits in the roof's shadow, so 0.3 x 0.35
# ~ 0.7 x 0.15 keeps the darkness the owner approved - "make sure it doesnt get too dark from darking all other shadows")
# (1.0 since the brightness 1.0 -> 0.7 (TRACK_TONE): 0.7 / 0.7 - the tunnel as approved)
# (0.4 since 2026-12-12 - owner: "It has to be your box causing an issue. Only the very end of the tunnel shows a shadow. The rest looks lit":
# the roof's cast shadow reaches only the tunnel's end, so its darkness was the zone's alone - the 0.7 / 1.0 / 1.8 "compensations" for the
# darker cast shadows (2026-12-10 / 11) brightened it. The approved 0.3 at brightness 1.0 ~ 0.43 at today's 0.7 (TRACK_TONE); 0.4, a
# little darker, as the owner wants darker shade overall)
# (retired 2026-12-13 - the GI volume lights the tunnel now, analysis/pc_gi.md; owner: "the lighting wasnt actually correct on the ocean view
# tunnel either")
# TRACK_ZONES['seasidehill2'] = [(55, -85, 178, 128, -50, 285, 0.4, 1.0),
#                                (70, -85, 280, 139, -50, 326, 0.4, 1.0)]
# (Burning Rangers' hallway boxes, 2026-12-09 for build 181524 only - owner: "simply lowering brightness in the corridors wont fix it
# ... on pc its more like these areas are shrouded in shadow": the placed objects' probes capped at the PC ambient instead
# (gles_host kBrObjFillCap) and the PC's exposure key (TONEMAP_PC_KEY))


def fixed_object_origins(track):
    """The world positions of the track's placed entities (PC scene; translation only, origin 0 left out): the runtime's
    lamps light an object drawn at one of them from each vertex, not from its origin (owner, 2026-11-13: Samba Studios'
    lap-1 cameos unlit - capture 3583: the red / blue stage lamps chosen, but measured from the 0.3-scale models' feet,
    ~9-10 units from lamps of range 10; karts and racers, never placed in the scene, keep the origin: the 2026-11-10
    faceting). The PC placement matches the game's gWorld exactly (-472.8925 -28.1094 462.5989)."""
    if not os.path.isdir(PC):
        return []
    try:
        res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    except (OSError, KeyError, ValueError):
        return []
    import lightbake
    out = set()
    for r in res:
        if r.type == lightbake.ENTITY_INSTANCE_TYPE and len(r.payload) >= 0x140:
            p = struct.unpack_from('<3f', r.payload, 0x130)  # matrix row 3 (lightbake.matrix: 0x100 + 16 x 3)
            if any(abs(x) > 1e-3 for x in p):
                out.add(p)
    return sorted(out)


# The bake's local light kept in full mode (owner, 2026-11-14: Graveyard Gig's orange windows and green poison water gone,
# Dragon Canyon's cave pools gone, against PC clips Ly2YjFtllhE / 3V9UpjI3Wvs): where the Vita lightmap is brighter than its
# sunlit level (sky light + flat-ground sun) the excess - baked lamp pools, lit windows, glowing water - is added to the
# full-mode light, x this. The run-time sun / sky and the PC lamps (faint in our units) do not give it. Tone file 'LOC1'.
# Starlight Carnival and NiGHTS (approved as they are) left out.
BAKE_LOCAL_LIGHT = {t: 1.0 for t in ('houseofthedead', 'panzerdragoon', 'billyhatcher', 'burningrangers', 'skiesofarcadia',
                                     'allstarfinale', 'classic_a', 'classic_c', 'goldenaxe', 'jetsetradio')}
BAKE_LOCAL_LIGHT['houseofthedead'] = 0.5
# (off on Dragon Canyon with the PC environment - 2026-12-13, the PC-track audit (analysis/dc_vs_pc_tracks.md): its ground is PC geometry
# without a lightmap, so there is no baked excess to add; retired as the checklist's lightmap-era stopgaps)
BAKE_LOCAL_LIGHT.pop('panzerdragoon', None)
BAKE_LOCAL_LIGHT.pop('classic_b', None)  # (the PC track: no Vita lightmap)
# Roulette Road (owner, 2026-11-17: "lights too bright / exposed ... the white levels seem too high", keep the bright casino
# feel; captures 7121 / 7312: the road 1.6-2.7 in the scene against a sky light 0.32 0.18 0.12 and a weak sun - the baked
# casino lights carry it; through the curve, bloom and grading the floor reads flat white): the bake's local light x0.6.
BAKE_LOCAL_LIGHT['classic_a'] = 0.6
BAKE_LOCAL_LIGHT.pop('classic_a')  # (2026-12-19: the PC track - its Vita bake gone; Casino Highway PC environment)
# The lamps past the highlight shoulder without the bake's local light (owner, 2026-11-16: "do Starlight and NiGHTS too" - their
# warm lamps cut to 30 % above a low blue sunlit level, Starlight lit 0.18 0.18 0.77). Tone file 'LPB1'.
LAMP_BYPASS = {'starlightcarnival', 'nights'}
# The sky light x the Vita bake's openness (owner, 2026-11-24, Samba Studios: the PC's ambient comes from probes - bright in the
# open, near black under its studios' roofs; analysis/samba_lighting.md): the bake's level over its open-shade level, capped
AMBIENT_OPENNESS = {'samba': 1.0}
# (Samba Studios was on it for one build, 2026-11-16: in daylight the lamps past the shoulder swamped the sun in the
# shadow fraction - owner: "reenable shadows", capture 9389. Its indoor zones roll their lamps off anyway, gles_host)  # (owner, 2026-11-15: the sewer tunnel's green "too intense" at 1.0)


def track_tone_file(track):
    t = TRACK_TONE.get(track)
    zones = TRACK_ZONES.get(track, [])
    calm = SH_CALM.get(track, [])
    fixed = fixed_object_origins(track)
    if not t and not zones and not calm and not fixed and track not in AMBIENT_OPENNESS:
        return None
    t = tuple(t or ()) + (None,) * (5 - len(t or ()))
    out = b'TON1' + struct.pack('<5f', *[x or 0.0 for x in t[:5]])
    if zones:  # 'ZON1' + count + 8 floats each, as the runtime reads them (runtime/gles_host.cpp: up to 6): min x y z, bake
        # gain, max x y z, lamp gain (owner, 2026-11-12: written in the table's order before - min x y z, max x... - so every
        # box was garbled on device and the zones never applied; found by the magenta checker showing nothing)
        out += b'ZON1' + struct.pack('<I', len(zones)) + b''.join(
            struct.pack('<8f', z[0], z[1], z[2], z[6], z[3], z[4], z[5], z[7]) for z in zones)
    if calm:  # 'CLM1' + count + x y z radius each: the start-grid light boxes (SH_CALM) for the run-time kart sun too
        # (owner, 2026-11-13: the race start's balanced lighting, set up for Samba Studios, Ocean View and Dragon Canyon,
        # gone - SH_CALM still evens the baked probes there, but the kart sun term (2026-11-07) shades the karts from
        # one side again; runtime/gles_host.cpp kart_lights_update fades it out inside, as SH_CALM fades the probes)
        out += b'CLM1' + struct.pack('<I', len(calm)) + b''.join(struct.pack('<4f', *c[0], c[1]) for c in calm)
    if track in BAKE_LOCAL_LIGHT:  # 'LOC1' + float: the bake's local light kept in full mode (runtime g_track_local)
        out += b'LOC1' + struct.pack('<f', BAKE_LOCAL_LIGHT[track])
    if track in AMBIENT_OPENNESS:  # 'AOC1' + float: the sky light x the bake's openness (runtime g_track_aoc)
        out += b'AOC1' + struct.pack('<f', AMBIENT_OPENNESS[track])
    if track in LAMP_BYPASS:  # 'LPB1': the lamps past the shoulder (runtime g_track_lamp_bypass)
        out += b'LPB1'
    if fixed:  # 'FIX1' + count + x y z each: the placed entities (fixed_object_origins), lit per vertex at run time
        out += b'FIX1' + struct.pack('<I', len(fixed)) + b''.join(struct.pack('<3f', *p) for p in fixed)
    return out


# Floor lights (owner, 2026-11-12: Samba Studios' theatre carpet "supposed to be lined with floor lights like a movie
# theater", PC reference): PC-only geometry - a segment of the PC's track model (material tracksidelight_blinnunlit, 2899
# triangles in the gorilla theatre) that the Vita cut (it ships the texture, no geometry uses it). Only the glowing light
# boxes are drawn (the self-lit texture, added; the rail itself is the Vita's), by runtime/gl_ssao.cpp after the opaque
# scene: 'FLT1' + vertex count + index count + texture w + h + gain, vertices (x y z u v floats), u16 indices, RGBA8 texture.
FLOORLIGHT_DIR = 'data/hd/saartplus/floorlights/'
# (gain 0.6 -> 1.2: owner, 2026-11-13, "the theaters screens floor lights are also not bright enough")
# (off for part of 2026-12-18 on the assumption that the PC track bake's own segment glows - it does not: its PC material
# tracksidelight_blinnunlit is blinnunlit_dnse with a gEmissionTexture, converted through the fallback blinn_dns (no emission slot), so the
# boxes drew unlit; owner: "floor lamps are definitely lit on pc". Back: the PC segment's light boxes with the PC _self texture, as before)
FLOORLIGHTS = {'samba': (b'samba_scenes_samba_track.mb_se_entity_root_tr', 'tracksidelight', b'tracksidelight_self', 1.2)}


def track_floorlights_file(track):
    spec = FLOORLIGHTS.get(track)
    if not spec or not os.path.isdir(PC):
        return None
    import lightbake
    import pc_model
    model_key, mat_key, tex_key, gain = spec
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                       vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    mats = {r.name_hash: r for r in pc if r.type == vc.MATERIAL_TYPE}
    m = next(r for r in pc if r.type == vc.MODEL_TYPE and model_key in r.payload)
    rows = (lightbake.placements(pc).get(m.name_hash) or [lightbake.IDENTITY])[0]
    v = pc_model.pc_to_vita(m)
    ml = lightbake.model_materials(v, mats)
    verts, idx = [], []
    for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs) in lightbake.segments(v):
        mat = ml[mi] if mi is not None and mi < len(ml) else None
        if mat is None or mat_key not in lightbake.material_name(mat):
            continue
        pe = next(e for e in els if e[4] == 0 and e[5] == 0)
        ue = next(e for e in els if e[4] == 3 and e[5] == 0)
        tris = set()
        for a, n in runs:  # the sector runs overlap: every triangle once
            for t in range(first + a, first + a + n - 2, 3):
                ids = tuple(struct.unpack_from('<H', gpu, ioff + 2 * (t + k))[0] + basev for k in range(3))
                if max(ids) < count:
                    tris.add(ids)
        off = len(verts)
        for i in range(count):
            o = base + i * stride
            wp = lightbake.transform(rows, struct.unpack_from('<3f', src, o + pe[1]))
            verts.append(tuple(wp) + (lightbake._half(src, o + ue[1]), lightbake._half(src, o + ue[1] + 2)))
        for t in sorted(tris):
            idx += [off + i for i in t]
    if not idx or len(verts) > 65535:
        return None
    t = next(r for r in pc if r.type == vc.TEXTURE_TYPE and tex_key in r.payload)
    g = t.gpu
    h = struct.unpack_from('<31I', g, 4)
    w, hh, fourcc = h[3], h[2], g[84:88]
    rgba = bytes(vc.decode_dxt(g[128:], w, hh, {b'DXT1': 0x85, b'DXT5': 0x87}[fourcc]))
    return (b'FLT1' + struct.pack('<4If', len(verts), len(idx), w, hh, gain) +
            b''.join(struct.pack('<5f', *x) for x in verts) + struct.pack('<%dH' % len(idx), *idx) + rgba)


# A negative value is a gain instead of a cap: the texture painted brighter, into the HDR range (bloom, HDR scene lift).
# 1000 / 2000 / 3000: flags - white (colour x and + to their luminance), round (the object's axes made equal), both.
# Textures whose near-black is crushed to black for their override (the replacement texture built from the track's own, keyed as the
# original): Samba Studios' space stars (owner, 2026-12-18: the x40 star glow "lifted the blacks and now they look blue" - the space behind
# the stars is 2 / 255 blue, x 0.05 x 40 then the exposure: the stars only, the space black)
# (24 -> 200 by luminance - owner, same day: "back wall even worse now. make it so only some stars shine through ... very few making it through":
# the 99.9th percentile is 81 / 255 - only the brightest stars pass 200)
TEXTURE_CRUSH = {'classic_a': {'skyglobeangle_diff': 45}}  # (Samba's star wall: dropped 2026-12-18 with its gain; + Casino Highway's city ring 2026-12-20)
TEXTURE_OVERRIDES = {  # (Shinobi's Fuji / distant land caps of 3 out 2026-12-21: the PC's season sets bring their own, track_pc_shine)
                     # (Samba Studios' space backdrop stars x40 - tried 2026-12-18, dropped the same day: owner, "ditch the Starwall idea")
                     # (Samba Studios' Vita-era HDR paints - hanging stars x8, planets x4, spotlight_self / scanlines_b white x1000 -
                     # removed 2026-12-18, owner: "remove all of that in favor of pc implementations")
                     # Burning Rangers' ceiling strip lights (owner, 2026-12-01: on PC (clip 9Ywo80RxT9g 0:09) "they look like LEDs",
                     # ours "a bright flat texture"; capture 2430 / 2635: the strips' core plateaus at 209 209 115, the PC's white with
                     # an orange glow): the 128 x 16 strip texture (key 0e783eb5, drawn x 2 1.5 1 + 0.55 0.42 0.08; not in the Vita
                     # track scene, so given by its shipped key) x 3 - past white at the core, the bloom gives the glow
                     # (the PC environment's own light textures: gles_host patch_emissive_gain_fs, by shader, not per texture)
                     'burningrangers': {0x0e783eb5: -3.0},
                     # Casino Highway's starfield sky x 0.5 (owner, 2026-12-20: "Our sky is a vivid purple while on pc its closer to black" -
                     # PC 106110 the sky 18 7 38, ours 22 12 48 at a tap (lighter still live, owner: "the entire skybox is just too bright";
                     # NO HAZE ruled out); the sky material identical on both (casinopark_starfield, x 0.7 0.7 1.2, the PC's textures):
                     # its draw's three textures, by their shipped keys)
                     # (x 0.25 - owner, same day, at x 0.5: "a little darker now but not enough")
                     # + the city ring below (skyglobeangle_diff, key 200babd4, emissive x 2 - owner: "Same with the city below ... needs darkening
                     # and maybe have the city light hit hdr brights"): its dark body crushed (TEXTURE_CRUSH 45: the texture's median 23, 75th
                     # percentile 61 - the windows / signs from ~127 up) and x 1.5 so the lights land in HDR for the bloom
                     'classic_a': {0x4ed62226: -0.25, 0x9f4741fc: -0.25, 0x523b46b6: -0.25, 0xb80fd477: -0.25, 'skyglobeangle_diff': -0.8}}  # (city x 0.8, was 1.5 - owner: "city lights too bright")


# {track: {spring texture: (summer PC texture or None, autumn PC texture or None)}} (track_overrides_file; Shinobi's season
# model sets on the PC: Fuji without its spring snow cap, the autumn distant land and bamboo forest)
SEASON_TEXTURES = {'shinobi': {'springleaves_diff': ('summerleaves_diff', 'autumnleaves_diff')}}  # (the falling petals; Fuji, the distant land and
# the bamboo out 2026-12-21: each PC season set has its own)


# {track: {spring texture: (summer colour, autumn colour)}} as multipliers of the draw's gColourMul (before the cap): the PC
# season materials' colours over the spring one's - Fuji: mountfuji_spring 9 7 7, _summer 7.5 9 10, _autumn 8 5 4.5 (the
# snow cap stays: every PC Fuji texture has it; owner, 2026-11-19: "fuji stays snowy on all seasons"). OVR1 'OSC1' block.
SEASON_COLOURS = {}  # (Shinobi's Fuji colours out 2026-12-21: in the PC's season materials)


def track_overrides_file(track):
    want = TEXTURE_OVERRIDES.get(track, {})
    if not want and track not in SEASONS:
        return None
    import lightbake
    vit = {r.name_hash: r for r in lightbake.scene(track) if r.type == vc.TEXTURE_TYPE}
    pc = {r.name_hash: r for r in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                                                vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
          if r.type == vc.TEXTURE_TYPE}

    def name(r):
        m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(r.payload))
        return m.group(1).decode() if m else ''
    texs, entries = [], []
    for h, r in vit.items():
        cap = want.get(name(r))
        if cap is None:
            continue
        k = final_key(track, r)
        if not k:
            continue
        idx = -1
        p = pc.get(h)
        if p is not None and p.gpu[:4] == b'DDS ' and p.gpu[84:88] in (b'DXT1', b'DXT5'):
            d = p.gpu
            hh, w = struct.unpack_from('<2I', d, 12)
            mips = max(1, struct.unpack_from('<I', d, 28)[0])
            bs = 16 if d[84:88] == b'DXT5' else 8
            n = sum(((max(w >> m, 1) + 3) // 4) * ((max(hh >> m, 1) + 3) // 4) * bs for m in range(mips))
            if 128 + n <= len(d):
                texs.append(struct.pack('<5I', w, hh, mips, 3 if bs == 16 else 2, n) + d[128:128 + n])
                idx = len(texs) - 1
        thr = TEXTURE_CRUSH.get(track, {}).get(name(r))
        if thr is not None:  # the texture's near-black crushed to black, the rest stretched back to full range (DXT1, mips)
            if idx >= 0:  # (from the PC copy the override already replaces it with)
                d = p.gpu
                th, tw = struct.unpack_from('<2I', d, 12)
                rgba = bytearray(vc.decode_dxt(d[128:], tw, th, 0x85 if d[84:88] == b'DXT1' else 0x87))
            else:
                b = struct.unpack_from('<16I', r.payload)
                tw, th = b[3], b[4]
                rgba = bytearray(vc.decode_dxt(r.gpu, tw, th, 0x85))
            for i in range(0, len(rgba), 4):  # by luminance: a pixel under thr black, above it its colour scaled by how far past thr
                l = 0.3 * rgba[i] + 0.59 * rgba[i + 1] + 0.11 * rgba[i + 2]
                f_ = 0.0 if l <= thr else (l - thr) / (255.0 - thr) * 255.0 / l
                for c in range(3):
                    rgba[i + c] = min(255, int(rgba[i + c] * f_ + 0.5))
            levels, lw, lh, lvl = [], tw, th, bytes(rgba)
            while True:
                rgb = bytearray(lw * lh * 3)
                rgb[0::3], rgb[1::3], rgb[2::3] = lvl[0::4], lvl[1::4], lvl[2::4]
                levels.append(dxt1_encode(bytes(rgb), max(lw, 4), max(lh, 4)) if lw >= 4 and lh >= 4 else None)
                if lw <= 4 or lh <= 4:
                    break
                nw, nh = lw // 2, lh // 2
                nxt = bytearray(nw * nh * 4)
                for y in range(nh):
                    r0, r1 = (2 * y) * lw * 4, (2 * y + 1) * lw * 4
                    for x in range(nw):
                        o0, o1 = r0 + 8 * x, r1 + 8 * x
                        for c in range(3):  # (the brightest of the four: the stars keep shining in the distance)
                            nxt[(y * nw + x) * 4 + c] = max(lvl[o0 + c], lvl[o0 + 4 + c], lvl[o1 + c], lvl[o1 + 4 + c])
                lw, lh, lvl = nw, nh, bytes(nxt)
            data = b''.join(l for l in levels if l)
            t_ = struct.pack('<5I', tw, th, len([l for l in levels if l]), 2, len(data)) + data
            if idx >= 0:
                texs[idx] = t_
            else:
                texs.append(t_)
                idx = len(texs) - 1
            print('override %s %s: near-black (< %d) crushed, %d levels' % (track, name(r), thr, len([l for l in levels if l])))
        entries.append((k, idx, cap))
        print('override %s %s: key %08x, PC texture %s, gColourMul cap %s' % (track, name(r), k, idx, cap))
    for k, cap in want.items():  # (an int: the texture's shipped key, for textures outside the Vita track scene)
        if isinstance(k, int):
            entries.append((k, -1, cap))
            print('override %s key %08x: gColourMul cap %s' % (track, k, cap))
    if track in SEASONS:  # the season skies, keyed to the spring sky (cap 10000 x season)
        sky = next((r for r in vit.values() if name(r) == SEASONS[track]['sky'][0]), None)
        k = final_key(track, sky) if sky is not None else None
        for sea, rec in season_sky_textures(track) if k else []:
            texs.append(rec)
            entries.append((k, len(texs) - 1, 10000.0 * sea))
            print('override %s season %d sky: key %08x, texture %d' % (track, sea, k, len(texs) - 1))
    # the PC's other season textures (owner, 2026-11-19, seasons phase 2: the PC's Summer / AutumnModels sets use the same leaf
    # textures - their autumn maples are other trees, not a texture - but these swap): keyed to the spring texture, cap 10000 x season
    for spring, by_season in SEASON_TEXTURES.get(track, {}).items():
        r = next((x for x in vit.values() if name(x) == spring), None)
        k = final_key(track, r) if r is not None else None
        if not k:
            print('*** season texture %s: spring texture not found' % spring)
            continue
        for sea, pcname in enumerate(by_season, 1):
            if not pcname:
                continue
            d = next((x.gpu for x in pc.values() if name(x) == pcname and x.gpu[:4] == b'DDS '), None)
            if d is None or d[84:88] not in (b'DXT1', b'DXT5'):
                print('*** season texture %s: PC %s not found / not DXT' % (spring, pcname))
                continue
            hh, w = struct.unpack_from('<2I', d, 12)
            mips = max(1, struct.unpack_from('<I', d, 28)[0])
            bs = 16 if d[84:88] == b'DXT5' else 8
            n = sum(((max(w >> m, 1) + 3) // 4) * ((max(hh >> m, 1) + 3) // 4) * bs for m in range(mips))
            if 128 + n > len(d):
                continue
            texs.append(struct.pack('<5I', w, hh, mips, 3 if bs == 16 else 2, n) + d[128:128 + n])
            entries.append((k, len(texs) - 1, 10000.0 * sea))
            print('override %s season %d %s -> %s: key %08x, texture %d' % (track, sea, spring, pcname, k, len(texs) - 1))
    cols = []
    for spring, by_season in SEASON_COLOURS.get(track, {}).items():
        r = next((x for x in vit.values() if name(x) == spring), None)
        k = final_key(track, r) if r is not None else None
        if not k:
            print('*** season colour %s: spring texture not found' % spring)
            continue
        for sea, c in enumerate(by_season, 1):
            cols.append(struct.pack('<II3f', k, sea, *c))
            print('override %s season %d colour %s: key %08x, x %.2f %.2f %.2f' % (track, sea, spring, k, *c))
    if not entries:
        return None
    return (b'OVR1' + struct.pack('<I', len(texs)) + b''.join(texs) + struct.pack('<I', len(entries)) +
            b''.join(struct.pack('<Iif', k, i, c) for k, i, c in entries) +
            (b'OSC1' + struct.pack('<I', len(cols)) + b''.join(cols) if cols else b''))


def track_normals_file(track):
    if NORMAL_PC_TRACKS is None or track in NORMAL_PC_TRACKS:
        try:
            d = track_normals_pc(track)
            if d:
                return d
        except (OSError, KeyError, ValueError) as e:
            print('normal maps (PC) %s: %s, Vita pairs kept' % (track, e))
    try:
        import lightbake
        res = lightbake.scene(track)
    except (OSError, KeyError, ValueError):
        return None
    tex = {r.name_hash: r for r in res if r.type == vc.TEXTURE_TYPE}

    def name(r):
        m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(r.payload))
        return m.group(1).decode() if m else ''
    keys = {}

    def key(h):
        if h not in keys:
            keys[h] = final_key(track, tex[h])  # (as shipped: the PC / mobile copy where swapped)
        return keys[h]
    pairs = {}
    for r in res:
        if r.type != vc.MATERIAL_TYPE:
            continue
        hs = [struct.unpack_from('<I', r.payload, o)[0] for o, i in r.fixups if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE]
        hs = [h for h in hs if h in tex]
        diffs = [h for h in hs if '_diff' in name(tex[h])]
        norms = [h for h in hs if '_norm' in name(tex[h])]
        if len(norms) != 1 or not diffs:
            continue
        nk = key(norms[0])
        for d in diffs:
            dk = key(d)
            if dk is not None and nk is not None:
                pairs[dk] = nk
    if not pairs:
        return None
    return b'NRM1' + struct.pack('<I', len(pairs)) + b''.join(struct.pack('<2I', a, b) for a, b in sorted(pairs.items()))


def track_sunlit_file(track):
    if (SUNLIT_TRACKS is not None and track not in SUNLIT_TRACKS) or track in SUNLIT_OFF:
        return None
    if track in SUNLIT_FLAT:
        sky, sun = SUNLIT_FLAT[track]
        if track in LIGHT_DESAT:
            sky, sun = tuple(desat(sky, LIGHT_DESAT[track])), tuple(desat(sun, LIGHT_DESAT[track]))
        lights = pc_point_lights(track, list(sun))
        head = struct.pack('<I6f2f', 1, *(sky + sun), 1.0, 0.0)
        return sunlit_block(head, lights) + seasons_block(track)
    pcl = pc_lights_summary(track)
    if pcl is None:
        return None
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    texels = []
    for r in vc.read_scene(s[0], s[1]):
        if r.type != vc.TEXTURE_TYPE or b'_LightMap_' not in r.payload:
            continue
        a = vc.convert_texture(r)
        name = a.payload.rstrip(b'\0').rsplit(b'\0', 1)[-1]
        if not re.search(rb'_LightMap_\d+$', name):
            continue
        w = 1 << int(math.log2(math.isqrt(len(a.gpu))))
        while w * w > len(a.gpu):
            w //= 2
        px = vc.decode_dxt(a.gpu[:w * w], w, w, 0x87)
        texels += [(max(px[i:i + 3]), px[i], px[i + 1], px[i + 2]) for i in range(0, len(px), 12)
                   if not (px[i] == px[i + 1] == px[i + 2] == 24)]
    if not texels:
        return None
    texels.sort()
    n = len(texels)
    band = lambda a, b: [sum(t[k] for t in texels[int(a * n):int(b * n)]) / (int(b * n) - int(a * n)) / 255.0 for k in (1, 2, 3)]
    lum = lambda c: 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    sky, lit = band(0.4, 0.6), band(0.8, 0.95)
    sun_i, sun_c, lamp = pcl
    full = sun_i >= 4.0 and sun_c[0] >= sun_c[2] and lum(lit) - lum(sky) >= 0.25 and track not in SUNLIT_HYBRID
    if track in SUNLIT_PC_SUN:
        full = True
        sun = [SUNLIT_PC_SUN[track] * c for c in sun_c]
        sky = [max(0.05, l - c) for l, c in zip(lit, sun)]
    elif full:
        sun = [max(0.05, l - a) for l, a in zip(lit, sky)]
    if track in LIGHT_DESAT:
        sky, sun = desat(sky, LIGHT_DESAT[track]), (desat(sun, LIGHT_DESAT[track]) if full else sun)
    if full and track in PC_SUN_COLOUR:
        # the PC sun's own colour (its directional light, display terms: ^(1 / 2.2)) at the strength measured above - owner, 2026-12-14, Dragon
        # Canyon: "a range of brown - orange - pink", the PC "a very consistent sandy brown"; the sun here came from the Vita lightmap's bright
        # band (0.595 0.519 0.194 - 1 : 0.87 : 0.33), the PC's 0.933 0.80 0.635 x 5.5 (1 : 0.86 : 0.68)
        pcol = [c ** (1 / 2.2) for c in sun_c]
        k = lum(sun) / max(lum(pcol), 1e-4)
        sun = [c * k for c in pcol]
    if full and track in PC_SUN_FROM_INTENSITY:
        # the sun's strength from the PC's own intensity, not the Vita lightmap's bright band (owner, 2026-12-19, Temple Trouble: "the entire
        # track seems to not be getting a strong enough sun"; its band gave 0.40 for the PC's 5.0 - 0.080 a unit). Dragon Canyon (0.786 / 5.5)
        # and Shibuya (0.560 / 4.0), approved, sit at 0.142 a unit of PC intensity: that ratio, in the sun's colour above
        k = (PC_SUN_PER_INTENSITY * sun_i) / max(lum(sun), 1e-4)
        sun = [c * k for c in sun]
    if full and track in PC_SKY_GI:
        # the sky light's hue from the PC's own ambient - the GI volume's open-air level (its lit points' flat term at the 75th percentile, as
        # the runtime's '[gi] open-air level'; one colour for the track, not the volume's per-place tint), display terms, at the strength
        # above. Owner, 2026-12-14: "it all has a sort of pinkish hue"; recording 23-45-15 vs PC 21400: the shade's blue / red 1.17-1.27 vs
        # the PC's 0.84-0.96 - this sky came from the Vita lightmap (0.239 0.216 0.317, blue / red 1.33)
        import sh_grid
        gr = next((r for r in vita_sources(track) if r.type == 0x08178833), None)
        if gr is not None:
            g = sh_grid.GiVolume(bytes(gr.payload))
            pts = sorted((0.3 * q[3] + 0.59 * q[7] + 0.11 * q[11], q) for q in g.samples if 0.3 * q[3] + 0.59 * q[7] + 0.11 * q[11] > 0.01)
            if pts:
                q = pts[len(pts) * 3 // 4][1]
                gcol = [max(q[3 + 4 * c], 0.02) ** (1 / 2.2) for c in range(3)]
                k = lum(sky) / max(lum(gcol), 1e-4)
                sky = [c * k for c in gcol]
    if full and track in PC_LIGHT_CAL:
        # (the strength measured against the PC footage - owner, 2026-12-14, "the sun doesnt feel as intense as the pc footage", recording
        # 23-45-15 at 2 s against PC frame 21400 (the start straight, same view): sunlit road 0.48 0.33 0.22 vs the PC's 0.73-0.78 0.53-0.58
        # 0.35-0.39 (x 1.55), the shaded wall 0.118 vs 0.241 (x 2.0); hue already the PC's. analysis/pc_gi.md step 3)
        ks, kn = PC_LIGHT_CAL[track]
        sky, sun = [c * ks for c in sky], [c * kn for c in sun]
    if full:
        lights = pc_point_lights(track, sun)  # (the lamps scaled by the PC sun as measured, before SUN_TO_AMBIENT)
        if track in SUN_TO_AMBIENT:
            f = SUN_TO_AMBIENT[track]
            sky, sun = [a + f * b for a, b in zip(sky, sun)], [(1.0 - f) * b for b in sun]
        head = struct.pack('<I6f2f', 1, *(sky + sun), 1.0, 0.0)
    else:
        su = sun_i * lum(sun_c)
        share = min(0.7, max(0.15, su / max(1e-3, su + lamp)))
        lights = []
        head = struct.pack('<I6f2f', 2, *(sky + [0.0, 0.0, 0.0]), share / 0.7, share)
    return sunlit_block(head, lights) + seasons_block(track)


# The PC scene's point and spot lights (owner, 2026-10-31: the boost pads' glow on the walls of dark sections was baked
# into the Vita lightmaps, gone with the run-time sun). SeDefinitionLightNode, PC layout (Seaside Hill's 18 lights):
# word 88 low bits = kind (0 ambient, 1 directional (+0x80: the shadow caster), 2 point, 3 spot), world position =
# words 76-78 (the world matrix's last row, as the instances), intensity 89, range 91, colour 92-94, falloff exponent 99
# (1 or 2). Seaside Hill: its 7 magenta lights (1, 0.05, 0.98) are each 1.4-8.8 units from a boost pad (7 of its 34
# pads: those in dark places); the others tint the water caves (cyan / green / blue) and two warm spots (lit as point
# lights here: their cone direction is not checked). Intensity in our units: x (our flat-ground sun / the PC sun), by
# luminance, so a light keeps its strength relative to the sun. -> (x, y, z, range, r, g, b, exponent) each.
# Lamp tweaks (owner, 2026-11-13: the space set's sauce should glow from the lights under it, brighter and slightly more
# yellow): per track, (box, max range, colour test, gain, yellow shift) - matching lamps x gain, green raised toward red by
# the shift (orange -> amber). Applied to both the PC lamp list (sunlit) and the run-time lights (lights) - the same lamps.
# (Samba Studios' Vita-era lamp tweaks - the space set's sauce lamps x4 yellow, the rock lamps yellow - removed 2026-12-18, owner:
# the PC's implementations; were:
# LAMP_TWEAKS = {'samba': [((-100, -80, 250, 700, 600, 900), 12.0,
#                           lambda c: c[0] > 0 and 0.6 <= c[1] / c[0] <= 0.85 and c[2] / c[0] <= 0.45, 4.0, 0.95),  # (x4, yellow: owner, 2026-11-13)
#                          # the small orange lamps on the rocks under the sauce (range 7, 0.52 0.28 0.18; owner: 'some rocks
#                          # under the moon water still orange') - yellow, strength kept
#                          ((-100, -80, 250, 700, 600, 900), 8.0,
#                           lambda c: c[0] > 0 and 0.4 <= c[1] / c[0] < 0.6 and c[2] / c[0] <= 0.45, 1.0, 0.95),
#                          # the lap-1 cameo stage's red / blue lamps (#219-229, range 10; owner, 2026-11-14, PC clip 0:23: the
#                          # cameos pale pink-lilac and bright, the stage floor bright purple - ours the same hue, far darker:
#                          # capture 8250 light@3 0.46,0.06,0.71 against ~0.3-0.55 ambient); saturated colours only (the
#                          # stage's white lamps #216-218 kept), no shift (0: green kept)
#                          ((-486, -32, 444, -462, -18, 490), 10.0,
#                           lambda c: max(c) > 0 and min(c) / max(c) < 0.4, 3.0, 0.0)]}
LAMP_TWEAKS = {}


# Lamp colour desaturation per track (LIGHT_DESAT for the lamps). Galactic Parade (owner, 2026-11-17: start room "still
# really blue" with the sky and racer light desaturated - capture 2324: racer ambient 0.84 0.85 1.28, yet the kart's white
# trim blue): the room is lit by cyan lamps (0.03 0.12 0.15, 79 of the track's 127; 32 red, 13 blue). Graveyard Gig's warm
# lamps stay as they are.
LAMP_DESAT = {'starlightcarnival': 0.5}


# Lamps of a game mode's boost pads (owner, 2026-11-19: Seasonal Shrines' purple spot - "only a boost pad there in Boost Race /
# Boost Challenge"): the PC's magenta lamp at (182 -123 -584) lights a pad of that mode's data; group 255 = lit only while a
# Boost Challenge game type runs (runtime/overrides.cpp switch_group_on, boost_mode). {track: [(box, colour test)]}
BOOST_ONLY_LAMPS = {'shinobi': [((179, -126, -587, 185, -120, -581),
                                 lambda c: c[0] > 0 and c[2] > 0.5 * c[0] and c[1] < 0.3 * max(c[0], c[2]))]}
BOOST_GROUP = 255


def lamp_group(track, pos, col, group):
    for box, test in BOOST_ONLY_LAMPS.get(track, ()):
        if all(box[a] <= pos[a] <= box[a + 3] for a in range(3)) and test(col):
            return BOOST_GROUP
    return group


def lamp_tweak(track, pos, rng, col):
    for box, max_rng, test, gain, shift in LAMP_TWEAKS.get(track, ()):
        if box[0] <= pos[0] <= box[3] and box[1] <= pos[1] <= box[4] and box[2] <= pos[2] <= box[5] and rng <= max_rng and test(col):
            r, g, b = col
            g = max(g, r * shift)  # green raised to this share of red (amber 0.87, yellow 0.95)
            col = [r * gain, min(r, g) * gain, b * gain]
            break
    return desat(col, LAMP_DESAT[track]) if track in LAMP_DESAT else list(col)


# The PC's per-lap lamp sets (owner, 2026-12-04: Burning Rangers' LEDs "that should be blue also have the warm light from the
# starting leds", "the leds in the blue floor room"): the PC scene keeps its lamps in folders under Lighting / LapOneLighting_Blends
# / LapOneLighting (Fill_Lights, SideLights, EmergencyLightsLap_1), LapTwoLighting (SideLightsLap2, FillLightsLap2, ...),
# LapThreeLighting (EmergencyLights - 100 red / warm, SideLightsLap3, FillLightsLap3, ...); lamps directly under Lighting
# (SideLights_All_Laps, DockSideLights, ...) are on in every lap. No trigger names those folders, so switch_groups left all 651
# always on - three laps' lamps at once. Each lap set is tied to a folder the game switches in that lap only.
PC_LAP_LAMP_SETS = {'burningrangers': {'LapOneLighting': 'Sub_Lap_1', 'LapTwoLighting': 'Sub_Lap_2', 'LapThreeLighting': 'Sub_Lap_3'}}


# Seasonal Shrines' lamp sets (2026-12-22): <season>Lighting folders under lighting / <season>Lighting_Blends, one on at a time (the default set never);
# all four were shipped always on, several lamps at the same spot adding up. Groups 252 + season: runtime/overrides.cpp switch_group_on
SEASON_LAMP_FOLDERS = {'shinobi': {b'SpringLighting_Blends': 252, b'USEMESpringLighting_Blends': 252, b'SummerLighting_Blends': 253,
                                   b'AutumnLighting_Blends': 254, b'DefaultLighting_Blends': None}}


def season_lamp_sets(res, track):
    """{id(light resource): group, None = never on} for the lamps under a SEASON_LAMP_FOLDERS folder."""
    want = SEASON_LAMP_FOLDERS.get(track)
    if not want:
        return {}
    import lightbake
    fr = {}
    for r in res:
        if r.type == lightbake.FOLDER_TYPE and len(r.payload) >= 24:
            m = re.match(rb'[A-Za-z0-9_]+', r.payload[0x160:]) if len(r.payload) > 0x160 else None
            fr[struct.unpack_from('<I', r.payload, 20)[0]] = (m.group(0) if m else b'', r)
    hashes, out = set(fr), {}
    for r in res:
        if r.type != vc.LIGHT_TYPE:
            continue
        cur, seen = lightbake._hashes_in(r.payload, hashes), set()
        while cur:
            hit = next((fr[h][0] for h in cur if fr[h][0] in want), None)
            if hit is not None:
                out[id(r)] = want[hit]
                break
            seen |= cur
            cur = set().union(*(lightbake._hashes_in(fr[h][1].payload, hashes) - {h} for h in cur)) - seen
    return out


def pc_lamp_lap_sets(res, track):
    """{id(light resource): switch table index + 1} for the lamps under a PC_LAP_LAMP_SETS folder (nearest such ancestor)."""
    sets = PC_LAP_LAMP_SETS.get(track)
    if not sets:
        return {}
    import lightbake
    folders, frs = {}, {}
    for r in res:
        if r.type == lightbake.FOLDER_TYPE and len(r.payload) >= 24:
            m = re.match(rb'[A-Za-z0-9_]+', r.payload[0x160:]) if len(r.payload) > 0x160 else None
            h = struct.unpack_from('<I', r.payload, 20)[0]
            folders[h], frs[h] = (m.group(0).decode() if m else ''), r
    hashes = set(folders)
    _, vf = lightbake.switch_groups(lightbake.scene(track))
    table = [h for h, _ in track_switch_table(track)]
    by_name = {vf[h][0]: i + 1 for i, h in enumerate(table) if h in vf}
    want = {n: by_name[t] for n, t in sets.items() if t in by_name}
    if len(want) != len(sets):
        print('*** %s lap lamp sets: switch folders missing (%s)' % (track, ', '.join(t for t in sets.values() if t not in by_name)))
    out = {}
    for r in res:
        if r.type != vc.LIGHT_TYPE:
            continue
        cur, seen = lightbake._hashes_in(r.payload, hashes), set()
        while cur:
            hit = next((want[folders[h]] for h in cur if folders[h] in want), None)
            if hit is not None:
                out[id(r)] = hit
                break
            seen |= cur
            cur = set().union(*(lightbake._hashes_in(frs[h].payload, hashes) - {h} for h in cur)) - seen
    return out


# PC lamps left out by colour (owner, 2026-12-05, Afterburner: "lighting pool circles that are under boosts. Id like them removed as
# they look like fake lighting" - the 15 magenta lamps, 0.2 0.1 0.2 range 20, one under each pink boost pad)
PC_LAMPS_DROPPED = {}  # (afterburner's magenta pad lamps for one add-on, 2026-12-05 - owner: only the baked decal circles out, "if the pads give a true glow on the asphalt that can stay")


PC_LAMP_GAMMA = {'panzerdragoon'}
# the cool (teal) lamps x this on top (owner, 2026-12-16, DC: "you raised the teal light and it was at a good spot" - that raise, 2026-12-13, was
# with the lamps at the LOCAL LIGHTS setting's x 8; the PC-environment tracks fixed at x 1 on 2026-12-14 cut the cave's teal; warm lamps stay x 1)
PC_TEAL_GAIN = {}  # (DC 2.0 tried 2026-12-16, out again: the lamps now light the floor's own colour - gl_ssao lamp_pre_copy)
#  # (the display-space lamp strength - pc_point_lights)


PC_LAMP_K = {}  # {track: lamps = the PC's colour x intensity x this} (else from its sun, the last one read: Dream Valley has three)


# PC lighting folders left out of the lamps. Egg Hangar / Death Egg (owner, 2026-12-24: "fix the bright metal panels"): its lighting is in the scene twice - the live
# folder da6c50fd (moon 1.2; the shadows, tone, fog and GI volume hang on it) and a copy of 16 Sept 2012, 7fffe610 (moon 2.0; lights alone, 170 lamps to 106), which
# lit the road 8 x the live one, near white. By the live one the road is teal at the arc lamps, red at the curve, blue elsewhere, as the owner's clip. No other track has one.
PC_LAMP_FOLDERS_DROPPED = {'classic_c': 0x7fffe610}


def pc_folder_lamps(res, folder):
    """{id(light resource)} under a folder, at any depth."""
    import lightbake
    frs = {struct.unpack_from('<I', r.payload, 20)[0]: r for r in res if r.type == lightbake.FOLDER_TYPE and len(r.payload) >= 24}
    hashes, out = set(frs), set()
    if folder not in hashes:
        raise ValueError('PC lamp folder %08x is not in the scene' % folder)
    for r in res:
        if r.type != vc.LIGHT_TYPE:
            continue
        cur, seen = lightbake._hashes_in(r.payload, hashes), set()
        while cur and folder not in cur:
            seen |= cur
            cur = set().union(*(lightbake._hashes_in(frs[h].payload, hashes) - {h} for h in cur)) - seen
        if cur:
            out.add(id(r))
    return out


def pc_point_lights(track, sun_flat):
    if not os.path.isdir(PC):
        return []
    try:
        res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    except (OSError, KeyError, ValueError):
        return []
    lum = lambda c: 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    import lightbake
    tags, _ = lightbake.switch_groups(res)
    table = [h for h, _ in track_switch_table(track)]
    laps = pc_lamp_lap_sets(res, track)
    laps.update(season_lamp_sets(res, track))
    pts, k = [], None
    dropped = pc_folder_lamps(res, PC_LAMP_FOLDERS_DROPPED[track]) if track in PC_LAMP_FOLDERS_DROPPED else set()
    for r in res:
        if r.type != vc.LIGHT_TYPE or len(r.payload) < 400 or id(r) in dropped:
            continue
        w = struct.unpack_from('<100I', r.payload)
        f = struct.unpack_from('<100f', r.payload)
        kind = w[88] & 3
        if track in SEASON_LAMP_FOLDERS and laps.get(id(r), 252) != 252 and kind == 1:
            continue  # (the lamps' scale is the spring sun's, as sun_flat; the last sun read, autumn's, made every lamp x 1.45)
        if id(r) in laps and laps[id(r)] is None:
            continue
        if kind == 1 and w[88] & 0x80:
            k = lum(sun_flat) / max(1e-3, f[89] * lum(f[92:95]))
        elif kind in (2, 3) and f[91] > 0:
            if track in PC_LAMPS_DROPPED and PC_LAMPS_DROPPED[track]((f[92], f[93], f[94])):
                continue
            col = lamp_tweak(track, (f[76], f[77], f[78]), f[91], (f[92] * f[89], f[93] * f[89], f[94] * f[89]))
            grp = lamp_group(track, (f[76], f[77], f[78]), (f[92], f[93], f[94]),
                             table.index(tags[id(r)]) + 1 if tags.get(id(r)) in table else laps.get(id(r), 0))
            # spot cone (owner, 2026-12-03: Burning Rangers' white panels - its 407 spots, lit as points before, light the ceilings and
            # walls around them): the light's direction (matrix row 2, as the directional light's) and the cosine of half its outer
            # cone (words 96 / 97: 30 / 130 on the spots, 30 / 60 defaults on the points); -2 = no cone
            spot = (0.0, 0.0, 0.0, -2.0)
            if kind == 3:
                dx, dy, dz = f[72], f[73], f[74]
                dl = (dx * dx + dy * dy + dz * dz) ** 0.5
                if dl > 1e-4 and 0.0 < f[97] < 360.0:
                    spot = (dx / dl, dy / dl, dz / dl, math.cos(math.radians(f[97] / 2.0)))
            pts.append((f[76], f[77], f[78], f[91], col[0], col[1], col[2], f[99] or 1.0, grp, max(0.0, f[90])) + spot)
    k = PC_LAMP_K.get(track, k)
    if k is None:
        return []
    out = [p[:4] + tuple(c * k for c in p[4:7]) + p[7:] for p in pts]  # (9th value: the Lap_<n> folder, 10th the falloff
    # The PC lights linearly; our shaders in display (gamma) terms - a lamp at r x the flat-ground sun (linear) shows like r^(1/2.2) of it on
    # the PC's screen: x r^-0.545 (at most 4) where that is wanted (owner, 2026-12-13, Dragon Canyon: "the light in the cave needs to be
    # brighter. the teal light" - taps 3094-3282: the chamber walls 0.03-0.08 on screen, grey, against the PC's 0.09-0.19 teal (6:02); the
    # volume is neutral there, the teal is the crystal lamps', 0.37 x the sun linear -> x 1.72)
    if track in PC_LAMP_GAMMA:
        ls = max(1e-4, lum(sun_flat))
        # (the cool lamps only - the cave's teal crystals it was measured for; owner, 2026-12-14: "orange lighting thats still around",
        # "reminiscent of the vita lamps" - tap 2448: the lamp pass added +1.08 +0.32 +0.02 on the intro's castle; 101 of the 194 lamps are
        # warm, 1.2 - 3.5x here, several with 80 - 200 unit ranges over open canyon the PC shows sandy, no orange pools)
        def g(p):
            if p[6] <= p[4]:
                return p
            r = lum(p[4:7]) / ls
            f = min(4.0, r ** -0.545) if r > 1e-4 else 1.0
            f *= PC_TEAL_GAIN.get(track, 1.0)
            return p[:4] + tuple(c * f for c in p[4:7]) + p[7:]
        out = [g(p) for p in out]
    return out
    # start, sunlit_block)


# Shinobi's seasons (owner, 2026-11-17, from PC footage: clear on lap 1, cloudy on lap 2, sunset / cloudier on lap 3, the
# sun moving; the Vita / mobile cut them: one spring sky, sun and fog). From the PC scene: Spring / Summer / Autumn_Sun_Blend_01
# (light node rows: third row = the sun's direction, as the shadow code reads the game's; colour x intensity) - spring is the
# Vita's own; skies sky_summer_diff / sky_autumn_diff (1024x512 float). The runtime (gles_host.cpp season_fog) switches at
# the race's 2nd / 3rd cave exit. 'SEA1' in sunlit/<folder>.bin: 3 x (direction, colour / spring's); the skies as season
# overrides of the spring sky (OVR1 entries with cap 10000 x season), DXT1 of min(x, 1) (the spring sky is 8-bit too).
def _sea_col(c, i, base=((1.0, 0.992, 0.627), 4.5)):
    return tuple(c[0][k] * c[1] / (base[0][k] * base[1]) for k in range(3))


SEASONS = {'shinobi': {'dirs': [(0.808, -0.577, 0.117), (-0.625, -0.752, -0.208), (-0.723, -0.404, -0.56)],
                       'cols': [(1.0, 1.0, 1.0), _sea_col(((0.996, 0.922, 0.69), 5.0), 1), _sea_col(((0.973, 0.486, 0.137), 5.0), 2)],
                       'sky': ('sky_spring_diff', [None, 0x2001236d, 0xa17280b2]),
                       # (each PC sky material's colour over the spring one's as shipped - the season skies are drawn with the spring material,
                       # vita_convert COLOUR_SCALE: 10 10 12 -> 2.15 2.15 2.335; summer 10 10 10, autumn 10 8 8, ^(1 / 2.2))
                       'sky_mul': [None, (1.0, 1.0, 0.921), (1.0, 0.904, 0.832)],
                       # the cave exit's season triggers (exitCaveFogB_lap2_end_SummerFogging / C_lap3_end_Autumn: one point)
                       'exit': (424.8, -99.7, -297.0)}}


def seasons_block(track):
    t = SEASONS.get(track)
    if not t:
        return b''
    return (b'SEA1' + b''.join(struct.pack('<6f', *(t['dirs'][k] + t['cols'][k])) for k in range(3)) +
            struct.pack('<3f', *t['exit']))


def season_sky_textures(track):
    """[(season, texture record as OVR1: w, h, mips 1, layout 4 = RGBA half-float, bytes + data)] from the PC's float skies,
    as the HDR skies (PC_SKY_HDR / Vita F16): min(x, 1) ^ (1 / 2.2) + HDR_TAIL x max(0, x - 1). (Owner, 2026-11-18: the first DXT1 of
    min(x, 1) looked low-res and blocky, the summer colours off and the clouds flat - their bright tops cut at white.)"""
    t = SEASONS.get(track)
    if not t:
        return []
    pc = {r.name_hash: r for r in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                                                vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
          if r.type == vc.TEXTURE_TYPE}
    cache = os.path.join(ROOT, 'out', 'cache', 'season_sky')
    os.makedirs(cache, exist_ok=True)
    out = []
    tail = vc.HDR_TAIL
    for sea, h in enumerate(t['sky'][1]):
        if h is None:
            continue
        cp = os.path.join(cache, '%s_%08x_v7.bin' % (track, h))
        mul = t.get('sky_mul', [None] * 3)[sea] or (1.0, 1.0, 1.0)
        if not os.path.exists(cp):
            d = pc[h].gpu
            hh, w = struct.unpack_from('<2I', d, 12)
            if d[84:88] != b'q\0\0\0':
                raise ValueError('season sky %08x: not A16B16G16R16F' % h)
            vals = struct.unpack_from('<%de' % (w * hh * 4), d, 128)
            px = []
            for i in range(0, len(vals), 4):
                for c in range(3):
                    x = max(vals[i + c], 0.0)
                    # (gamma 2.2: the PC skies are linear - owner's reference video, lap 2: mid blue with white clouds;
                    # at gamma 1 the summer sky came out deep navy, as Graveyard Gig's PC sky before PC_SKY_HDR's 2.2)
                    px.append((min(x, 1.0) ** (1.0 / 2.2) + tail * max(0.0, x - 1.0)) * mul[c])
                px.append(1.0)
            data = struct.pack('<%de' % len(px), *px)
            open(cp, 'wb').write(struct.pack('<5I', w, hh, 1, 4, len(data)) + data)
        out.append((sea, open(cp, 'rb').read()))
    return out


def sunlit_block(head, lights):
    """SUN3 + head + the point lights (8 floats each), then 'GRP1' + one byte per light when any sits in a switched
    folder (track_switch_table index + 1; runtime/gles_host.cpp lights it only while that folder is on)."""
    out = b'SUN3' + head + struct.pack('<I', len(lights)) + b''.join(struct.pack('<8f', *l[:8]) for l in lights)
    if any(len(l) > 8 and l[8] for l in lights):
        out += b'GRP1' + bytes(int(l[8]) if len(l) > 8 else 0 for l in lights)
    # 'STA1' + one float per light: where its falloff starts (world units; the PC payload's f[90]). The PC's light pass
    # (out/pc_shaders/exe/00700720_ps.asm, gLight + 3) keeps a light at full strength out to that distance, then
    # pow(1 - (d - start) / (range - start), exponent); the runtime's PC FALLOFF switch uses it (owner, 2026-11-14).
    # Values seen: 0.5 on most lights (Samba Studios' stage lamps), up to 50 of a 60 range (classic_c).
    if lights:
        out += b'STA1' + struct.pack('<I', len(lights)) + b''.join(struct.pack('<f', l[9] if len(l) > 9 else 0.0) for l in lights)
    if any(len(l) > 13 and l[13] > -1.5 for l in lights):  # 'SPT1' + count + (direction xyz, cos of the half outer cone) per lamp
        out += b'SPT1' + struct.pack('<I', len(lights)) + b''.join(
            struct.pack('<4f', *(l[10:14] if len(l) > 13 else (0.0, 0.0, 0.0, -2.0))) for l in lights)
    return out


# Reflection cubes from the PC build (owner, 2026-10-31: the mirror ball "looks off"): the PC's ball is a metal shader
# reflecting a 256x256 cube of the ballroom (discoball_env, A8R8G8B8 .dds, six faces) through its per-pixel normal;
# the Vita / mobile ball reflects a flat lit-sphere picture. Exported as data/hd/saartplus/envcube/<folder>.bin:
# 'ENV1', u32 size, six faces +X -X +Y -Y +Z -Z, RGB; runtime/gles_host.cpp reflects it per pixel on the ball.
ENVCUBE_DIR = 'data/hd/saartplus/envcube/'
ENVCUBES = {'starlightcarnival': b'discoball_env'}


def track_envcube_file(track):
    key = ENVCUBES.get(track)
    if not key or not os.path.isdir(PC):
        return None
    cpu = vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track))
    gpu = vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track))
    for r in vc.read_scene(cpu, gpu):
        if r.type != vc.TEXTURE_TYPE or key not in r.payload or r.gpu[:4] != b'DDS ':
            continue
        h = struct.unpack_from('<31I', r.gpu, 4)
        size, bits, masks = h[3], h[21], h[22:26]
        if h[2] != size or bits != 32 or masks != (0xff0000, 0xff00, 0xff, 0xff000000) or h[27] & 0xfe00 != 0xfe00:
            raise SystemExit('%s envcube: unexpected .dds layout' % track)
        face = size * size * 4
        out = bytearray()
        for f in range(6):
            px = r.gpu[128 + f * face:128 + (f + 1) * face]
            rgb = bytearray(size * size * 3)
            rgb[0::3], rgb[1::3], rgb[2::3] = px[2::4], px[1::4], px[0::4]  # BGRA -> RGB
            out += rgb
        return b'ENV1' + struct.pack('<I', size) + bytes(out)
    return None


# The PC's track reflection cube for its metal shaders (owner, 2026-12-20, Galactic Parade: the start / tunnel floors black where PC 109587's
# metal panels shine blue - PC metalshader_alphaunlitmask_dnse (021af1e0 / 021af840): + cube(R) x gReflectionParams.xyz (a tint, 0.43 0.43
# 0.94 on floorpanel_a) x spec.z x gReflectionParams.w, x gColourMul; the HDR cube hdr_reflectioncubemap, RGBA16F 128, mean 0.15 0.44 0.69,
# max 12.9). data/hd/saartplus/pcrefl/<folder>.bin: 'PRC1', u32 size, 6 faces (+X -X +Y -Y +Z -Z) RGB8 = sqrt(value / 16) (runtime: c^2 x 16)
PCREFL_DIR = 'data/hd/saartplus/pcrefl/'
PCREFL_CUBES = {'starlightcarnival': b'hdr_reflectioncubemap'}


def track_pcrefl_file(track):
    key = PCREFL_CUBES.get(track)
    if not key or not os.path.isdir(PC):
        return None
    import array, math
    cpu = vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track))
    gpu = vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track))
    for r in vc.read_scene(cpu, gpu):
        if r.type != vc.TEXTURE_TYPE or key + b'.' not in r.payload or (r.gpu or b'')[:4] != b'DDS ' or r.gpu[84:88] != b'q\0\0\0':
            continue
        size = struct.unpack_from('<I', r.gpu, 12)[0]
        face = size * size * 8
        if len(r.gpu) < 128 + 6 * face:
            raise SystemExit('%s pcrefl: unexpected .dds size' % track)
        vals = array.array('e')
        vals.frombytes(r.gpu[128:128 + 6 * face])
        enc = bytes(min(255, int(round(math.sqrt(max(0.0, min(v, 16.0)) / 16.0) * 255.0))) for i, v in enumerate(vals) if i % 4 != 3)
        return b'PRC1' + struct.pack('<I', size) + enc
    return None


# Build stage timings (owner, 2026-10-25): mark(label) prints the time since the previous mark; summary at the end.
_MARKS = []


def mark(label):
    import time
    now = time.time()
    if _MARKS:
        dt = now - _MARKS[-1][1]
        print('[time] %-34s %6.1f s' % (label, dt), flush=True)
        _MARKS.append((label, now, dt))
    else:
        _MARKS.append((label, now, 0.0))


# Track furniture taken from the replaced mobile scene (owner, 2026-10-24): Dragon Canyon's water boost pads drew
# their scanline curtains (scanlines_b_diff, additive, colour x (0.1, 3, 50)) as huge solid cyan sheets by the water
# sections (captures 14168 / 14248), with texture, material and shader identical to mobile's. The pad groups line up
# with mobile's resource for resource (25 each, same types / names / sizes) except the entity (its GPU vertex data,
# 10320 vs 10280 bytes) and its 0x0a8f3129 companion (512 vs 528 bytes): those two take mobile's copies.
MOBILE_FURNITURE = (b'boostpadwater_entity.mb', b'boostpadland_entity.mb', b'boostpadlandx3_entity.mb',
                    b'boostpadair_entity.mb')
FURNITURE_TYPES = (0x031912ca, 0x0a8f3129)


# Layers (0x0efd30b1 nodes: named groups of a track scene - BoostPads, Temples, SpringLighting ...) end with the list
# of the variants they are active in; the mobile game turns on the layers tagged 0x172d7044. Shinobi's console data
# tags its BoostPads and WaterBoosts layers 0xfcb75edc instead (its seasons: Spring / Summer / Autumn layer sets), so
# every boost pad of the course stayed hidden (owner, 2026-10-29: World Tour event 15, a plain race on Shinobi; no pad
# draw at all in the captures, instances and pad resources byte-identical to mobile's). Those layers take the mobile
# track's own node (same name and fixups; only the variant list differs). Only Shinobi's pad layers differ this way.
MOBILE_LAYERS = {'shinobi': [b'BoostPads', b'WaterBoosts']}
LAYER_TYPE = 0x0efd30b1


def mobile_layers(res, track, report):
    import layout_learn
    names = MOBILE_LAYERS.get(track)
    if not names:
        return
    folder, stem = TRACK_REPLACES[track]
    mob = vc.read_scene(layout_learn.obb().read('data/hd/data/levels/%s/%s.etc.cpu.sao' % (folder, stem)), b'')
    def lname(r):
        m = re.search(rb'([A-Za-z][A-Za-z0-9_\-\.]{1,60})\0', r.payload)
        return m.group(1) if m else None
    by = {lname(r): r for r in mob if r.type == LAYER_TYPE}
    for k, r in enumerate(res):
        n = lname(r) if r.type == LAYER_TYPE else None
        if n in names and n in by and sorted(by[n].fixups) == sorted(r.fixups):
            m = by[n]
            res[k] = vc.Resource(m.type, m.version, m.header, bytes(m.payload), list(m.fixups), m.gpu)
            report['layers given the mobile variant list'] += 1


PC_OFF_FOLDER_TRACKS = {'samba', 'houseofthedead', 'nights', 'burningrangers'}  # (owner, 2026-11-12: "do the other tracks")


# Scene folders a trigger switches on / off during the race (Samba Studios' Lap_1-3, House of the Dead's LapLighting_01 /
# 02, ...): data/hd/saartplus/switch/<folder>.bin = 'SWG1' + count + (folder hash, switched on at load) each. The run-time
# lights inside one carry its index + 1 (lights/<folder>.bin word 15, sunlit/<folder>.bin GRP1); runtime/overrides.cpp
# follows the folders' switch (SeNodeBase::ModifyNodeBaseFlags) and lights them only while on.
SWITCH_DIR = 'data/hd/saartplus/switch/'
_SWITCH_TABLES = {}


def track_switch_table(track):
    """[(folder hash, on at load)] in a fixed order (by hash), as the converted scene loads them."""
    if track not in _SWITCH_TABLES:
        import lightbake
        _, folders = lightbake.switch_groups(lightbake.scene(track))
        off = pc_off_folders(track) if track in PC_OFF_FOLDER_TRACKS else set()
        _SWITCH_TABLES[track] = [(h, bool(f & 1) and h not in off) for h, (_, f) in sorted(folders.items())]
    return _SWITCH_TABLES[track]


def track_switch_file(track):
    t = track_switch_table(track)
    if not t:
        return None
    return b'SWG1' + struct.pack('<I', len(t)) + b''.join(struct.pack('<2I', h, int(on)) for h, on in t)


def pc_off_folders(track):
    """Hashes of the folders the PC scene switches off at load."""
    if not os.path.isdir(PC):
        return set()
    try:
        pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    except (OSError, KeyError, ValueError):
        return set()
    return {struct.unpack_from('<I', r.payload, 20)[0] for r in pc
            if r.type == 0x0efd30b1 and len(r.payload) >= 24 and struct.unpack_from('<I', r.payload, 12)[0] == 0x2186}


def pc_switched_off_folders(res, track, report):
    """Folders the PC scene switches off at load (header word 3 / 4 bit 0) that the Vita's leave on: Samba Studios'
    Lap_1 / Lap_2 / Lap_3 (owner, 2026-11-12: all three spotlights lit from the start, then going out lap by lap; on PC
    each lap's trigger switches its own lighting on and the next one's switches it off). Also (owner: "do the other
    tracks"): House of the Dead's LapLighting_02 (15 lamps, on at lap 2: Change_lighting_Lap02), NiGHTS' Nightmare_Zone_03
    (9 set pieces, on at the end of lap two) and Burning Rangers' L2_WaterFall_Splashes (waterfall splash particles:
    nothing switches them on, on PC either - so never shown, as on PC)."""
    if track not in PC_OFF_FOLDER_TRACKS:
        return
    off = pc_off_folders(track)
    for k, r in enumerate(res):
        if (r.type != 0x0efd30b1 or len(r.payload) < 24 or struct.unpack_from('<I', r.payload, 20)[0] not in off
                or not struct.unpack_from('<I', r.payload, 12)[0] & 1):
            continue
        p = bytearray(r.payload)
        for o in (12, 16):
            struct.pack_into('<I', p, o, struct.unpack_from('<I', p, o)[0] & ~1)
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), r.gpu)
        report['folders switched off at load as on PC'] += 1


# Collision meshes whose PC shape differs from the Vita's, taken from the PC (Vita track name -> name parts):
# Samba Studios' moon-area boat ramp (owner, 2026-11-14: "only if I hit the bottom left corner of the ramp" the car stops
# dead; log 1114_check: car -> boat transform done at frame 7031 at 60.8 m/s, 2.7 m/s the next frame, 7 units from
# this jump_entity at 299.7 -38.5 355.8). The Vita's ramp starts at local z 10.86, y -0.53 (world y -39.1, where the boat
# floats) above a 8.8-unit vertical face: a lip the hull catches; the PC's starts 6 units further out (z 16.92) and 2.4
# lower (y -2.9), below the surface. Same 36 triangles / 25 vertices, 11 vertices moved.
# (Vita name, PC name): the Vita's is a LOD of it ('_lod2'; its track and pirate-jump collision are LODs too)
PC_COLLISION_SHAPES = {'samba': [(b'jump_entity.mb:se_entity_root_jump_lod2|se_collision_jump.collision',
                                  b'jump_entity.mb:se_entity_root_jump|se_collision_jump.collision')]}


def _collision_trees(p, android):
    """[(nodes offset, node count, node size, tris offset, triangle count, triangle pointer offset in a ref)] of a
    collision payload: v34 / PC (header word 7 -> {nmat, ->mats, ntree, ->trees}; records {t, nnodes, d, ->nodes, ntri,
    ->tris}; 36-byte nodes; refs {k, ->tri, m}) or converted Android v39 (vita_convert.convert_collision: word 4 ->
    {->mats, ->trees, nmat, ntree}; ->trees = pointers to records {->nodes, ->tris, t, nnodes, d, ntri}; 48-byte nodes;
    refs {->tri, m, k})."""
    u = lambda o: struct.unpack_from('<I', p, o)[0]
    out = []
    if android:
        coll = u(16)
        trees, ntree = u(coll + 4), u(coll + 12)
        for t in range(ntree):
            rec = u(trees + 4 * t)
            out.append((u(rec), u(rec + 12), 48, u(rec + 4), u(rec + 20), 0))
    else:
        coll = u(28)
        ntree, first = u(coll + 8), u(u(coll + 12))
        for t in range(ntree):
            tw = [u(first + 24 * t + 4 * k) for k in range(6)]
            out.append((tw[3], tw[1], 36, tw[5], tw[4], 4))
    return out


def _collision_refit(p, android):
    """Recomputes every AABB node of a collision payload (bytearray, either layout) from its triangles. Nodes are CENTRE +
    HALF-SIZE (not min / max: owner, 2026-11-14 - the first reshape widened them as min / max, which broke the tree and
    every ramp using the mesh let the cars through); a leaf (a = -1) holds one triangle (tri ref index c), an inner node
    children a and b. Checked: recomputing the unmodified Samba jump mesh reproduces all 71 nodes to 5e-7 (both layouts)."""
    for nodes, nn, size, tris, ntri, at in _collision_trees(bytes(p), android):
        def links(n):
            q = nodes + size * n
            if android:
                return struct.unpack_from('<iiI', p, q + 32)
            ab = struct.unpack_from('<I', p, q + 24)[0]
            sx = lambda v: v - 0x10000 if v & 0x8000 else v
            return sx(ab & 0xffff), sx(ab >> 16), struct.unpack_from('<I', p, q + 28)[0]
        box = {}
        def bounds(n):
            if n in box:
                return box[n]
            a, b, c = links(n)
            if a < 0:
                f = struct.unpack_from('<9f', p, struct.unpack_from('<I', p, tris + 12 * c + at)[0])
                lo, hi = [min(f[i], f[i + 3], f[i + 6]) for i in range(3)], [max(f[i], f[i + 3], f[i + 6]) for i in range(3)]
            else:
                (l1, h1), (l2, h2) = bounds(a), bounds(b)
                lo, hi = [min(x, y) for x, y in zip(l1, l2)], [max(x, y) for x, y in zip(h1, h2)]
            box[n] = (lo, hi)
            return lo, hi
        for n in range(nn):
            lo, hi = bounds(n)
            q = nodes + size * n
            struct.pack_into('<3f', p, q, *[(lo[i] + hi[i]) / 2 for i in range(3)])
            struct.pack_into('<3f', p, q + (16 if android else 12), *[(hi[i] - lo[i]) / 2 for i in range(3)])


def _collision_tris(p, android=False):
    """[(offset of the 40-byte triangle, 9 floats)] of a collision payload (either layout), in stored order."""
    out = []
    for _, _, _, tris, ntri, at in _collision_trees(p, android):
        for n in range(ntri):
            o = struct.unpack_from('<I', p, tris + 12 * n + at)[0]
            out.append((o, struct.unpack_from('<9f', p, o)))
    return out


def pc_collision_shapes(res, track, report):
    """Moves each Vita vertex of the PC_COLLISION_SHAPES meshes to the PC's (the vertices pair up one to one in sorted
    order, the moved ones keeping x and their order), recomputes the AABB nodes from the moved triangles
    (_collision_refit), and checks the result has exactly the PC's triangles (vertex order ignored); raises otherwise."""
    names = PC_COLLISION_SHAPES.get(track)
    if not names:
        return
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    for name, pc_name in names:
        pcs = [r for r in pc if r.type == vc.COLLISION_TYPE and pc_name in r.payload]
        hits = [k for k, r in enumerate(res) if r.type == vc.COLLISION_TYPE and name in r.payload]
        if len(pcs) != 1 or len(hits) != 1:
            raise ValueError('pc_collision_shapes %s: %d PC / %d Vita meshes' % (name, len(pcs), len(hits)))
        k = hits[0]
        r = res[k]
        p = bytearray(r.payload)
        android = r.version == vc.ANDROID_VERSION  # (track_files: already converted)
        vt, pt = _collision_tris(bytes(p), android), _collision_tris(pcs[0].payload)
        key = lambda q: tuple(round(x, 2) for x in q)
        vv = sorted({key(f[i:i + 3]) for _, f in vt for i in (0, 3, 6)})
        pv = sorted({key(f[i:i + 3]) for _, f in pt for i in (0, 3, 6)})
        exact = {key(f[i:i + 3]): f[i:i + 3] for _, f in pt for i in (0, 3, 6)}
        if len(vv) != len(pv) or any(a[0] != b[0] for a, b in zip(vv, pv)):
            raise ValueError('pc_collision_shapes %s: vertices do not pair up' % name)
        move = dict(zip(vv, pv))
        for o, f in vt:
            struct.pack_into('<9f', p, o, *[x for i in (0, 3, 6) for x in exact[move[key(f[i:i + 3])]]])
        got = sorted(tuple(sorted(key(f[i:i + 3]) for i in (0, 3, 6))) for _, f in _collision_tris(bytes(p), android))
        want = sorted(tuple(sorted(key(f[i:i + 3]) for i in (0, 3, 6))) for _, f in pt)
        if got != want:
            raise ValueError('pc_collision_shapes %s: triangles differ from the PC after the move' % name)
        _collision_refit(p, android)
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), r.gpu)
        report['collision meshes reshaped as on PC'] += 1


# PC collision meshes in place of coarser Vita ones (owner, 2026-12-01: Burning Rangers' spiral climb "causes my vehicle to bounce /
# lose control", the PC drives it smoothly (clip 9Ywo80RxT9g 0:57), "this happens on some other courses too"; '[jump]': two hops in
# a row there in every run, at physics 1/60 and 1/30 alike). Burning Rangers' gangways: PC / Vita triangles 816 / 214, 875 / 233,
# 216 / 48, 240 / 66, 1068 / 396 (cooling tower 136 / 68), bounds the same within 0.13 - the Vita's curved climbs as a few flat
# facets, each crease a small ramp. Rule (every converted track): a PC collision of the same name and hash, more triangles, the
# same bounds within kPcCollisionBounds - the PC's, converted as the Vita's (vc.convert_collision) and checked to hold exactly the
# PC's triangles. Others (same count: pc_collision_shapes reshapes those listed; bounds apart: left alone).
PC_COLLISION_BOUNDS = 0.25
PC_COLLISION_SWAP_OFF = set()  # tracks left on the Vita's collision
# Vita collisions under another name than the PC's (a LOD's copy), taken from the PC whatever their bounds, under the Vita's hash
# (owner, 2026-12-06, Afterburner: the capsized hovercraft ramp "does not happen on pc" - PC clip frames 3416-3470; the kart sinks
# into it. Capture 3563: the drawn hull (the PC model since 2026-12-05, TRACK_PC_MODELS) at y -27.85 under the kart, the PC's
# collision at -27.85 too, the Vita's _lod2 one (546 tris, belly at local y 0.74 vs the PC's 0.02, placed x 0.714) at -28.39:
# the kart rode half a unit inside the PC hull across the whole belly)
PC_COLLISION_ALIASES = {
    # (Adder's Lair, 2026-12-23: 28641 -> 51305 triangles, for the PC's drawn road; the piece lap 3 takes away; the snake skeleton)
    'goldenaxe': {
    b'goldenaxe_collision.mb:se_collision_track.collision': b'goldenaxe_collision.mb:se_collision_track.collision',
    b'se_collision_track|se_collision_disable_lap_3.collision': b'se_collision_track|se_collision_disable_lap_3.collision',
    b'snake_b_entity.mb:se_collision_snake_b1.collision': b'snake_b_entity.mb:se_collision_snake_b1.collision'},
    # (Chilly Castle, 2026-12-23: 7242 -> 7300 triangles, for the PC's drawn road)
    'billyhatcher': {b'billyhatcher_collision.mb:se_collision_billyhatcher_lod2.collision': b'billyhatcher_collision.mb:se_collision_billyhatcher.collision'},
    'afterburner': {
    b'se_entity_root_hovercraft_lod2|se_collision_hovercraft.collision': b'se_entity_root_hovercraft|se_collision_hovercraft.collision',
    b'se_entity_root_hovercraft_lod3|se_collision_hovercraft.collision': b'se_entity_root_hovercraft|se_collision_hovercraft.collision',
    # the track itself (owner, 2026-12-08: "do 1-3" - item 3, the PC's full track collision): the Vita's _lod2 (1498 triangles) is a
    # re-tessellation of the PC's (1914), same bounds, re-cut all over (602 shared triangles)
    b'afterburner_collision.mb:se_collision_afterburner_lod2.collision': b'afterburner_collision.mb:se_collision_afterburner.collision'},
    # Dragon Canyon (owner, 2026-12-13: "a 'ramp' at the end of the bridge that has the same issue as the one on afterburner (my kart clips
    # into it)"): the PC geometry is drawn, the Vita's _lod2_vita collisions under it - track 6763 / PC 21770 triangles, the bridge's break-off
    # 456 / 1390, flight 13042 / 21506 (same bounds); the crash sites (PC models) their PC collisions under the PC's entity names
    'panzerdragoon': {
    b'panzerdragoon_collision.mb:se_collision_panzerdragoon_lod2_vita.collision': b'panzerdragoon_collision.mb:se_collision_panzerdragoon.collision',
    b'se_collision_panzerdragoon_lod2_vita|se_collision_woodbreakoff.collision': b'se_collision_panzerdragoon|se_collision_woodbreakoff.collision',
    b'flight_collision.mb:se_collision_flight_lod2_vita.collision': b'flight_collision.mb:se_collision_flight.collision',
    b'crashsite_a_entity.mb:se_collision_fencecol.collision': b'se_entity_root_crashsite_a_root|se_collision_fencecol.collision',
    b'crashsite_b_entity.mb:se_collision_blockinggeom.collision': b'se_entity_root_crashsite_b|se_collision_blockinggeom.collision'},
    # (owner, 2026-12-22: "the starting stretch of shrines has collision issue. My car sinks into the ground repeatedly on that stretch (as if ts hilly)":
    # the PC's road is drawn over the Vita's _lod2_vita collision, 8272 triangles to the PC's 15823; along the start it stands -0.16 .. +0.38 off the drawn
    # road in waves some 40 units long, the PC's -0.16 .. +0.04 - out/tmp/ss/collroad.py)
    'shinobi': {
    b'shinobi_collision.mb:se_collision_shinobi_lod2_vita.collision': b'shinobi_collision.mb:se_collision_shinobi.collision'},
    # (owner, 2026-12-22: "yes, swap the PC surface into all seven tracks" - the PC's road over the Vita's simplified collision there too; names as the
    # Vita's: samba = Samba Studios. Gaps between the two checked with out/tmp/ss/collhole.py: no seen road lost. Starlight Carnival: the same mesh on both.)
    'seasidehill2': {
    b'seasidehill2_collision.mb:se_collision_seasidehill_lod2.collision': b'seasidehill2_collision.mb:se_collision_seasidehill.collision'},
    'monkeyball': {
    b'monkeyball_collision.mb:se_collision_monkeyball_lod2.collision': b'monkeyball_collision.mb:se_collision_monkeyball.collision'},
    'classic_a': {
    b'classic_a_collision.mb:se_collision_classic_a_lod2.collision': b'classic_a_collision.mb:se_collision_classic_a.collision'},
    'classic_b': {
    b'classic_b_collision.mb:se_collision_classic_b_lod2.collision': b'classic_b_collision.mb:se_collision_classic_b.collision'},
    'samba': {
    b'samba_collision.mb:se_collision_samba_track_lod2.collision': b'samba_collision.mb:se_collision_samba_track.collision'},
    'skiesofarcadia': {
    b'skiesofarcadia_collision.mb:se_collision_track_lod2_vita.collision': b'skiesofarcadia_collision.mb:se_collision_track.collision',
    b'lakeisland_entity.mb:se_collision_main_terrain.collision': b'lakeisland_entity.mb:se_collision_main_terrain.collision',
    b'se_entity_root_startisland_anim_lod3|se_collision_broken_track_col.collision': b'se_entity_root_startisland_anim|se_collision_broken_track_col.collision'},
    'skysanctuary': {
    b'skysanctuary_collision.mb:se_collision_skysanctuary_lod2_vita.collision': b'skysanctuary_collision.mb:se_collision_skysanctuary.collision',
    b'se_collision_skysanctuary_lod2_vita|se_collision_roadcoiv.collision': b'se_collision_skysanctuary|se_collision_roadcoiv.collision'},
    # (Graffiti City, 2026-12-23: 5269 -> 20259 triangles, the same surface types; floor lost only under the police road blocks. The flight boundary stays the
    # Vita's: a fifth of it runs elsewhere on the PC, and the racers' flight lines are the Vita's)
    'jetsetradio': {
    b'jetsetradio_collision.mb:se_collision_jetsetradio_lod2.collision': b'jetsetradio_collision.mb:se_collision_jetsetradio.collision'},
    # (Race of Ages; owner, 2026-12-24: "the road seems very bumpy": the PC's road drawn over the Vita's simplified collision, 2819 / 2714 / 2364 / 1065
    # triangles to the PC's 18019 / 13626 / 13573 / 6338; typical crease 1.7 degrees to 0.9. No seen floor lost, the same surface types - out/tmp/ss/collhole.py)
    'allstarfinale': {
    b'allstarfinale_track.mb:se_collision_road_lap%d.collision' % n: b'|se_entity_road_lap%d|se_collision_road_lap%d.collision' % (n, n) for n in (1, 2, 3)}}
PC_COLLISION_ALIASES['allstarfinale'][b'allstarfinale_track.mb:se_collision_road_startend.collision'] = b'|se_collision_road_startend.collision'
PC_COLLISION_ALIASES['allstarfinale'][b'allstarfinale_track.mb:se_collision_waterroad.collision'] = b'|se_entity_waterroad|se_collision_waterroad.collision'  # (66 -> 1738)


# The track's copy of a cube the shared scenes also hold, under the same hash, smaller (owner, 2026-12-07, Afterburner: the Hot Rod item
# "flat looking a matte" - its hotrod_gold / hotrod_chrome_blinndne reflect city_ref2 (29a077f9), 128 x 128 in the weapons scene,
# but the Vita track carries its own 32 x 32 copy of that hash, which the item then drew with (capture 10795: a 32 x 32 cube on the
# reflection unit)): the mobile weapons scene's resource (already the Android layout) in its place. Every track (owner, 2026-12-07:
# "hot rod reflection issue was on every map not just afterburner" - all 21 converted scenes carried the Vita's 32 x 32 copy, the
# mobile game's own track scenes the 128 one); None = all.
SHARED_CUBE_TRACKS = None
SHARED_CUBES = (0x29a077f9,)  # city_ref2_diff
_SHARED_CUBE_RES = None


_PC_CUBE = None


def pc_reflection_cube(res, report):
    """The racers' city_ref2 (29a077f9) as the PC's: uncompressed. Mobile's is ETC1 (shared_cube_upgrade's 128 x 128 copy); its 4 x 4
    block colour noise showed in the white trim's strong reflection - owner, 2026-12-08: "the bumper still looks a little mushy or
    almost like a compressed jpg" (screenshot 6.39.52 PM: cyan / pink blotches on the white bumper). The PC's: 128 x 128 x 6 BGRA,
    no mips (here mipped by 2 x 2 averages); faces in the same order and orientation as mobile's (face 0 rows / columns compared).
    Mobile's layout: face by face, each face's mips with the exporter's guards; format 1 (BGRA, as pc_model.pc_texture)."""
    global _PC_CUBE
    if _PC_CUBE is None:
        _PC_CUBE = False
        try:
            pc = vc.read_scene(vita_pack.read_file(PC, 'characters/sonic/sonic.cpu.spc'), vita_pack.read_file(PC, 'characters/sonic/sonic.gpu.spc'))
        except (OSError, KeyError, ValueError):
            pc = []
        src = next((x for x in pc if x.type == vc.TEXTURE_TYPE and x.name_hash == 0x29a077f9 and x.gpu and x.gpu[84:88] == b'\0\0\0\0'), None)
        if src is not None:
            d = src.gpu
            hh, w = struct.unpack_from('<2I', d, 12)
            if w == hh and struct.unpack_from('<I', d, 88)[0] == 32 and len(d) >= 128 + 6 * w * w * 4:
                gpu = bytearray()
                mips = w.bit_length()
                for f in range(6):
                    lv = d[128 + f * w * w * 4:128 + (f + 1) * w * w * 4]
                    s_ = w
                    for m in range(mips):
                        gpu += lv + vc.guard(len(lv))
                        if s_ == 1:
                            break
                        n = s_ // 2
                        nl = bytearray(n * n * 4)
                        for y in range(n):
                            for x in range(n):
                                for c in range(4):
                                    o = ((2 * y) * s_ + 2 * x) * 4 + c
                                    nl[(y * n + x) * 4 + c] = (lv[o] + lv[o + 4] + lv[o + s_ * 4] + lv[o + s_ * 4 + 4] + 2) // 4
                        lv, s_ = bytes(nl), n
                _PC_CUBE = (w, mips, bytes(gpu))
    if not _PC_CUBE:
        return
    w, mips, gpu = _PC_CUBE
    for k, r in enumerate(res):
        if r.type != vc.TEXTURE_TYPE or r.name_hash != 0x29a077f9 or r.version != vc.ANDROID_VERSION:
            continue
        if struct.unpack_from('<I', r.payload, 32)[0] != 1:
            continue
        p = bytearray(r.payload)
        struct.pack_into('<3I', p, 12, w, w, 1)
        struct.pack_into('<2I', p, 24, 1, mips)  # format 1 (BGRA), mip count
        struct.pack_into('<I', p, 56, len(gpu))
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), gpu)
        report['racer city_ref2: the PC cube, uncompressed'] += 1


def shared_cube_upgrade(res, track, report):
    global _SHARED_CUBE_RES
    if SHARED_CUBE_TRACKS is not None and track not in SHARED_CUBE_TRACKS:
        return
    if _SHARED_CUBE_RES is None:
        import layout_learn
        z = layout_learn.obb()
        _SHARED_CUBE_RES = {r.name_hash: r for r in vc.read_scene(z.read(WEAPONS_SCENE + '.cpu.sao'), z.read(WEAPONS_SCENE + '.gpu.sao'))
                            if r.type == vc.TEXTURE_TYPE and r.name_hash in SHARED_CUBES}
    for k, r in enumerate(res):
        if r.type != vc.TEXTURE_TYPE or r.name_hash not in _SHARED_CUBE_RES or r.version != vc.ANDROID_VERSION:
            continue
        big = _SHARED_CUBE_RES[r.name_hash]
        w, bw = struct.unpack_from('<I', r.payload, 12)[0], struct.unpack_from('<I', big.payload, 12)[0]
        cube, bcube = struct.unpack_from('<I', r.payload, 32)[0], struct.unpack_from('<I', big.payload, 32)[0]
        if cube != 1 or bcube != 1 or bw <= w:
            continue
        res[k] = vc.Resource(big.type, big.version, big.header, bytes(big.payload), list(big.fixups), bytes(big.gpu))
        report['shared cubes from the mobile weapons scene (%s): %08x %d -> %d' % (track, r.name_hash, w, bw)] += 1


def pc_collision_swap(res, track, report):
    if track in PC_COLLISION_SWAP_OFF or not os.path.isdir(PC):
        return
    try:
        pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    except (OSError, KeyError, ValueError):
        return
    def name(r):
        p = r.payload
        o = struct.unpack_from('<I', p, 8 if r.version == vc.ANDROID_VERSION else 20)[0]
        return bytes(p[o:p.index(b'\0', o)])
    def bounds(tris):
        lo = [min(f[k + i] for _, f in tris for i in (0, 3, 6)) for k in range(3)]
        hi = [max(f[k + i] for _, f in tris for i in (0, 3, 6)) for k in range(3)]
        return lo, hi
    key = lambda f: tuple(sorted(tuple(round(x, 2) for x in f[i:i + 3]) for i in (0, 3, 6)))
    pcs = {(r.name_hash, name(r)): r for r in pc if r.type == vc.COLLISION_TYPE}
    aliases = PC_COLLISION_ALIASES.get(track, {})
    for k, r in enumerate(res):
        if r.type != vc.COLLISION_TYPE:
            continue
        p0 = pcs.get((r.name_hash, name(r)))
        alias = next((pn for vn, pn in aliases.items() if name(r).endswith(vn)), None)
        if alias is not None:
            cands = [x for (h, n), x in pcs.items() if n.endswith(alias)]
            if len(cands) != 1:
                report['*** PC collision alias: %d PC meshes for %s' % (len(cands), alias.decode())] += 1
                continue
            p0 = cands[0]
        if p0 is None:
            continue
        vt, pt = _collision_tris(bytes(r.payload), r.version == vc.ANDROID_VERSION), _collision_tris(p0.payload)
        if not vt or (len(pt) <= len(vt) and alias is None):
            continue
        (vl, vh), (pl, ph) = bounds(vt), bounds(pt)
        if alias is None and max(abs(a - b) for a, b in zip(vl + vh, pl + ph)) > PC_COLLISION_BOUNDS:
            report['PC collision with other bounds, Vita kept'] += 1
            continue
        c = vc.convert_collision(p0)
        # ... and each tree's root box finite and around that tree's triangles (2026-12-01: the PC's trees are already the
        # Android kind with 48-byte nodes; read as Vita ones they were scrambled - the triangles intact, "the ramp has no
        # collision"; vita_convert copies them now)
        def roots_ok(q):
            for nodes, _, _, tris, ntri, at in _collision_trees(q, True):
                cx, cy, cz, _, hx, hy, hz = struct.unpack_from('<7f', q, nodes)
                if not all(math.isfinite(v) for v in (cx, cy, cz, hx, hy, hz)) or min(hx, hy, hz) < 0:
                    return False
                for n in range(ntri):
                    f = struct.unpack_from('<9f', q, struct.unpack_from('<I', q, tris + 12 * n + at)[0])
                    for i in (0, 3, 6):
                        if any(abs(f[i + a] - (cx, cy, cz)[a]) > (hx, hy, hz)[a] + 0.05 for a in range(3)):
                            return False
            return True
        if not roots_ok(bytes(c.payload)):
            report['*** PC collision tree boxes wrong after conversion, Vita kept: %s' % name(r).decode('latin-1')[-60:]] += 1
            continue
        if sorted(key(f) for _, f in _collision_tris(bytes(c.payload), True)) != sorted(key(f) for _, f in pt):
            report['*** PC collision conversion lost triangles, Vita kept: %s' % name(r).decode('latin-1')[-60:]] += 1
            continue
        if alias is not None:  # under the Vita's hash: its collision node finds it by that
            q = bytearray(c.payload)
            struct.pack_into('<I', q, 0, r.name_hash)
            c = vc.Resource(c.type, c.version, c.header, bytes(q), list(c.fixups), c.gpu)
            report['collision meshes taken from the PC by alias (%s)' % track] += 1
        res[k] = c
        report['collision meshes taken from the PC (%s)' % track] += 1
        report['collision triangles: Vita %d -> PC %d' % (len(vt), len(pt))] += 0


# Collision triangles taken away: {track: (collision hash, triangles expected, test on the 9 floats)}. Chilly Castle: the sloping rock over the drop into
# the cave (owner, 2026-12-23: "the hole in the ground is not long enough. When going fast you can crash into the other end ... remove collision there
# and allow the karts to clip through the rock"): downward faces x 0..175, y 13 to -28; from ~60 units / s the jump struck them, without them every
# speed to 90 lands on the river bed. The triangles are moved 2000 up, their boxes left: nothing meets them there.
def _bh_drop_rock(f):
    u, v = [f[3 + i] - f[i] for i in range(3)], [f[6 + i] - f[i] for i in range(3)]
    n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
    return (min(f[0::3]) > 0 and max(f[0::3]) < 175 and min(f[2::3]) > -125 and max(f[2::3]) < -20 and
            n[1] < -0.3 * (math.sqrt(sum(x * x for x in n)) or 1.0))


COLLISION_CUTS = {'billyhatcher': (b'billyhatcher_collision.mb:se_collision_billyhatcher', 23, _bh_drop_rock)}


def collision_cuts(res, track, report):
    if track not in COLLISION_CUTS:
        return
    marker, expect, test = COLLISION_CUTS[track]
    n = 0
    for k, r in enumerate(res):
        if r.type != vc.COLLISION_TYPE or marker not in r.payload:
            continue
        p = bytearray(r.payload)
        for o, f in _collision_tris(bytes(p), r.version == vc.ANDROID_VERSION):
            if test(f):
                struct.pack_into('<9f', p, o, *[x + (2000.0 if i % 3 == 1 else 0.0) for i, x in enumerate(f)])
                n += 1
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), r.gpu)
    if n != expect:
        raise SystemExit('%s: %d collision triangles cut, %d expected' % (track, n, expect))
    report['collision triangles taken away (%s)' % track] += n


# Dynamic objects' range (owner, 2026-12-01: Burning Rangers' boost gate "still popped in" with pixel cull 4 - the missing one in
# captures 10495 / 10517 is the water boost pad at -160 30 80, a DynamicObjectInstanceNode 4.6 units from it holding 200 / 100 at
# +0x19c - switched on within about 100 units, the distance it appeared at). The PC has the same 200 / 100 on all 28 of its. On
# the converted tracks x3 (600 / 300): pads and other dynamic set pieces live from three times as far.
DYNAMIC_OBJECT_TYPE = 0x02f981b0
DYNAMIC_OBJECT_RANGE = (600.0, 300.0)


def widen_dynamic_objects(res, report):
    old, new = struct.pack('<2f', 200.0, 100.0), struct.pack('<2f', *DYNAMIC_OBJECT_RANGE)
    for k, r in enumerate(res):
        if r.type == DYNAMIC_OBJECT_TYPE and bytes(r.payload).count(old) == 1:
            res[k] = vc.Resource(r.type, r.version, r.header, bytes(r.payload).replace(old, new), list(r.fixups), r.gpu)
            report['dynamic objects: range 200 / 100 -> %g / %g' % DYNAMIC_OBJECT_RANGE] += 1


# Vita-only set pieces switched off in the converted scene (owner, 2026-12-01: Burning Rangers' water boost pad that popped in at
# the tunnel exit - "in the pc clip that boost ring is non existent": the PC scene's 24 pad placements have none near it; "remove
# it"). Its nodes' "on" bit (flags +12 and +16, bit 0) cleared: the pad entity and model (0x2187), its animator, its dynamic
# object (0x187) and the boost trigger 4.5 units above it (0x87). {track: [(name marker or None, position for an unnamed
# node, node type)]}; the build stops if a node is not found exactly once.
VITA_ONLY_OFF = {'burningrangers': [(b'891978560]', None, 0x0e874eed), (b'891979387]', None, 0x0e874eed),
                                    (b'891978981]', None, 0x0cec5b91), (b'2822937470]', None, 0x02f981b0),
                                    (None, (-160.31, 34.46, 84.79), 0x01947262),
                                    # the Vita's sub dock bake (owner, 2026-12-03: "beams that hold the canisters ... flicker different colors
                                    # like a glitched surface" - capture 2906: prog 495, the PC subcrane holder (TRACK_PC_MODELS), and prog 497,
                                    # this lightmapped Vita bake (enggwall_a_diff, k28ea267f), in the same place; the PC draws the dock from its
                                    # own pieces): its model node and its baked-definition node
                                    (b'se_entity_root_subdock_vita.model', None, 0x0e874eed),
                                    (b'subdock_vita_entity.mb_se_entity_root_subdock_vi', None, 0x0941231b),
                                    # the Vita's corridor lights (owner, 2026-12-04: the blue floor LEDs of the blue floor room and the dolphin
                                    # room "almost like the amber light is covering each light. I can see small glimpses of the blue behind" -
                                    # capture 4356: prog 520 count 330, burningrangers_light gColourMul 12 2 1 on lights_a_diff; the model is in
                                    # the Vita scene only, the PC lights those places with its own entities): its instance and its
                                    # baked-definition node (PC_WORLD_MODELS' copies of it carry stand-in names and stay)
                                    (b'se_entity_root_corridorlight_vita.model[', None, 0x0e874eed),
                                    (b'corridorlight_vita_entity.mb:se_entity_root_corridorlight_vita.model', None, 0x0941231b)],
                 # Seasonal Shrines (2026-12-21, PC environment): pieces the PC keeps inside its environment bake (temples, boulders, small
                 # building) or its season sets (pine / cherry leaves, distant land, Fuji) - the Vita's separate copies would stand in them
                 'shinobi': [(n_, None, 0x0e874eed) for n_ in (
                     b'BakedInstance_PineTree_Spring', b'BakedInstance_PineTreeTwisted_Spring', b'BakedInstance_CherryTreeSpring',
                     b'_root_distandland.model[', b'_root_mt_fuji', b'_root_templesmall.model[', b'_root_temple.model[',
                     b'BakedInstance_Boulders', b'BakedInstance_BuildingSmall')],
                 # Chilly Castle (2026-12-23, PC environment): the cave pieces the PC keeps inside its vegetation bake (cave wall 87 % of vertices the
                 # same, the others the Vita's simpler ones; the PC scene has no node of theirs). The two Icicles_.._Hidden_3DS exist on both: they stay
                 'billyhatcher': [(n_, None, 0x0e874eed) for n_ in (b'BakedInstance_IceStalagmite', b'BakedInstance_Iciclestop',
                                                                    b'BakedInstance_IceRocks', b'BakedInstance_eggs', b'BakedInstance_cavewall')],
                 # Graveyard Gig (owner, 2026-12-23: "The tvs in the concert area seem incorrect"): the Vita's three stage screens (white noise), each
                 # standing in one of the PC's three (largescreen_advert, in its environment bake); the PC scene has none: frame and screen of each
                 'houseofthedead': [(n_, None, 0x0e874eed) for n_ in (b'.3029562999]', b'.3029556052]', b'.3029503861]', b'.3029496122]',
                                                                      b'.3030365408]', b'.3030358903]')]}


def vita_only_off(res, track, report):
    for marker, pos, typ in VITA_ONLY_OFF.get(track, ()):
        hits = []
        for k, r in enumerate(res):
            if r.type != typ:
                continue
            p = bytes(r.payload)
            if marker is not None and marker in p:
                hits.append(k)
            elif pos is not None and len(p) >= 0x140 and all(
                    abs(a - b) < 0.05 for a, b in zip(struct.unpack_from('<3f', p, 0x130), pos)):
                hits.append(k)
        if len(hits) != 1:
            raise SystemExit('vita_only_off %s: node %r found %d times' % (track, marker or pos, len(hits)))
        r = res[hits[0]]
        q = bytearray(r.payload)
        for o in (12, 16):
            struct.pack_into('<I', q, o, struct.unpack_from('<I', q, o)[0] & ~1)
        res[hits[0]] = vc.Resource(r.type, r.version, r.header, bytes(q), list(r.fixups), r.gpu)
        report['Vita-only nodes switched off (%s)' % track] += 1


def mobile_furniture(res, folder, stem, report):
    import layout_learn
    z = layout_learn.obb()
    base = 'data/hd/data/levels/%s/%s.etc.' % (folder, stem)
    mob = {(r.type, r.name_hash): r for r in vc.read_scene(z.read(base + 'cpu.sao'), z.read(base + 'gpu.sao'))
           if r.type in FURNITURE_TYPES and r.name_hash and any(m in r.payload for m in MOBILE_FURNITURE)}
    for k, r in enumerate(res):
        m = mob.get((r.type, r.name_hash))
        if m is not None and any(x in r.payload for x in MOBILE_FURNITURE):
            res[k] = vc.Resource(m.type, m.version, m.header, bytes(m.payload), list(m.fixups), m.gpu)
            report['boost-pad resources taken from the mobile track'] += 1


# Item capsule colours (owner, 2026-10-24: Vita shot, yellow "?" inside the jar; converted, a red / pink "?"). The
# Vita capsule body (pickupjar_standard / pickupjar_special, carpaint_gradient_overlay_unlit_ddnse) colours the "?"
# from its masks map (pickupssr_spec: yellow ellipse where the body texture draws the "?" in red); mobile has no
# unlit gradient-overlay shader with a masks input, and its stand-in (carpaint_gradient_overlay_dnse) uses the map as
# specular only. Baked instead: where the masks map is yellow, the body texture takes the mask's colour (BGRA, full
# mip chain). Inferred from the textures, not traced in the Vita shader (device test).
CAPSULE_BODIES = (b'pickupssr_standard_diff', b'pickupssr_special_diff')
CAPSULE_MASKS = b'pickupssr_spec'


def _texture_rgba(r):
    w = struct.unpack_from('<17I', r.payload, 0)
    W, H, fmt = w[3], w[4], w[6]
    if fmt in (4, 5, 6):
        return W, H, bytearray(vc.decode_dxt(r.gpu[:vc.level_size(W, H, 8 if fmt == 4 else 16, True)], W, H, {4: 0x85, 5: 0x86, 6: 0x87}[fmt]))
    q = r.gpu[:W * H * 4]
    px = bytearray(q)
    px[0::4], px[2::4] = q[2::4], q[0::4]
    return W, H, px


def rainbows_without_depth(res, report):
    """An additive rainbow drawn before the clouds behind it wrote depth, and they failed the test: a band cut out of them, the
    rainbow reading as solid (owner, 2026-11-03: Ocean View). Render state word 0, bit 27 = depth write."""
    for r in res:
        if r.type == vc.MATERIAL_TYPE and b'rainbow' in r.payload:
            at = struct.unpack_from('<I', r.payload, 20)[0]
            w = struct.unpack_from('<I', r.payload, at)[0]
            if w & 1 and w >> 8 & 0xf == 1 and w & 1 << 27:  # blended, destination factor ONE
                r.payload = bytearray(r.payload)
                struct.pack_into('<I', r.payload, at, w & ~(1 << 27))
                report['rainbow materials without depth write'] += 1


_PC_CAPSULE_SCENE = None


def pc_capsule_scene():
    global _PC_CAPSULE_SCENE
    if _PC_CAPSULE_SCENE is None:
        _PC_CAPSULE_SCENE = vc.read_scene(vita_pack.read_file(PC, VITA_CAPSULE_SCENE.replace('.mux.svt', '.cpu.spc')),
                                          vita_pack.read_file(PC, VITA_CAPSULE_SCENE.replace('.mux.svt', '.gpu.spc')))
    return _PC_CAPSULE_SCENE


def pc_capsule_upgrade(res, conv, taken=None):
    """The capsule models in res become the PC's, with the PC's materials and textures and mobile's reflection cube (the PC's
    is in a format pc_texture does not write). Without the forced mobile glass (force_capsule_glass), which never drew."""
    import layout_learn
    import pc_model
    forced = {h: conv.ctx.forced.pop(h) for h in CAPSULE_GLASS}
    try:
        pc_model.upgrade_scene(res, pc_capsule_scene(), conv, [b'se_entity_outerglassred.model'], conv.report, taken)
    finally:
        conv.ctx.forced.update(forced)
    if not any(r.type == vc.TEXTURE_TYPE and r.name_hash == CAPSULE_CUBE for r in res):
        z = layout_learn.obb()
        wr = vc.read_scene(z.read(WEAPONS_SCENE + '.cpu.sao'), z.read(WEAPONS_SCENE + '.gpu.sao'))
        res[0:0] = [r for r in wr if r.type == vc.TEXTURE_TYPE and r.name_hash == CAPSULE_CUBE]


def pc_far_capsules(res, conv):
    """The far capsules a track holds (owner, 2026-11-03: no glass in the distance, popping in close): as the near one. Shaders
    added here get the track's re-hash too; a copy the track already has under that new hash is dropped."""
    pc_capsule_upgrade(res, conv)
    rehash_racer_shader_copies(res, conv.report)
    seen = set()
    keep = []
    for r in res:
        k = (r.type, r.name_hash)
        if r.type in (vc.CBDESC_TYPE, vc.PACK_TYPE, vc.SHADER_TYPE) and k in seen:
            continue
        seen.add(k)
        keep.append(r)
    res[:] = keep


# Track models in PC quality (owner, 2026-11-10: Ocean View's rolling spiked balls, se_entity_mine - PC 107 KB, Vita 32 KB),
# per Vita track: these models with the PC's materials and textures (tools/pc_model.py upgrade_scene, as the capsules).
# (and the spiked stone discs rolling over the arches near the start, se_entity_disc_a: PC 60 KB, Vita 14 KB - the owner's
# 'rolling stones'; the mines were a first guess, kept: owner, 'they look great')
# (owner, 2026-11-19, landmarks: the orcas, the giant squid - se_entity_squid_mesh PC 215 KB / Vita 131 KB, 161 bones and 449
# attributes as the Vita's - and the big robot fish, se_entity_bigfish PC 328 KB / Vita 79 KB; all with the Vita's skeletons)
# Dragon Canyon (owner, 2026-11-19, captures 15335 / 15424 and 41539 / 41569): the dragon (se_entity_bluedragon, PC 43 KB / Vita 34,
# 55 bones as the Vita's) and the centipede (161 / 67, 14 bones). The castle (captures 17608 / 35217: citadel_*) is part of the
# baked environment model on both; the flying ship (Shelcoof) is left as is (owner); Ristar's PC model is smaller than the Vita's.
# ... and Ocean View's vegetation bake (owner, 2026-11-20: "foliage is probably the last 'ugly' thing"): the PC's
# se_entity_bakeddefinition_vegetation (palms, ivy, grass, elephant ears, flowers; leaf normal map 1024 x 512, lit at run time)
# under the Vita's afterburn_bakeddefinition_vegetation hash (5ba5ee50, the track's node draws it). Replaces the mobile bake
# (MOBILE_VEGETATION) - which had no ivy, grass or elephant ears (the Vita's ivy was in the dropped palmtrees_vita).
PC_VEGETATION = (b'se_entity_afterburn_bakeddefinition_vegetation.model', b'se_entity_bakeddefinition_vegetation.model',
                 {'pos_as_uv1': True})
# The PC's PVS (visibility volumes and sector groups) with the PC's track model (owner, 2026-12-12, Dragon Canyon: "the short ledges along the
# track are invisible/missing", the road not drawn under the finger in taps 4290 / 9315): the track draws each piece through a per-sector mask
# (render command 14) made against its own build's sector groups - the PC's 332, the Vita's 340 here; the volumes (291) the same
PC_PVS_TRACKS = {'panzerdragoon', 'classic_b'}  # (Shibuya back 2026-12-17 - owner: the frame drops off the high jump over the city with the sector lists off (kNoPvsTracks); the boat starts blamed on it were the Quick Race event's vehicle) (Shibuya tried 2026-12-17, out: its PC table broke the camera's area lookup ('camera areas 1073741824 - -1') - every racer started as a boat, going nowhere)  # (+ Shibuya 2026-12-16 - owner: "many invisible textures", the subway walls: the Vita's table culled the PC's pieces)
# Animated PC props whose PC skeleton differs from the Vita's (owner, 2026-12-12, Dragon Canyon: the wooden bridge "jumbled ... in a frozen
# state of when it breaks"): se_entity_scaffoldbridge_anim - Vita skeleton 104 bones (the _lod2 entity's), PC 148 (+ 45 break pieces:
# Scaffold1-10, breakroad*, Trimbreak*); the PC model on the Vita skeleton put pieces off their bind and hid the break pieces. Here the PC
# skeleton and the PC's animations of it (scaffold_idle / _smash / _smash02, matched by file name) under the Vita's hashes, so the PC model
# keeps its own rig. PC animations store rotations as format 3 (S16N), which the Android decoder reads as is (only format 4 is F16): the
# header swap only.
# (+ Goleg and the base wing - owner, 2026-12-12: stretched textures "pouring out of an object", "shooting" throughout the track, "after lap 1
# navy/blackish texture cover entire views": the PC models' inverse bind matrices against the Vita skeletons' rest poses differ by up to
# 11.1 units (Goleg B_Leg_07) and 3.8 (base wing fingers) - skinned vertices dragged across the scene. Every Vita animation of both
# exists on the PC (Goleg's 5, the wing's idle). The blue dragon (30 units apart) was in the approved builds - left as it is)
# (the bridge left the swap, 2026-12-12 - owner: "Wooden bridge still invisible", "occasionally pops in that disappears again": the
# [bridgechk] checker logged its pieces' world matrices drifting to garbage over the race - scales 182 x 3520, positions y -10605 - and the
# PC animations through the Android decoder (tools/anim_emu.py) give rotations of length 0.3 .. 2.8 as format 3 and NaN as 4: the PC's
# format 3 is not the Android S16N; the library has no third rotation decoder. Now PC_BONE_BAKE. Goleg's and the wing's PC animations are
# format 3 too - not yet changed)
PC_RIG_SWAP = {'panzerdragoon': [b'se_entity_goleg.model', b'se_entity_basewing.model']}
# The PC model on the Vita skeleton and the Vita's animations (which decode), each rigid piece (render command 0 +6: the bone its world
# matrix is instance x pose[bone], CmdTestVisibility 0x6c09f4) on the Vita bone of its name - 107 of the bridge's 148 pieces, world bind
# poses identical - and the 41 on PC-only bones (Trimbreak*, Scaffold1-10, breakroad*, brokenrdB*) on their nearest PC ancestor the Vita
# has, their vertices (positions as points, normals / tangents as directions), culling sphere and run boxes moved by
# C = W_vita(ancestor)^-1 x W_pc(bone) (bind poses: skeleton +0x60 parents int16, header word 19 + 0x4c: 48-byte quaternion / translation
# / scale). The PC draws repeated pieces from one vertex range under different bones: each moved piece gets its own copy of its range.
# (an entry may be (Vita model name, PC model name) where the entities' names differ)
PC_BONE_BAKE = {'panzerdragoon': [b'se_entity_scaffoldbridge_anim.model'],
                # Skies of Arcadia's lake bridge (owner, 2026-12-21: single-frame slabs across the screen; [slabid] recording 20-50-16 named the
                # model): PC skeleton 96 bones, the Vita's 59 - 44 commands took their matrix past the pose's end (rings: 1.0346e36), most
                # others another piece's. The 59 names shared, bind poses identical
                'skiesofarcadia': [(b'se_entity_root_lakebridge_anim_lod3_vita|se_animator_broken_bridge|se_entity_broken_bridge.model',
                                    b'se_entity_root_lakebridge_anim|se_animator_broken_bridge|se_entity_broken_bridge.model')]}
# PC models whose PC-only pieces follow the nearest piece of their kind (Rails_*, Segment*, Piece_*) the Vita animates, with its visibility,
# not their nearest ancestor: the lake bridge's is its root, which stays when the bridge breaks - the pieces would hang in the air
PC_BONE_BAKE_NEAREST = {b'se_entity_root_lakebridge_anim|se_animator_broken_bridge|se_entity_broken_bridge.model'}
import pc_model as _pcm  # noqa: E402
_pcm.CMD0_BONE_MODELS.update(n[1] if isinstance(n, tuple) else n for v in PC_BONE_BAKE.values() for n in v)


def _skel_worlds(sk):
    import pc_model
    p = bytes(sk.payload)
    n = struct.unpack_from('<I', p, 0x3c)[0]
    at = struct.unpack_from('<I', p, 19 * 4)[0] + 0x4c
    par = struct.unpack_from('<%dh' % n, p, 0x60)
    def trs(e):
        x, y, z, w = e[0:4]
        tx, ty, tz = e[4:7]
        sx, sy, sz = e[8:11]
        r = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
             [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
             [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
        return [[r[0][0] * sx, r[0][1] * sy, r[0][2] * sz, tx], [r[1][0] * sx, r[1][1] * sy, r[1][2] * sz, ty],
                [r[2][0] * sx, r[2][1] * sy, r[2][2] * sz, tz], [0.0, 0.0, 0.0, 1.0]]
    W = []
    for i in range(n):
        e = struct.unpack_from('<12f', p, at + 48 * i)
        if abs(math.sqrt(sum(x * x for x in e[:4])) - 1) > 1e-2:
            raise ValueError('skeleton %08x: bind pose of bone %d not a unit rotation' % (sk.name_hash, i))
        L = trs(e)
        W.append(_m4mul(W[par[i]], L) if par[i] >= 0 else L)
    return pc_model.bone_names(sk), par, W


def _m4mul(A, B):
    return [[sum(A[i][k] * B[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _m4inv(M):  # affine
    a = [r[:3] for r in M[:3]]
    t = [M[i][3] for i in range(3)]
    det = a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0]) + \
        a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0])
    c = [[(a[(j + 1) % 3][(i + 1) % 3] * a[(j + 2) % 3][(i + 2) % 3] - a[(j + 1) % 3][(i + 2) % 3] * a[(j + 2) % 3][(i + 1) % 3]) / det
          for j in range(3)] for i in range(3)]
    ti = [-sum(c[i][k] * t[k] for k in range(3)) for i in range(3)]
    return [c[0] + [ti[0]], c[1] + [ti[1]], c[2] + [ti[2]], [0.0, 0.0, 0.0, 1.0]]


def pc_bone_bake(res, pc, track, report):
    import pc_model
    def model_skel(model):
        return next((struct.unpack_from('<I', model.payload, o)[0] for o, i in model.fixups if i >> 4 == vc.SKELETON_TYPE), None)
    for model_name in PC_BONE_BAKE.get(track, []):
        vita_name, model_name = model_name if isinstance(model_name, tuple) else (model_name, model_name)
        vm = next((r for r in res if r.type == vc.MODEL_TYPE and vita_name in bytes(r.payload)), None)
        k = next((i for i, r in enumerate(pc) if r.type == vc.MODEL_TYPE and model_name in bytes(r.payload)), None)
        if vm is None or k is None:
            report['*** PC bone bake: model missing %s' % model_name.decode()] += 1
            continue
        pm_ = pc[k]
        vsk = next((r for r in res if r.type == vc.SKELETON_TYPE and r.name_hash == model_skel(vm)), None)
        psk = next((r for r in pc if r.type == vc.SKELETON_TYPE and r.name_hash == model_skel(pm_)), None)
        if vsk is None or psk is None:
            report['*** PC bone bake: skeleton missing %s' % model_name.decode()] += 1
            continue
        an, apar, aW = _skel_worlds(psk)
        bn, _, bW = _skel_worlds(vsk)
        p = bytearray(pm_.payload)
        gpu = bytearray(pm_.gpu)
        rb = struct.unpack_from('<I', p, 12)[0]
        m = struct.unpack_from('<24I', p, rb)
        segs_at, nsph, sph_at = m[10], m[12], m[13]
        fix = dict(pm_.fixups)
        # the pieces: command 0 (bone +6, sphere +4) followed by its render command 1 (segment +4)
        o, cur, pieces = m[11], None, []
        while True:
            t, size = struct.unpack_from('<HH', p, o)
            if t == 2 or size == 0:
                break
            if t == 0:
                cur = o
            elif t == 1 and cur is not None:
                pieces.append((cur, o, struct.unpack_from('<H', p, o + 4)[0]))
            o += size
        # vertex streams (per segment group of streams): each moved piece's copy is appended to its group's streams
        sets = {}  # (stream record offsets) -> [records, data]
        for j in range(m[9]):
            ptrs = tuple(x for x in struct.unpack_from('<14I', p, segs_at + pc_model.SEG_SIZE * j)[7:10] if x)
            if ptrs not in sets:
                if any(fix.get(so + 24, 0x10) == 0 for so in ptrs):
                    break
                recs = [list(struct.unpack_from('<11I', p, so)) for so in ptrs]
                sets[ptrs] = [recs, [bytearray(gpu[w[6]:w[6] + w[3] * w[4]]) for w in recs], recs[0][3]]
        else:
            ptrs = None
        if ptrs is not None:
            report['*** PC bone bake: CPU vertex streams %s' % model_name.decode()] += 1
            continue
        if len({so for ptrs_ in sets for so in ptrs_}) != sum(len(ptrs_) for ptrs_ in sets):
            report['*** PC bone bake: a vertex stream in two stream groups %s' % model_name.decode()] += 1
            continue
        orig = sum(v[2] for v in sets.values())
        ib = struct.unpack_from('<11I', p, m[22])
        if ib[4] != 2 or m[23]:
            report['*** PC bone bake: index buffers not as expected %s' % model_name.decode()] += 1
            continue
        idx = struct.unpack_from('<%dH' % ib[3], pm_.gpu, ib[6])
        moved = 0
        near = model_name in PC_BONE_BAKE_NEAREST
        kind = lambda n: re.match(rb'[A-Za-z_]*', n).group()
        def centre(c1_, sg_, bone_):  # a piece's first run box centre, in the model's space
            v = struct.unpack_from('<3f', p, struct.unpack_from('<14I', p, segs_at + pc_model.SEG_SIZE * sg_)[5])
            return [sum(aW[bone_][r][c] * v[c] for c in range(3)) + aW[bone_][r][3] for r in range(3)]
        hosts = [(b_, centre(c1, sg, b_)) for c0, c1, sg in pieces for b_ in [struct.unpack_from('<h', p, c0 + 6)[0]]
                 if b_ >= 0 and an[b_] in bn] if near else []
        pattr, vattr = pc_model.skeleton_attributes(psk), {a_[:2] for a_ in pc_model.skeleton_attributes(vsk)}
        host_of = {}  # (PC-only bone -> the bone all its pieces follow: they share its culling sphere)
        boxes_done, spheres_done = {}, {}  # (run-box block / sphere index -> the transform it was moved by)
        for c0, c1, sg in pieces:
            bone = struct.unpack_from('<h', p, c0 + 6)[0]
            if bone < 0 or an[bone] in bn:
                continue
            j = bone
            while j >= 0 and an[j] not in bn:
                j = apar[j]
            if near:
                here = centre(c1, sg, bone)
                same = [(sum((a_ - b_) ** 2 for a_, b_ in zip(here, at_)), h_) for h_, at_ in hosts if kind(an[h_]) == kind(an[bone])]
                if same:
                    j = host_of.setdefault(bone, min(same)[1])
                    x = struct.unpack_from('<i', p, c0 + 8)[0]
                    if x >= 0 and pattr[x][:2] not in vattr:  # (its own visibility is PC-only: the host piece's, or none)
                        y = next((i_ for i_, a_ in enumerate(pattr) if a_[:2] == (an[j], b'visibility')), None)
                        if y is not None:
                            struct.pack_into('<i', p, c0 + 8, y)
                else:
                    report['*** PC bone bake: no animated piece of the kind of %s' % an[bone].decode()] += 1
            if j < 0:
                report['*** PC bone bake: no Vita ancestor for %s' % an[bone].decode()] += 1
                continue
            C = _m4mul(_m4inv(bW[bn.index(an[j])]), aW[bone])
            lin = [r[:3] for r in C[:3]]
            pt = lambda v: tuple(sum(C[r][c] * v[c] for c in range(3)) + C[r][3] for r in range(3))
            def dirn(v):
                d = [sum(lin[r][c] * v[c] for c in range(3)) for r in range(3)]
                l = math.sqrt(sum(x * x for x in d)) or 1.0
                return [x / l for x in d]
            so = segs_at + pc_model.SEG_SIZE * sg
            w = list(struct.unpack_from('<14I', p, so))
            group = sets[tuple(x for x in w[7:10] if x)]
            streams, data, count = group
            decl = struct.unpack_from('<7I', p, w[6])
            els = [struct.unpack_from('<HHBBBB', p, decl[4] + 8 * i) for i in range(decl[3])]
            used = []
            for r_ in range(w[4]):
                f, c = struct.unpack_from('<2I', p, w[5] + 0x2c * r_ + 0x18)
                used += idx[w[3] + f:w[3] + f + c]
            top = max(used)
            new_base = count
            for st, (sw, d) in enumerate(zip(streams, data)):
                d += d[w[2] * sw[4]:(w[2] + top + 1) * sw[4]]
            for v in range(top + 1):
                for s_, eo, et, ec, eu, ei in els:
                    sw, d = streams[s_], data[s_]
                    q = (new_base + v) * sw[4] + eo
                    if eu == 0 and et == vc.FLOAT_TYPE and ec >= 3:
                        struct.pack_into('<3f', d, q, *pt(struct.unpack_from('<3f', d, q)))
                    elif eu in (1, 4, 5) and ec >= 3 and et in (vc.FLOAT_TYPE, vc.HALF_TYPE):
                        fm = '<3f' if et == vc.FLOAT_TYPE else '<3e'
                        struct.pack_into(fm, d, q, *dirn(struct.unpack_from(fm, d, q)))
            group[2] = count + top + 1
            w[2] = new_base
            struct.pack_into('<14I', p, so, *w)
            # run boxes (centre, half extents) and the culling sphere (sphere centre, radius; box centre; half extents)
            sc = max(math.sqrt(sum(lin[r][c] ** 2 for r in range(3))) for c in range(3))
            def box(cen, ext):
                return pt(cen), [sum(abs(lin[r][c]) * ext[c] for c in range(3)) for r in range(3)]
            # (each run-box block and each sphere moved ONCE - 2026-12-13, owner: "rails still disappeared as i was passing by": a sphere several
            # pieces share was moved once per piece, the rails' spheres 2-4 x the bridge's offset away (sphere 91 at -1111 -55 1583, the rail at
            # -278 -14 396) and culled whenever that point left the view; [bridgeinput] owner_2140 + the bake replayed offline)
            key = tuple(round(x, 4) for row in C for x in row)
            if w[5] not in boxes_done:
                boxes_done[w[5]] = key
                for r_ in range(w[4]):
                    ro = w[5] + 0x2c * r_
                    cen, ext = box(struct.unpack_from('<3f', p, ro), struct.unpack_from('<3f', p, ro + 12))
                    struct.pack_into('<6f', p, ro, *cen, *ext)
            elif boxes_done[w[5]] != key:
                report['*** PC bone bake: run boxes shared by pieces on different bones (%s)' % model_name.decode()] += 1
            si = struct.unpack_from('<H', p, c0 + 4)[0]
            if si < nsph and si not in spheres_done:
                spheres_done[si] = key
                eo_ = sph_at + 48 * si
                sp = struct.unpack_from('<12f', p, eo_)
                cen, ext = box(sp[4:7], sp[8:11])
                struct.pack_into('<12f', p, eo_, *pt(sp[0:3]), sp[3] * sc, *cen, sp[7], *ext, sp[11])
            elif si < nsph and spheres_done[si] != key:
                report['*** PC bone bake: a culling sphere shared by pieces on different bones (%s)' % model_name.decode()] += 1
            struct.pack_into('<H', p, c0 + 6, j)
            struct.pack_into('<H', p, c1 + 6, j)
            moved += 1
        for ptrs, (recs, data, count) in sets.items():
            if count == recs[0][3]:
                continue
            for so, sw, d in zip(ptrs, recs, data):
                gpu += bytes(-len(gpu) % 16)
                sw[3], sw[6] = count, len(gpu)
                gpu += d
                struct.pack_into('<11I', p, so, *sw)
        pc[k] = vc.Resource(pm_.type, pm_.version, pm_.header, bytes(p), list(pm_.fixups), bytes(gpu))
        report['PC bone bake: %d pieces onto Vita ancestors, vertices %d -> %d (%s)' % (moved, orig, sum(v[2] for v in sets.values()),
                                                                                       model_name.decode())] += 1


def pc_rig_swap(res, pc, track, report):
    for model_name in PC_RIG_SWAP.get(track, []):
        vita_name, model_name = model_name if isinstance(model_name, tuple) else (model_name, model_name)  # (a pair: two models share the tail)

        def model_skel(model):
            return next((struct.unpack_from('<I', model.payload, o)[0] for o, i in model.fixups if i >> 4 == vc.SKELETON_TYPE), None)
        vm = next((r for r in res if r.type == vc.MODEL_TYPE and vita_name in bytes(r.payload)), None)
        pm = next((r for r in pc if r.type == vc.MODEL_TYPE and model_name in bytes(r.payload)), None)
        if vm is None or pm is None:
            report['*** PC rig swap: model missing %s' % model_name.decode()] += 1
            continue
        vsk, psk = model_skel(vm), model_skel(pm)
        k = next((i for i, r in enumerate(res) if r.type == vc.SKELETON_TYPE and r.name_hash == vsk), None)
        pskel = next((r for r in pc if r.type == vc.SKELETON_TYPE and r.name_hash == psk), None)
        if k is None or pskel is None:
            report['*** PC rig swap: skeleton missing %s' % model_name.decode()] += 1
            continue
        def rehash(r, h, sk_old=None, sk_new=None):
            q = bytearray(r.payload)
            struct.pack_into('<I', q, 0, h)
            if sk_old is not None:
                for o, i in r.fixups:
                    if i >> 4 == vc.SKELETON_TYPE and struct.unpack_from('<I', q, o)[0] == sk_old:
                        struct.pack_into('<I', q, o, sk_new)
            return vc.Resource(r.type, r.version, r.header, bytes(q), list(r.fixups), r.gpu)
        sk = vc.header_swap(pskel)
        res[k] = vc.Resource(sk.type, vc.ANDROID_VERSION, res[k].header, rehash(sk, vsk).payload, list(sk.fixups), sk.gpu)
        def anim_file(r):
            m = re.findall(rb'([\w]+\.anim)', bytes(r.payload))
            return m[-1] if m else None
        def anim_skel(r):
            return next((struct.unpack_from('<I', r.payload, o)[0] for o, i in r.fixups if i >> 4 == vc.SKELETON_TYPE), None)
        pc_anims = {anim_file(r): r for r in pc if r.type == vc.ANIM_TYPE and anim_skel(r) == psk}
        n = 0
        for i, r in enumerate(res):
            if r.type != vc.ANIM_TYPE or anim_skel(r) != vsk:
                continue
            pa = pc_anims.get(anim_file(r))
            if pa is None:
                report['*** PC rig swap: no PC animation %s' % (anim_file(r) or b'?').decode()] += 1
                continue
            a2 = vc.header_swap(pa)
            # (the PC's format-3 rotations ("smallest three", 6 bytes) as the Android decoder's S16N - tools/pc_anim.py; owner, 2026-12-17:
            # Samba Studios' houses "flipping out", characters missing - the PC animations had gone to the decoder as they were)
            import pc_anim
            a3 = pc_anim.convert_anim(a2)
            if a3 is not None:
                a2 = a3
                report['PC animations: rotations format 3 -> S16N (%s)' % track] += 1
            res[i] = rehash(vc.Resource(a2.type, vc.ANDROID_VERSION, r.header, a2.payload, list(a2.fixups), a2.gpu), r.name_hash, psk, vsk)
            n += 1
        report['PC rig (skeleton + %d animations) for %s (%s)' % (n, model_name.decode(), track)] += 1
TRACK_PC_MODELS = {
                   # Shibuya Downtown - the PC environment (owner, 2026-12-16: "Set shibuya downtown as test track and begin pc environment";
                   # analysis/shibuya_model_survey.txt): the PC's track and terrain (the Vita's baked copies under long generated names), its
                   # environment bake, the full-detail props where the Vita has _lod2 / _lod3 copies, Ristar. Trial conversion: 16 models
                   'classic_b': [(b'classic_b_track.mb_se_entity_root_track.model', b'classic_b_track.mb:se_entity_root_track.model'),
                                 (b'classic_b_terrain_area.mb_se_area_terrain.model', b'classic_b_terrain_area.mb:se_area_terrain.model'),
                                 (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
                                 (b'se_entity_root_jumpsection_b_lod2.model', b'se_entity_root_jumpsection_b.model'),
                                 (b'se_entity_root_startline_lod1.model', b'se_entity_root_startline.model'),
                                 (b'se_entity_root_cranesmall_lod3|', b'se_entity_root_cranesmall|'),
                                 (b'se_entity_root_building_a_lod3.model', b'se_entity_root_building_a.model'),
                                 (b'se_entity_root_building_e_lod3.model', b'se_entity_root_building_e.model'),
                                 (b'se_entity_root_turbine_lod2.model', b'se_entity_root_turbine.model'),
                                 (b'se_entity_root_bus_lod2.model', b'se_entity_root_bus.model'),
                                 (b'se_entity_root_jeep_lod2.model', b'se_entity_root_jeep.model'),
                                 (b'se_entity_root_delvan_lod2.model', b'se_entity_root_delvan.model'),
                                 (b'se_entity_root_catstatue_lod2.model', b'se_entity_root_catstatue.model'),
                                 (b'se_entity_root_crane_lod2.model', b'se_entity_root_crane.model'),
                                 (b'se_entity_root_ship_lod2.model', b'se_entity_root_ship_lod1.model'),
                                 b'se_entity_ristarmeshes.model',
                                 # (the full-detail children of the LOD entities swapped above - owner, 2026-12-17: "a broken/low res texture ... it shows up
                                 # later on the course but higher res and properly lit", tap 4549: boardanim_lod2's board; the first pass took the roots only)
                                 (b'se_entity_root_building_a_lod3|se_animator_boardsanim|se_entity_boardsanim1.model', b'se_entity_root_building_a|se_animator_boardsanim|se_entity_boardsanim1.model'),
                                 (b'se_entity_root_building_a_lod3|se_animator_boardsanim|se_entity_boardsanim2.model', b'se_entity_root_building_a|se_animator_boardsanim|se_entity_boardsanim2.model'),
                                 (b'se_entity_root_building_a_lod3|se_animator_boardsanim|se_entity_boardsanim3.model', b'se_entity_root_building_a|se_animator_boardsanim|se_entity_boardsanim3.model'),
                                 (b'se_entity_root_building_e_lod3|se_animator_boards_e|se_entity_boards_e.model', b'se_entity_root_building_e|se_animator_boards_e|se_entity_boards_e.model'),
                                 (b'se_entity_root_boardanim_lod2.model', b'se_entity_root_boardanim.model'),
                                 (b'se_entity_root_boardanim_lod2|se_animator_boardanim|se_entity_boardanim.model', b'se_entity_root_boardanim|se_animator_boardanim|se_entity_boardanim.model'),
                                 (b'se_entity_root_busstationfence_a_lod2.model', b'se_entity_root_busstationfence_a.model'),
                                 (b'se_entity_root_catstatue_lod2|se_animator_catstatuehand|se_entity_catstatuehand.model', b'se_entity_root_catstatue|se_animator_catstatuehand|se_entity_catstatuehand.model'),
                                 (b'se_entity_root_crane_lod2|se_animator_crane|se_entity_cranetop|se_entity_cranetop1.model', b'se_entity_root_crane|se_animator_crane|se_entity_cranetop|se_entity_cranetop1.model'),
                                 (b'se_entity_root_crane_lod2|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech.model', b'se_entity_root_crane|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech.model'),
                                 (b'se_entity_root_crane_lod2|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech|se_entity_cranechain.model', b'se_entity_root_crane|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech|se_entity_cranechain.model'),
                                 (b'se_entity_root_crane_lod2|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech|se_entity_cranelogs.model', b'se_entity_root_crane|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech|se_entity_cranelogs.model'),
                                 (b'se_entity_root_crane_lod2|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech|se_entity_cranelogs|se_entity_cranehook.model', b'se_entity_root_crane|se_animator_crane|se_entity_cranetop|se_entity_cranetop1|se_entity_cranemech|se_entity_cranelogs|se_entity_cranehook.model'),
                                 (b'se_entity_root_destructiblebanner_lod1|se_animator_sign_break|se_entity_sign_break.model', b'se_entity_root_destructiblebanner|se_animator_sign_break|se_entity_sign_break.model'),
                                 (b'se_entity_root_jumpsection_b_lod2|se_animator_boardsanim|se_entity_boardsanim.model', b'se_entity_root_jumpsection_b|se_animator_boardsanim|se_entity_boardsanim.model'),
                                 (b'se_entity_root_jumpsection_b_lod2|se_animator_boardsanim|se_entity_boardsanim|se_entity_boardsanim3.model', b'se_entity_root_jumpsection_b|se_animator_boardsanim|se_entity_boardsanim|se_entity_boardsanim3.model'),
                                 (b'se_entity_root_jumpsection_b_lod2|se_animator_boardsanim|se_entity_boardsanim|se_entity_boardsanim4.model', b'se_entity_root_jumpsection_b|se_animator_boardsanim|se_entity_boardsanim|se_entity_boardsanim4.model'),
                                 (b'se_entity_root_jumpsection_b_lod2|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details14.model', b'se_entity_root_jumpsection_b|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details14.model'),
                                 (b'se_entity_root_jumpsection_b_lod2|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details_a1.model', b'se_entity_root_jumpsection_b|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details_a1.model'),
                                 (b'se_entity_root_jumpsection_b_lod2|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details_a2.model', b'se_entity_root_jumpsection_b|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details_a2.model'),
                                 (b'se_entity_root_jumpsection_b_lod2|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details_a3.model', b'se_entity_root_jumpsection_b|se_animator_boardsanim|se_entity_boardsanim|se_entity_light_details_a3.model'),
                                 (b'se_entity_root_startline_lod1|se_animator_startline1|se_entity_startline.model', b'se_entity_root_startline|se_animator_startline1|se_entity_startline.model'),
                                 (b'se_entity_root_turbine_lod2|se_animator_turbinefans|se_entity_turbinefan_a.model', b'se_entity_root_turbine|se_animator_turbinefans|se_entity_turbinefan_a.model'),
                                 (b'se_entity_root_turbine_lod2|se_animator_turbinefans|se_entity_turbinefan_b.model', b'se_entity_root_turbine|se_animator_turbinefans|se_entity_turbinefan_b.model'),
                                 (b'se_entity_root_turbine_lod2|se_animator_turbinefans|se_entity_turbinefan_c.model', b'se_entity_root_turbine|se_animator_turbinefans|se_entity_turbinefan_c.model'),
                                 # (the PC-only subway tunnel / track construction, through add_pc_extra_models' stand-ins)
                                 (b'tunnelsaart_entity.mb:se_entity_tunnel.model', b'tunnel_entity.mb:se_entity_root_tunnel.model'),
                                 (b'trackconstr_entity.mb:se_entity_trconx.model', b'se_entity_root_track|se_entity_trackconstruction_noshadow.model')],
                   'seasidehill2': [b'se_entity_mine.model', b'se_entity_disc_a.model', b'se_entity_orca.model',
                                    b'se_entity_squid_mesh.model', b'se_entity_bigfish.model',
                                    (b'se_entity_afterburn_bakeddefinition_vegetation.model',
                                     b'se_entity_bakeddefinition_vegetation.model', {'pos_as_uv1': True}),
                                    # (the PC environment treatment, step 1 - owner, 2026-12-09: "set ocean view as the new test track and
                                    # begin pc environment treatment"; analysis/ov_model_survey.txt: same-name props the PC has larger, KB
                                    # Vita / PC - Big 42 / 141, Chao 23 / 96, crab 55 / 228, Ristar 106 / 215, stingray 7 / 15, stone
                                    # platforms 79 / 303, ground 59 / 94. Generic furniture (medal, wisps, capsule glass) kept, as AfterBurner)
                                    b'se_entity_bigthecat_meshes.model', b'se_entity_chaomeshes.model', b'se_entity_crab.model',
                                    b'se_entity_ristarmeshes.model', b'se_entity_stingray.model', b'se_entity_stone_platforms.model',
                                    b'se_entity_ground.model',
                                    # (step 2 - owner, 2026-12-09: "Full PC geometry": the PC's track, area and environment, lit at run time as
                                    # the PC's - no lightmap, one UV set; the Vita's are lightmapped (UV set 1). As Burning Rangers' areas)
                                    b'mb_se_entity_root_seasidehill_track.model', b'mb_se_area_seasidehill.model',
                                    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model')],
                   'panzerdragoon': [b'se_entity_bluedragon.model', b'se_entity_centipede.model', PC_VEGETATION,
                                     # (the PC environment treatment - owner, 2026-12-12: "Ocean View is complete. Set Dragon Canyon as the new test
                                     # track and begin pc environment"; analysis/dc_model_survey.txt, KB Vita / PC: the track 176 / 1406, the
                                     # collapsing scaffold bridge 770 / 1336, base wing 78 / 223, Goleg 29 / 115, decals 13 / 69; the PC's own
                                     # environment (6.3 / 6.8 MB) and cave bakes and crash sites / spiral fence under the Vita's names. Kept Vita:
                                     # the Shelcoof (owner, 2026-11-19), Ristar (that note: the PC's smaller here), generic furniture (capsules,
                                     # medal, wisps), as Ocean View. Lit at run time - no lightmap, one UV set)
                                     # (the track and the collapsing scaffold bridge stay the PC's - owner, 2026-12-12: "why are we reverting things" - the
                                     # holes (taps 4290 / 9315: the road not drawn) and the bridge (frozen mid-collapse) to be fixed forward)
                                     b'mb_se_area_root_track.model', b'se_entity_scaffoldbridge_anim.model', b'se_entity_basewing.model',
                                     b'se_entity_goleg.model', b'se_entity_decals_def_instances.model',
                                     (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
                                     (b'se_entity_afterburn_bakeddefinition_cave.model', b'se_entity_bakeddefinition_cave.model'),
                                     (b'mb_se_entity_root_crashsite_a_root.model', b'se_entity_root_crashsite_a_root.model'),
                                     (b'mb_se_entity_root_crashsite_b.model', b'se_entity_root_crashsite_b.model'),
                                     (b'mb_se_entity_root_spiralfence.model', b'se_entity_root_spiralfence.model')]}
# ... and the PC's vegetation bake on the other tracks whose PC bake is larger than the Vita's (owner, 2026-11-23: "roll out
# foliage to other courses"; analysis/vegetation_survey.txt). Same mapping as Ocean View. Its palms' versions are picked by
# the bake's own per-sector bitfields (CmdSetupInstancesPvs) - no runtime workaround. Left out: Shinobi (the Vita splits its
# trees into seasonal models), NiGHTS (another structure: bakeddefinition_trees), House of the Dead / Golden Axe / All-Star
# Finale (the Vita's bake as large or larger).
# (Sky Sanctuary out again - owner, 2026-11-29: "foliage pop in a lot and some floating foliage on what im assuming is objects in
# the pc version"; captures 7692 / 7793: a pillar's vines from scraps to full in 100 frames, 9620: a vine clump in the air -
# its PC bake dresses PC-only structures and picks pieces by the PC's sectors: the Vita's own vegetation back)
for _t in ('monkeyball', 'billyhatcher', 'burningrangers', 'jetsetradio', 'outrun', 'skiesofarcadia'):
    TRACK_PC_MODELS.setdefault(_t, []).append(PC_VEGETATION)
# AfterBurner's props in PC quality (owner, 2026-11-28: "afterburner is a fairly small course ... could we do a full pc model
# swap"): the models of the same name the PC has larger (KB Vita / PC) - carrier furniture 483 / 564, road barriers 270 / 317,
# Ristar 103 / 210, helicopter 71 / 254, hovercraft 64 / 546, sub pieces 48 / 257, jets 37-42 / 188-192. The environment bake
# (PC 10.3 MB, another structure) and the PC's separate ship models (superstructure, cruiser, battleship) are a later step.
# Burning Rangers' start whale (owner, 2026-12-01: "replace the whale at the start with the pc model"): the Vita's is its LOD 3
# (root_whale_a_lod3, 8.7 KB of geometry) - the PC's root_whale_a_pc (159 KB, whaledarker diffuse / normal / specular) under the
# Vita's hash; and its holder (root_whaleholder_lod2 8 KB -> root_whaleholder 40 KB). Both rigid, one / two segments.
TRACK_PC_MODELS.setdefault('burningrangers', []).extend([
    (b'se_entity_root_whale_a_lod3.model', b'se_entity_root_whale_a_pc.model'),
    (b'se_entity_root_whaleholder_lod2.model', b'se_entity_root_whaleholder.model'),
    # the PC's area models (owner, 2026-12-01, capture 7689 vs the PC clip at 1:25: the room "so different" - white, flat walls):
    # the Vita bakes the track's 13 areas into separate lightmapped models beside the environment (afterburn_bakeddefinition_
    # <area>), drawn on top of the PC environment and re-lit at run time (prog 496: the Vita lightmap kdea74ebe + sun + lamps);
    # the PC's own of the same name, lit at run time like its environment (its se_entityshadow_ copies are shadow casters: left out)
] + [(b'se_entity_afterburn_bakeddefinition_assets_default_levels_burningrangers_scenes_%s.mb' % a,
      b'se_entity_bakeddefinition_assets_default_levels_burningrangers_scenes_%s.mb' % a)
     for a in (b'engineeringroom_area', b'lab_a_area', b'lab_b_area', b'lab_c_area', b'outersegment_area', b'subwalls_area',
               b'centralsection_area', b'airlock_area', b'domestructure_area', b'burningrangers_area', b'atrium_area',
               b'corridorswater_area', b'exoskeleton_area')] + [
    # ... and the tunnels (owner, same day: "the glass tunnels still seem like the low quality Vita ones", capture 9618 vs the PC
    # clip at 1:45): the Vita's reduced se_area_glasstubes_lod3 / se_area_centraltube_lod2 -> the PC's full ones (1.75 / 0.81 MB)
    (b'glasstubes_area.mb:se_area_glasstubes_lod3.model', b'glasstubes_area.mb:se_area_glasstubes.model'),
    (b'centraltube_area.mb:se_area_centraltube_lod2.model', b'centraltube_area.mb:se_area_centraltube.model'),
    # (the PC's glass / glass tubes / start tanks, added as copies of the corridor lights: add_pc_world_models)
    (b'se_entity_root_glass_pc_saart_x01.model', b'se_entity_glass.model'),
    (b'se_entity_root_glasstube_pc_saart.model', b'se_entity_glass_tube.model'),
    (b'se_entity_root_starttanks_pc_x001.model', b'se_entity_starttanks.model'),
    # the tank creatures (owner, 2026-12-04: "proceed with creatures" - the Vita's dolphin 6.9 KB / jellyfish 30 KB against the PC's 49 / 115)
    (b'se_entity_dolphin.model', b'se_entity_dolphin.model'),
    (b'se_entity_jellyfish.model', b'se_entity_jellyfish.model'),
    # the remaining same-name set pieces (owner, 2026-12-04: "swap in remaining pc parts" - the shipped scene still had the Vita's: the
    # animated claw / airlock / fans / lift / body / bob, the start line with the PC's grid hologram (PC frame 356), the start gates
    # (the Vita's L1 / L3 reduced), the per-lap track bakes, debris, barriers, boards, Ristar)
    (b'se_entity_airlockanim.model', b'se_entity_airlockanim.model'),
    (b'se_entity_claw.model', b'se_entity_claw.model'),
    (b'se_entity_body.model', b'se_entity_body.model'),
    (b'se_entity_bob.model', b'se_entity_bob.model'),
    (b'se_entity_fan.model', b'se_entity_fan.model'),
    (b'se_entity_fan1.model', b'se_entity_fan1.model'),
    (b'se_entity_enggfan.model', b'se_entity_enggfan.model'),
    (b'se_entity_lift_a.model', b'se_entity_lift_a.model'),
    (b'se_entity_ristarmeshes.model', b'se_entity_ristarmeshes.model'),
    (b'se_entity_startgate_l2.model', b'se_entity_startgate_l2.model'),
    (b'se_entity_startgate_l1_lod2.model', b'se_entity_startgate_l1.model'),
    (b'se_entity_startgate_l3_lod2.model', b'se_entity_startgate_l3.model'),
    (b'se_entity_root_startline.model', b'se_entity_root_startline.model'),
    (b'se_entity_outerglassred.model', b'se_entity_outerglassred.model'),
    (b'se_entity_root_barrier_baselod2.model', b'se_entity_root_barrier_baselod2.model'),
    (b'se_entity_root_barrier_base_lod1.model', b'se_entity_root_barrier_base.model'),
    (b'se_entity_root_debris_a_lod1.model', b'se_entity_root_debris_a.model'),
    (b'se_entity_root_debris_walls.model', b'se_entity_root_debris_walls.model'),
    (b'se_entity_root_labdebris_a.model', b'se_entity_root_labdebris_a.model'),
    (b'se_entity_root_labdebris_b.model', b'se_entity_root_labdebris_b.model'),
    (b'se_entity_root_walkwayjump_b.model', b'se_entity_root_walkwayjump_b.model'),
    (b'se_entity_electronicboard_b.model', b'se_entity_electronicboard_b.model'),
    (b'se_entity_electronicboard_c.model', b'se_entity_electronicboard_c.model'),
    (b'se_entity_root_water_flow_a.model', b'se_entity_root_water_flow_a.model'),
    (b'se_entity_bakeddefinition_lap_1_track.model', b'se_entity_bakeddefinition_lap_1_track.model'),
    (b'se_entity_bakeddefinition_lap_2_track.model', b'se_entity_bakeddefinition_lap_2_track.model'),
    (b'se_entity_bakeddefinition_lap_3_track_alt.model', b'se_entity_bakeddefinition_lap_3_track_alt.model'),
    # (the PC's track surface bake was tried 2026-12-01 - owner: "looks fairly the same", and the light pop-in "really bad again":
    # capture 1465, the floor drawn by prog 533 as world-space probe-lit geometry with 8 lamps chosen around the camera - every
    # lamp change showed on the road under the PC balance's low ambient. The Vita's lightmapped surface kept.)
    # PC environment, step 1 (owner, 2026-12-01: "burning rangers is a good choice ... a lot of geometry and lights"): the PC's
    # environment bake under the Vita's, and the PC's track surface back with it - both lit at run time, their lamps now from
    # the lamp grid in the object shaders (patch_kart_lights_vs), not chosen around the camera
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    (b'se_entity_afterburn_bakeddefinition_track_surface.model', b'se_entity_bakeddefinition_track_surface.model'),
    # the submarines (owner, 2026-12-01: "swap the submarines to the pc models"): same names, PC / Vita geometry - sub 274 / 67 KB,
    # subcanister 17 / 4.5, subcrane_a_holder 74 / 16
    b'se_entity_sub.model', b'se_entity_subcanister.model', b'se_entity_subcrane_a_holder.model'])
TRACK_PC_MODELS['afterburner'] = [b'se_entity_root_carrierfurnitureenemy_b_3ds.model', b'se_entity_root_roadbarrier_a_3ds.model',
                                  b'se_entity_ristarmeshes.model', b'se_entity_helicopter.model', b'se_entity_root_hovercraft.model',
                                  b'se_entity_subbits.model', b'se_entity_jets_enemy_vform_a.model', b'se_entity_jet_takeoff_a.model',
                                  b'se_entity_jet_takeoff_b.model',
                                  # step 2 (owner, 2026-11-28: "start on after burner"): the PC's environment bake (10.3 MB, hash
                                  # d587c3c0) under the Vita's (5.4 MB, b25adf2c). The Vita's assets (86b5a9cb) and cruisers
                                  # (023e8793) bakes stay for now - the PC has its ships as separate models; any overlap shows
                                  # as z-fighting and that Vita bake is then dropped.
                                  (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
                                  # round 2: the carrier's superstructure, the Vita's LOD 2 (232 KB) -> the PC's full one (755 KB)
                                  (b'se_entity_root_carriersuperstruct_a_lod2.model', b'se_entity_root_carriersuperstruct_a.model'),
                                  # the second ship's building (add_second_ship_building's copy) -> the PC's _c
                                  (b'se_entity_root_carriersuperstruct_c_lod2.model', b'se_entity_root_carriersuperstruct_c.model'),
                                  # the battleships (PC_PLACED_MODELS' stand-in name)
                                  (b'se_entity_root_battleship_saart_x01_lod2.model', b'se_entity_root_battleship.model'),
                                  (b'se_entity_root_cruiserenemy_saart01_lod2.model', b'se_entity_root_cruiserenemy.model'),
                                  # the full conversion (owner, 2026-12-04: "Set Afterburner as the next test track ... do a full
                                  # conversion"): the remaining same-name / LOD-named models still shipped as the Vita's
                                  (b'se_entity_cargo_plane_a.model', b'se_entity_cargo_plane_a.model'),
                                  (b'se_entity_cargo_plane_b.model', b'se_entity_cargo_plane_b.model'),
                                  (b'se_entity_enemy_copter.model', b'se_entity_enemy_copter.model'),
                                  (b'se_entity_enemy_coptera.model', b'se_entity_enemy_coptera.model'),
                                  (b'se_entity_enemy_copterb.model', b'se_entity_enemy_copterb.model'),
                                  (b'se_entity_jets_vform_a.model', b'se_entity_jets_vform_a.model'),
                                  (b'se_entity_lightsanim.model', b'se_entity_lightsanim.model'),
                                  (b'se_entity_ocean_rim.model', b'se_entity_ocean_rim.model'),
                                  (b'se_entity_outerglassred.model', b'se_entity_outerglassred.model'),
                                  (b'se_entity_radars.model', b'se_entity_radars.model'),
                                  (b'se_entity_startgate.model', b'se_entity_startgate.model'),
                                  (b'se_entity_root_startgate_lod1.model', b'se_entity_root_startgate.model'),
                                  # The hovercraft's static detail levels -> the PC's static hovercraft, named by its scene path (owner,
                                  # 2026-12-05: fans "octagons instead of circles"). The PC has two se_entity_root_hovercraft.model: the
                                  # animated hcraft_a (skeleton; the first by name) and this one (no skeleton, as lod2 / lod3) - the
                                  # bare name took the animated one into the skeleton-less slots and the ships drew nothing ("many
                                  # invisible ships")
                                  (b'se_entity_root_hovercraft_lod2.model', b'hovercraft_entity.mb:se_entity_root_hovercraft.model'),
                                  (b'se_entity_root_hovercraft_lod3.model', b'hovercraft_entity.mb:se_entity_root_hovercraft.model'),
                                  ]


# Their shine (owner, 2026-11-19: "the new models all seem very shiny / glossy ... specular highlights"; capture 10576, the squid:
# gSpecularParams 1, 3, 64, 24 and gReflectionParams 2, 0, 3 - the PC's values, for its own renderer; the Vita's versions have
# a plain specular only): highlight strength (gSpecularParams y; the orca's is 20) and sky reflection strength (gReflectionParams z)
# ... and their colour multiplier at most 1 (owner, 2026-11-19, mobile screenshots: the squid's mottled skin and the mines' wear
# visible there, ours smooth and 'glossy' - the PC's gColourMul 2, 1.2, 1.2 (stone discs 2.5) for its own exposure; the Vita's
# versions 1, 1, 1: capture 10016 squid red 1.15, clipped flat). The shine scaling above changed nothing visible (LIGHT DEBUG
# NO SHINE test) but stays: the PC values were meant for the PC renderer.
# (ceilings, owner 2026-11-20: the PC dragon "the same glossy / wet issue" - its rim strength is 3 (squid 1.2, so x 0.25 left
# 0.75), the centipede's reflection 8 (squid 3): the squid's settled values, rim 0.3 and reflection 1.2, are now the most)
# (highlight at most 1, was 2: owner's capture 2049 - the dragon's limbs streaked white, its highlight broad (power 16) at
# 5 x 0.35 = 1.75; the squid's settled 1.05)
PC_SHINE_PC_VALUES = {'monkeyball'}  # (PC track materials shipped with the PC's own shine constants, no TRACK_PC_SHINE caps)
TRACK_PC_SHINE = {'gSpecularParams': {1: (0.35, 1.0)}, 'gReflectionParams': {2: (0.4, 1.2)},  # (x 0.35, at most 1)
                  'gColourMul': {0: (1.0, 1.0), 1: (1.0, 1.0), 2: (1.0, 1.0)},
                  # ... and a faint Fresnel rim (owner: "gloss remains"; capture 1961, squid prog 439: pow(|1 - N.V|, 6) x 1.2 blends
                  # the surface to gFresnelColour 0.1, 1, 0.8 and adds it - finger 1.00 / 0.65 / 0.65 on the red; the Vita's have
                  # none). Zeroed first; owner, same day: "don't zero it, just reduce it so it looks natural": a quarter
                  'gFresnelParams': {1: (0.25, 0.3), 2: (0.25, 0.3)}}
# ... and less again for single materials (owner, 2026-12-01: Dragon Canyon's dragon "still glossy" - capture 15568, prog 452:
# highlight 1 at power 16, rim 0.3 to its colour, reflection 0.26 - broad white streaks along the dark limbs; the Vita's
# dragon has a faint plain highlight only): a third of the highlight, a third of the rim, no sky reflection
TRACK_PC_SHINE_BY_MATERIAL = {b'bluedragon_pc.material': {'gSpecularParams': {1: (0.35, 0.35)}, 'gReflectionParams': {2: (0.0, 0.0)},
                                                          'gColourMul': {0: (1.0, 1.0), 1: (1.0, 1.0), 2: (1.0, 1.0)},
                                                          'gFresnelParams': {1: (0.25, 0.1), 2: (0.25, 0.1)}}}


# Self-lit PC materials keep their colour multiplier above 1 (owner, 2026-12-03, Burning Rangers vs the PC clip frame 660: the
# pillars' cyan light strips absent, floor LEDs off - selflitplillar's gColourMul 1 / 15 / 50 arrived as 1 / 1 / 1, br_light_b
# 0 / 20 / 0 as 0 / 1 / 0, frameglow 0.05 / 2 / 25 as 0.05 / 1 / 1: their glow is that multiplier; the cap at 1 was for lit
# PC models). The constant-colour (unlit) shaders, on these tracks
PC_SELF_LIT_FULL_COLOUR = {'burningrangers', 'starlightcarnival'}  # (+ Galactic Parade - owner, 2026-12-20: the plasma beams "very thin ... missing an
# effect" vs PC 109701-109729: plasmabeams.material (constcolour_animwaves_d) gColourMul 100 100 100 on the PC, drawn at 1 - capped)


# ... and by name, after the cap (owner, 2026-12-04: the start room's "tiny spotlights" brighter - burningrangers_light, 12 2 1 on the
# small round wall fixtures, capture 2491)
PC_SELF_LIT_GAIN = {'burningrangers': {'burningrangers_light.material': 4.0}}  # (2 until 2026-12-04 - owner: the tiny spotlights "still dim")
PC_SELF_LIT_CAP = 20.0  # (12 until 2026-12-04 - owner: "can we make the cores brighter?") (6 for the add-on of 2026-12-04 02:4x: "blue but need to be brighter", no glow - scene luminance ~1.5)


SHINOBI_PC_COLOURS = {b'mountfuji_spring': (9.0, 7.0, 7.0), b'mountfuji_summer': (7.5, 9.0, 10.0), b'mountfuji_autumn': (8.0, 5.0, 4.5),
                      b'distantland_spring': (7.0, 7.0, 8.0), b'distantland_summer': (8.0, 8.5, 8.0), b'distantland_autumn': (10.0, 7.0, 8.0),
                      b'cherryblossom_face_sway_shinobi': (1.5, 1.5, 1.3), b'cherryautumn_face_sway_shinobi': (1.2, 1.0, 1.0)}


def pc_litsphere_srgb(m):
    """Whether a PC blinnparallaxfresnellitsphere_dnse material reads gLitSphere (its 4th texture, slot 3) gamma-decoded."""
    p = bytes(m.payload)
    # (crystal_c, the orange crystals - owner, 2026-12-23: "the orange ones arent lit either": its flag says decoded, the PC clip does not. Exposed red
    # dark / middle / bright: decoded 0.48 0.70 1.60 (ours measured 0.4 0.8 2.0), raw 1.11 1.83 3.41, the PC 0.8-1.1 1.1-2.0 1.9-5.1; the lamps add 0.04)
    if b'crystal_c' in p:
        return False
    w = [struct.unpack_from('<I', p, o)[0] for o in range(0x3f8, min(len(p) - 3, 0x404), 4)]  # hash, slot, flags
    if len(w) < 3 or w[1] != 3 or not w[2] & 0x400:
        raise SystemExit('lit sphere binding not where expected: %s' % [hex(x) for x in w])
    return bool(w[2] & 0x40000)


PC_RAW_GLOW = {'classic_c', 'allstarfinale'}


def pc_raw_glow(m):
    """Whether a lit PC material reads its gEmissiveTexture raw: bit 0x40000 (gamma decode) of that slot's binding (hash, slot, flags) off."""
    q = bytes(m.payload)
    if b'gEmissiveTexture' not in q or b'gAlbedoTexture' not in q:
        return False
    slot = re.findall(rb'g\w+Texture|gLitSphere\w*|gReflection\w*', q).index(b'gEmissiveTexture')
    for a, i in m.fixups:
        if i >> 4 == vc.TEXTURE_TYPE and a + 12 <= len(q):
            _, s, w = struct.unpack_from('<3I', q, a)
            if s == slot:
                return not w & 0x40000
    return False


def track_pc_shine(m, track=None):
    """The shine scaling for a PC track material: TRACK_PC_SHINE_BY_MATERIAL by name, else TRACK_PC_SHINE."""
    v = next((v for n, v in TRACK_PC_SHINE_BY_MATERIAL.items() if n in m.payload), TRACK_PC_SHINE)
    # (Ocean View's Ristar, the PC model since 2026-12-09: his star body glowing again - owner, 2026-12-11: "ristar Lost his glow. Make
    # sure it's just his body, the star part that gets HDR glow": the Vita patch's star-yellow gColourAdd (vita_convert CONSTANT_PATCHES
    # 'ristarbody3.material' - >= 0.5 makes gl_shadows tag it emissive: bloomed, unshadowed) on the PC material; the pod / flag / base as
    # they are)
    # (every track with the PC Ristar - owner, 2026-12-11: "add ristar fix to pc environment Process and add it to afterburner and burning rangers")
    # (Samba Studios' PC sky - owner, 2026-12-17, tap 1604: dark, gColourMul capped to 1 by TRACK_PC_SHINE: the PC's 1.6 1.6 4 (linear) in
    # display terms, ^(1 / 2.2), uncapped - the PC float texture likewise (pc_track_models, gamma 2.2))
    if track == 'samba' and b'samba_sky.mb:sky_diff_mat.material' in m.payload:
        g = 1.0 / 2.2
        return {'gColourMul': {0: ('=', 1.6 ** g), 1: ('=', 1.6 ** g), 2: ('=', 4.0 ** g)}}
    # (Galactic Parade's PC dance floor - owner, 2026-12-20: "the room is still too bright", tap 1201 on the lit disco floor: drawn with gColourMul 5
    # (the Vita-era x5 COLOUR_SCALE of 2026-11-17 over the PC cap of 1), the PC's discodancefloor (constcolour_animtiles_d) has 2 - in linear light,
    # so 2 ^ (1 / 2.2) here as the other PC glow values (DC's machines, Samba's sky); no x5)
    # (Sky Sanctuary's Death Egg - owner, 2026-12-21: "Death Egg in distance too washed out": its PC multipliers are linear light, 0.5 / 0.3 on
    # the plates and gUnlitMul 10 10 1000 / 1000 50 10 on the light band and lamps, rollingfloor_b 20: ^(1 / 2.2) here, the self-lit ones at
    # the track's PC exposure 0.3 over our 1.3)
    if track == 'skysanctuary' and re.search(rb'(metalplate_\w+|rollingfloor_b_blinnunlit)\.material', m.payload):
        n = re.search(rb'(metalplate_[a-z]|rollingfloor_b)_', m.payload).group(1)
        g = (0.3 if n in (b'metalplate_i', b'metalplate_f') else 0.8 if b'_blinnunlit' in m.payload else 0.5) ** (1.0 / 2.2)
        u = {b'metalplate_e': (10.0, 10.0, 1000.0), b'metalplate_d': (1000.0, 50.0, 10.0), b'rollingfloor_b': (20.0, 20.0, 20.0)}.get(n)
        v = dict(v, gColourMul={k: ('=', g) for k in range(3)})
        if u:
            v['gUnlitMul'] = {k: ('=', (u[k] * 0.3 / 1.3) ** (1.0 / 2.2)) for k in range(3)}
        return v
    # (Seasonal Shrines' unlit Fuji and distant land, the PC's own colours per season: linear light, at the PC's exposure 0.7 over our 1.3 - its
    # ToneMapper's maximum; the sky in the footage 3330 - 3510 s, tone curve undone, is its texture x 10 x 0.6 - 0.9. The cherry leaves'
    # tints linear too)
    if track == 'shinobi':
        n = re.search(rb'(mountfuji_\w+|distantland_\w+|cherry\w+_face_sway_shinobi)\.material', m.payload)
        g = n and SHINOBI_PC_COLOURS.get(n.group(1))
        if g:
            k_ = 1.0 if n.group(1).startswith(b'cherry') else 0.7 / 1.3
            return dict(v, gColourMul={c: ('=', (g[c] * k_) ** (1.0 / 2.2)) for c in range(3)})
        # (owner, 2026-12-22: statues without their metal, weak sun: the metal family keeps the PC's own constants, linear, for the runtime's
        # patch_statue_fs; the ground and rocks (detailblinn_ddnns) their colour multiplier, 1.2 linear, capped at 1 until now)
        if b'blinnfresnel_detail_ddnse' in m.payload:
            return {}
        if b'detailblinn_ddnns' in m.payload:
            return dict(v, gColourMul={c: ('pow', 1.0 / 2.2) for c in range(3)})
    # (Adder's Lair - owner, 2026-12-23: "tapped ground, too teal": the PC multiplies its roads by a warm 2.2 1.9 1.8, its rock and tunnels by 1.6, the
    # bricks and towers by 2 - 3, the statues 0.6 1 1, in linear light; capped at 1 here, the green sky light alone was left. The metal family the
    # PC's own constants, linear (patch_statue_fs), every other lit one encoded, as Seasonal Shrines)
    if track == 'goldenaxe':
        if b'blinnfresnel_detail_ddnse' in m.payload:
            return {}
        if b'constcolour' not in m.payload and b'carpaint' not in m.payload:
            return dict(v, gColourMul={c: ('pow', 1.0 / 2.2) for c in range(3)}, gColourAdd={c: ('pow', 1.0 / 2.2) for c in range(3)})
    if track == 'starlightcarnival' and b'discodancefloor.material' in m.payload:
        g = 2.0 ** (1.0 / 2.2)
        return {'gColourMul': {0: ('=', g), 1: ('=', g), 2: ('=', g)}}
    if b'ristarbody3.material' in m.payload:
        return {'gColourAdd': {0: ('=', 0.55), 1: ('=', 0.42), 2: ('=', 0.08)}}
    # (the jellyfish's glow - jfish_*: gColourMul 400 100 1 on the glow texture - the PC's own values, uncapped, as the Vita copy had
    # them: owner, 2026-12-04, "jellfish lost their orange glow" after the PC model swap)
    if track in PC_SELF_LIT_FULL_COLOUR and re.search(rb'jfish_\w+\.material', m.payload):
        return {}  # (no scaling at all: TRACK_PC_SHINE's gSpecularParams.y x 0.35 dimmed the unlit glow - shipped b0 1 0.35 64 64 vs the Vita's 1 1)
    # (Dragon Canyon's PC ground / rock materials keep the PC's colour multiplier - 2026-12-13, owner: the start ground "still doesnt seem to be
    # getting sun", dull against PC 5:57: canyon_d_01_area_waterline's gColourMul is 1.3 on the PC (the cap at 1 was set for Ocean View's
    # glossy props, the squid); the PC's detaillambert pixel shader (05631500_ps, from the .gpu.spc) multiplies the lit colour by it)
    # (... and the cave machines' glow - ancientmachine_*_animwave: gColourMul 1 4 20 on runeglow_diff, + 0 0.15 5 - the PC's own, uncapped
    # as the jellyfish's: owner, 2026-12-14, the cave statues' "blue strip of light ... not glowing. just looks like a texture"; tap 2855:
    # the strip drawn with gColourMul 1, the added blue alone (0 0.1 2.5), against the PC's cyan-blue glow (frame 21850))
    if track == 'panzerdragoon' and re.search(rb'ancientmachine_\w+\.material', m.payload):
        # (in display terms - the PC's are linear light: x ^(1 / 2.2), so our final pass's ^2.2 gives the PC's own linear values back - as
        # gDiffuseColour on the racers. Owner, 2026-12-14: "strips have a bloom now but no core so the blue is too dark" vs PC 21770's cyan-white
        # cores - the linear 1 4 20 / 0 0.15 5 taken as display values became (x 20)^2.2 in blue and next to nothing in red / green)
        # (x DC_GLOW_EXPOSURE in linear light: the PC's auto exposure lifts the dark cave several times, ours is fixed (HostConfig::
        # auto_exposure off) - owner, 2026-12-14: with the PC's values alone "the bloom actually seems gone now but the texture itself looks
        # better and is animating properly"; 4 to start, by eye)
        g, e = 1.0 / 2.2, DC_GLOW_EXPOSURE
        return {'gColourMul': {0: ('=', (1.0 * e) ** g), 1: ('=', (4.0 * e) ** g), 2: ('=', (20.0 * e) ** g)},
                'gColourAdd': {0: ('=', 0.0), 1: ('=', (0.15 * e) ** g), 2: ('=', (5.0 * e) ** g)}}
    if track == 'panzerdragoon' and re.search(rb'(_area_waterline|_area\.dae|cavemouth_\d+_waterline|rock_\w*detail\w*|canyonarch_\w+)\.material', m.payload):
        v = {k: x for k, x in v.items() if k != 'gColourMul'}
    if track == 'billyhatcher':
        # (owner, 2026-12-23: "blue chains. cave colors and lighting completely wrong". The ice (blinnparallaxfresnellitsphere_dnse): the PC's own
        # constants, linear, for the runtime's PC formula; w = -1 marks its gRefractionParams as the parallax's. The chain and gold egg
        # (metalshader_dnse, which multiplies by gColourMul twice, PC and mobile): the chain's 2 3 -5 had its red and green capped at 1 and the -5
        # squared to 25 in display values; the PC's 4 9 25 is linear light)
        if b'blinnparallaxfresnellitsphere_dnse' in m.payload:
            # (w = -2: the reflection image read as it is, not gamma-decoded - bit 0x40000 of its texture binding, the word 2 after its hash: on for
            # every colour map and ice_refrev, off for normal / specular maps and the crystals' icecrystal_ref. Owner, 2026-12-23: "The crystals are
            # not glowing": decoded, 0.38 was 0.12, half the PC's glow)
            return {'gRefractionParams': {3: ('=', -1.0 if pc_litsphere_srgb(m) else -2.0)}}
        for n, c in ((b'metalchain.material', (2.0, 3.0, 5.0)), (b'gold_egg_a.material', (0.8, 0.35, 0.05))):
            if n in m.payload:
                return dict(v, gColourMul={k: ('=', c[k] ** (1.0 / 2.2)) for k in range(3)})
    # (Dream Valley's painted sky - owner, 2026-12-23: "fix the blown-out sky and snow": texture x gColourMul, linear, exposed after, on the PC (clip 6268 - 6284 s:
    # the gaps are the texture x ~7, its exposure). Ours wrote display values, which the final pass takes x 2 (^2.2) x 1.3: 6 times too bright, white)
    if track == 'nights' and re.search(rb'\bnights_sky_[a-z_]*diff_mat\.material', m.payload):
        return dict(v, gColourMul={c: ('pow', 1.0 / 2.2, 1.0 / NIGHTS_SKY_UNITS) for c in range(3)})
    # (its ground, rocks and doors, detailblinn_ddnns: the PC's colour multiplier 1.2 / 1.4, linear, capped at 1 until now; the snow's detail map is gamma-decoded, the
    # others' not: marked by the sign for the runtime's patch_detail_linear_fs)
    if track == 'nights' and (b'detailblinn_ddnns' in m.payload or b'snow_ddns' in m.payload):
        v = dict(v, gColourMul={c: ('pow', 1.0 / 2.2) for c in range(3)})
        if b'snow_ddns' in m.payload:
            v['gDetailUVTransMtxV'] = {3: ('=', -0.6)}
        return v
    # (Race of Ages' pulsing road - owner, 2026-12-24: "kart and track too dark": the PC's 5 5 1, linear, was capped at 1; w = -1 marks it for the
    # runtime's patch_pulse_road_fs)
    if track == 'allstarfinale' and b'allstarfinale_pulsingroad.b' in m.payload:
        return {'gColourMul': {3: ('=', -1.0)}}
    # (its holograms, red rings and water beams - owner, 2026-12-24: "race of ages and death egg textures look lit now but have no bloom": the PC's 2 30 100 / 200 5 1 /
    # 100 10 0, linear, were capped at 1 by TRACK_PC_SHINE; their shaders write texture x mul + add as display values)
    if track == 'allstarfinale' and re.search(rb'\b(?:hologram_ddn|constcolour_animticker_d)\.b\d|\bredglow_diff_mat\.material', m.payload):
        k_ = {c: ('pow', 1.0 / 2.2, 1.0 / 1.3) for c in range(3)}
        return dict(v, gColourMul=k_, gColourAdd=dict(k_))
    # (Death Egg's light textures - owner, 2026-12-24: "a TON of 'light textures' that are unlit": the PC reads most glow maps (_self) raw; w = -3 marks
    # them for the runtime's saart_emf, whose gColourMul is the PC's own, linear, uncapped)
    if track in PC_RAW_GLOW and pc_raw_glow(m):
        return dict(v, gColourMul={0: ('pow', 1.0), 1: ('pow', 1.0), 2: ('pow', 1.0), 3: ('=', -3.0)})
    if track in PC_UNLIT_LINEAR and pc_unlit_itm(m):
        return {'gColourMul': {3: ('mark', 'gInverseToneMappingBlend')}}
    if track in PC_UNLIT_LINEAR and pc_unlit_plain(m):
        return dict(v, gColourMul={c: ('pow', 1.0 / 2.2, 1.0 / 1.3) for c in range(3)})
    if track in PC_SHINE_PC_VALUES:
        # (the PC's own specular / reflection / fresnel / colour multiplier, uncapped - owner, 2026-12-19, Temple Trouble: "The gold arches ... are
        # orange instead of a gold material"; the PC's goldenwalltile_b (blinnfresnel_detail_ddnse, 04aba500_ps): orange gColourMul 1.2 0.4 0.03
        # over albedo + a x5 sky reflection + yellow fresnel 1 0.8 0.04 + x5 specular, all x gColourMul - the reflection's red / green past the
        # tone map's top reads gold. TRACK_PC_SHINE (Ocean View's squid, 2026-12-09) cut the reflection to 1.2, the fresnel to a quarter)
        return {}
    if track in PC_SELF_LIT_FULL_COLOUR and re.search(rb'constcolour[a-z_]*\.b\d+\.cbuffer', m.payload):
        # (... at most PC_SELF_LIT_CAP x white, mul and add scaled together - owner, 2026-12-04: the blue floor LEDs "the amber light
        # is covering each light", capture 6898: dock_light 0.25 150 500 + 0 0 5 drew 0.07 69 252; every channel past the tone map's
        # ceiling (grey-white core) and the sharpening's ring around it red-orange, the complement)
        v = dict({k: x for k, x in v.items() if k != 'gColourMul'}, colour_cap=PC_SELF_LIT_CAP)
        g = next((x for n, x in PC_SELF_LIT_GAIN.get(track, {}).items() if n.encode() in m.payload), None)
        if g:
            v['colour_gain'] = g
    return v


# PC materials given the Vita material's own constants (vita_convert: ctx.vita_cb_for_pc), by material name. Billy Hatcher's
# crystals (owner, 2026-11-28: "they became visible after all the graveyard gig lighting fixes" - the glow tag of 11-16 - and
# dull now; the PC vegetation bake of 11-23 brought the PC's crystal_a-c: crystal_c 2 / 1.05 / 0.2 where the Vita's is 10 /
# 80 / 8, tuned for the PC's own lighting).
# (Billy Hatcher out 2026-12-23, its PC environment: the PC's own crystals)
VITA_CONSTANTS_FOR_PC = {}
# (its cave materials' hand-set colours, vita_convert CONSTANT_PATCHES, made for the Vita's light: not on the PC models)
BH_PC_CONSTANTS = tuple(n + t for n in ('icecavewall_a', 'icerock_a', 'icerock_b', 'icestalagmite_a', 'icestalagmite_c', 'icicles', 'icicles_c', 'icicles_e', 'rock_a')
                        for t in ('.material', '_diff_mat.material'))


def vita_material_cbuffers(track, names):
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    out = {}
    for r in vc.read_scene(s[0], b''):
        if r.type != vc.MATERIAL_TYPE:
            continue
        p = bytes(r.payload)
        name = next((n for n in names if n.encode() in p), None)
        if name is None:
            continue
        vp, _, cbs = vc.material_parts(r)
        out[name] = {cb: bytes(vp.p[v[2]:vp.end[v[2]]]) for cb, v in cbs.items() if v[2] is not None}
    return out


# PC track materials drawn invisible (vita_convert ctx.hide_materials) - Afterburner's pad glow pools under only some of its boost pads
# (owner, 2026-12-05: "these magenta pools represent the boost pads giving off glow but not every boost pad has it so it just looks weird")
PC_HIDDEN_MATERIALS = {'afterburner': {'boostshadow_constantd.material'}}
# PC sky models' float textures (A16B16G16R16F) as the HDR skies: {track: {PC texture hash: (gamma, scale)}} - linear -> display, gamma 2.2
PC_MODEL_SKY_HDR = {'samba': {0xbfd7a239: (2.2, 1.0)}}

# PC shaders with no mobile counterpart, mapped by hand per track (vita_convert ctx.pc_shader_map_extra). Shibuya (owner, 2026-12-17:
# "Drove past many black areas" - [blkchk] prog 567, key fa9d49ce = animatedbanner_c_diff): the PC's blinnunlit_animticker_de fell
# back to blinnunlit_animticker_dnse, which takes gColourMul.w as a blend from the albedo to its reflection term (0 here: the PC's
# 0.1 0.1 0.1 0) - black. The mobile ablightmap_blinnunlit_animticker_de is the same _de form (emission texture x gUnlitMul x its
# alpha, + albedo, x gColourMul), the one the Vita's own banners use.
# (Sky Sanctuary, 2026-12-21: the Death Egg's blue light band / orange lamps and the glass road's lines, blinnunlit_dnse - the fallback
# blinn_dns has no emission slot, so they were dark; the mobile ticker form is the same with a scrolling emission UV)
PC_TRACK_SHADER_MAP = {'classic_b': {'blinnunlit_animticker_de': 'ablightmap_blinnunlit_animticker_de'},
                       'skysanctuary': {'blinnunlit_dnse': 'blinnunlit_animticker_dnse'}}
# PC shaders (without animation) whose ticker stand-in is held still, per track (vita_convert ctx.still_tickers)
PC_TRACK_STILL_TICKERS = {}
# PC track materials that are cut-outs (vita_convert ctx.pc_cutout_extra; alpha tested by the PC's effect file, blended here as the
# other PC cut-outs). Shibuya ([blkchk] prog 558, key 83df9209 = roadpatchdecal_a_diff, 0.000 out): DXT1 with clear texels, the PC
# material opaque - the clear texels drew black; the Vita draws both as _vita_clip (ablightmap_blinn_d_clip).
PC_TRACK_CUTOUTS = {'classic_b': {'bush_a.material'}}
# The PC's cut-outs (_cat_) drawn as the PC does - opaque, depth written, clear texels discarded (runtime kTtCutoutOpaqueKeys) - per track
# (owner, 2026-12-19, Temple Trouble: "some foliage/land is broken/see through" - taps 10550 / 13731 / 13801: grassbarrier_a / b and the
# vegetation bake's leaves / grass blended without depth writes, the sky and scenery drawn later over them; as Ocean View's stone and
# Samba's palms, PC_CUTOUT_OPAQUE, but only this track's materials)
PC_TRACK_CUTOUT_OPAQUE = {'monkeyball': ('grassbarrier_', 'climbingplants_a_diff_mat', 'flower_a_diff_mat', 'flower_diff_mat', 'grass_diff_mat',
                                         'hanginggrass_diff_mat', 'leaf_a_diff_mat', 'leaf_b_diff_mat', 'leaf_c_diff_mat', 'plant_a_diff_mat',
                                         'plant_c_diff_mat', 'treeleaves_a_diff_mat', 'bushes_a_diff_mat',
                                         'monkeytarget_a_diff_mat')}  # (+ the monkey target, owner same day: "an invisible surface")
# Template texture slots filled from another PC slot of the same role, per track (vita_convert ctx.slot_alias_extra). Samba Studios (owner,
# 2026-12-18: "the rocket ships are missing their specular / rim lighting"; material_fallbacks.tsv: rocket_pc, mecha / mechabingo /
# mechabongo_pc, alieninvader_a / b_pc - "another Vita texture in gReflectionLitSphereTexture"): the PC's blinnfresnel_detail_ddnse takes its
# rim from gReflectionTexture = city_ref2_diff (128 x 128, a lit-sphere image); the mobile stand-in blinnfresnel_dne_lsr reads the same kind of
# image as gReflectionLitSphereTexture - unmatched, it took one of the material's other textures. (Samba only: the approved tracks' PC
# materials with the same gap - Dragon Canyon, Ocean View, Burning Rangers - left as they are)
PC_TRACK_SLOT_ALIASES = {'samba': {'gReflectionLitSphereTexture': ('gReflectionTexture',)},
                         'shinobi': {'gReflectionLitSphereTexture': ('gReflectionTexture',)},  # (statues, lions, warriors: city_ref2_diff too)
                         'jetsetradio': {'gReflectionLitSphereTexture': ('gReflectionTexture',)},  # (+ PC_FLAT_REFLECTION)
                         'monkeyball': {'gReflectionLitSphereTexture': ('gReflectionTexture',)}}  # (+ Temple Trouble: PC_LITSPHERE_FROM_CUBE)
# Template slots the PC's shader does not have, filled with black (OutRun Bay, owner 2026-12-24: "sand and sky still off", tap 1295: the PC's sand,
# blinn_detailnormalspecular_dns, has one specular map; the stand-in ..._dnss adds a second one, which took the sand's own colour texture: 0.14 -> ~1.0)
PC_TRACK_SLOT_BLACK = {'outrun': ('gSpecularDetailTexture',)}
BLACK_TEXTURE_NAME = b'saartplus/black_diff.tga.texture'


def black_texture(res):
    """The hash of a 16 x 16 black opaque DXT1 texture, put in the scene (a copy of one of that size, its blocks 0)."""
    h = vc.fnv1(BLACK_TEXTURE_NAME.decode())
    if not any(r.type == vc.TEXTURE_TYPE and r.name_hash == h for r in res):
        k, r = next((k, r) for k, r in enumerate(res) if r.type == vc.TEXTURE_TYPE and len(r.gpu) == 320 and
                    struct.unpack_from('<12I', r.payload, 0)[3:7] == (16, 16, 1, 4))
        res.insert(k, vc.Resource(r.type, r.version, r.header, struct.pack('<I', h) + bytes(r.payload[4:]), list(r.fixups), bytes(320)))
    return h


# (roadpatchdecal_a out 2026-12-17 - owner: "a street section that looks off due to not receiving shade", tap 11187: blended, its alpha is not
# the scene's shadow tag, so the station roof's shadow skipped it. Opaque as the PC's material, its clear texels discarded at run time -
# gles_host kPcCutoutOpaqueKeys 83df9209, as Ocean View's cut-out stone)
# (+ Casino Highway's see-through building, 2026-12-20 - buildingaz_b_diff_mat (and its _shadow copy), the PC's _cat_ cut-out; run-time key a874d0ff)
PC_TRACK_CUTOUT_OPAQUE['classic_a'] = ('buildingaz_b_diff_mat', 'card_', 'cardkcorners_diff_mat', 'dicedots_diff_mat', 'flag_a_diff_mat',
                                       'helipadrailing_diff_mat', 'jlight_b_diff_mat', 'jlight_c_diff_mat', 'lightsalpha_c_diff_mat',
                                       'star_a_diff_mat', 'windows_c_diff_mat', 'blackyellow')  # (+ blackyellow - owner, 2026-12-20, Roulette Road: "flooring that has the transparent issue", taps 5081 / 5130: the PC's
# black-yellow ticker strips (constcolour_animticker_d, its PC state opaque + depth) taken for a cut-out by the fish-card rule: blended, no depth)  # (+ all _cat_ on its PC models - tools/survey/pc_cutouts.py)


# The PVS group of each animated entity (owner, 2026-12-17, Samba Studios: the wrestlers, the Kong heads / arms "missing"; [gatechk] their
# RenderInstancesCommon never called; diagnostic runs: drawn 2-4x more often on the Vita's table). SlSceneTask::VisibilityCallback (0x71cb9c)
# draws an entity only when bit (group - 1) of the camera volume's row in the PVS bitfield is set; the group is entity +0xf8, copied in
# SeInstanceEntityNode::OnAddToSceneManagerTask (0x3bd724) from its animator - the SeInstanceAnimatorNode's u16 at +0x17c, the exporter's
# number for the table it was exported with (also SeInstanceAnimatorNode::OnUpdate's test: no animation while the group is unseen). The
# Vita's scene numbers its 456 groups, the PC's table 636: Kong C 352 (Vita) / 370 (PC), wrestlers 362 / 386 ... - read against the PC's
# bits, another area's. With the PC's table, the PC's numbers: by node name and its [id] (both scenes'); a node the PC lacks gets 0 (always
# visible, as the Vita's houses). Group 0 = no PVS test.
ANIMATOR_NODE_TYPE = 216816529  # SeInstanceAnimatorNode resources ('<entity>|se_animator_<x>.skeleton' + [id])
ANIMATOR_PVS_GROUP = 0x17c      # (same offset in the Vita and Android payloads)
PC_PVS_ANIMATOR_GROUPS = {'samba', 'classic_b'}  # (+ Shibuya, owner 2026-12-17: "yes apply it to shibuya too" - 18 animators; Dragon Canyon's 157 already the PC's)


def _node_key(r):
    p = bytes(r.payload)
    n = re.findall(rb'[\w|:.]{8,}', p)
    i = re.findall(rb'\[[\d.]+\]', p)
    return (n[0] if n else b'', i[0] if i else b'')


def pc_pvs_animator_groups(res, pc, track, report):
    pcg = {}
    for r in pc:
        if r.type == ANIMATOR_NODE_TYPE and len(r.payload) >= ANIMATOR_PVS_GROUP + 2:
            pcg[_node_key(r)] = struct.unpack_from('<H', r.payload, ANIMATOR_PVS_GROUP)[0]
    for k, r in enumerate(res):
        if r.type != ANIMATOR_NODE_TYPE or len(r.payload) < ANIMATOR_PVS_GROUP + 2:
            continue
        old = struct.unpack_from('<H', r.payload, ANIMATOR_PVS_GROUP)[0]
        new = pcg.get(_node_key(r), 0)
        if new == old:
            report['PVS groups of animators already the PC\'s (%s)' % track] += 1
            continue
        q = bytearray(r.payload)
        struct.pack_into('<H', q, ANIMATOR_PVS_GROUP, new)
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(q), list(r.fixups), r.gpu)
        report['PVS groups of animators set to the PC\'s (%s)' % track if _node_key(r) in pcg else
               'PVS groups of animators the PC lacks set to 0, always visible (%s)' % track] += 1


# The bone an entity rides on under its animator (owner, 2026-12-17, Samba Studios: "floating houses" - "All houses are on the ground"; PC
# video 68163-69061, the canal). SeInstanceTransformNode::OnPostLoadResolve (0x3cd808) copies, from the entity's DEFINITION node (+0xc4,
# bit 0 a flag, bits 1-10 the joint index in its animator's skeleton, bits 12-21), into the instance's +0x154 at load. pc_rig_swap gives the
# animator the PC's skeleton, whose bones can sit elsewhere: pirate house C's PC skeleton has joint3 / joint4 ahead of SE_ENTITY_PirateHouse_C
# (5; the Vita's 3) - the Vita definition's 3 hung the house on joint3 ([posechk]: the game's pose itself right - bone 3 at 33-46 units, X
# up; capture 3061: the house's gWorld that pose). With the PC's skeleton, the PC definition's joint bits, by name (the Vita's _lodN dropped).
# (The instance node's +0x154, patched first - 2026-12-17, no effect: overwritten from the definition at load.)
ENTITY_DEF_TYPE = 155263771      # definition entity nodes ('<entity>|se_animator_<x>|<entity>.model')
ENTITY_DEF_JOINT = 0xc4          # (same offset in the Vita and Android payloads)
ENTITY_DEF_JOINT_BITS = 0x3fffff  # bit 0, bits 1-10 joint, bits 12-21


# ... and the entities hung on a rig's bone besides the models: locators (effects, guns) and collisions (2026-12-23, Graffiti City: the bridge's road surface,
# se_collision_freeway, stayed on bone 58 - the PC's 71 - and everyone fell through)
ENTITY_RIG_TYPES = (ENTITY_DEF_TYPE, 0x0b692bdd, 0x004d9bcb)


def _def_key(r):
    # (the object's own name: the first with a '|'. The first of 8 letters was the track's FOLDER on jetsetradio, skysanctuary, skiesofarcadia ...: nothing remapped there)
    n = [x for x in re.findall(rb'[\w|:.]{8,}', bytes(r.payload)) if b'|' in x]
    return re.sub(rb'_lod\d+', b'', n[0]).replace(b'_vita', b'') if n else b''


def pc_rig_entity_bones(res, pc, track, report):
    tails = [t[1][t[1].index(b'|') + 1:] if isinstance(t, tuple) else t for t in PC_RIG_SWAP.get(track, [])]
    animators = {t.split(b'|')[0] + b'|' for t in tails if t.startswith(b'se_animator_')}
    if not animators:
        return
    pcd = {(r.type, _def_key(r)): r for r in pc if r.type in ENTITY_RIG_TYPES and len(r.payload) >= ENTITY_DEF_JOINT + 4}
    for k, r in enumerate(res):
        if r.type not in ENTITY_RIG_TYPES or len(r.payload) < ENTITY_DEF_JOINT + 4:
            continue
        key = _def_key(r)
        if not any(a in key for a in animators):
            continue
        src = pcd.get((r.type, key))
        if src is None:
            report['*** PC rig entity joint: no PC definition for %s (%s)' % (key[-60:].decode(), track)] += 1
            continue
        old = struct.unpack_from('<I', r.payload, ENTITY_DEF_JOINT)[0]
        new = (old & ~ENTITY_DEF_JOINT_BITS) | (struct.unpack_from('<I', src.payload, ENTITY_DEF_JOINT)[0] & ENTITY_DEF_JOINT_BITS)
        if (old ^ new) & 0x7fe == 0:  # (the same joint)
            report['PC rig entity joints already the PC\'s (%s)' % track] += 1
            continue
        q = bytearray(r.payload)
        struct.pack_into('<I', q, ENTITY_DEF_JOINT, new)
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(q), list(r.fixups), r.gpu)
        report['PC rig entity joints set to the PC skeleton\'s (%s)' % track] += 1


# The PC's reflection cube as the mobile lit-sphere image, per track (owner, 2026-12-19, Temple Trouble: "gold material still orange"). The
# PC's blinnfresnel_detail_ddnse samples gReflectionTexture = hdr_skycubemap.dds (a 256 cube, half-float linear) along the reflected view ray;
# its mobile stand-in blinnfresnel_dne_lsr reads a 2D lit-sphere at uv = view normal.xy x (0.5, -0.5) + 0.5 (prog_528). The PC's gold is
# that reflection x 5 x gColourMul 1.2 0.4 0.03 - red / green past the tone map's top. The cube's data is replaced by a lit-sphere made from
# it: per texel the view normal (camera level, looking along world +z), the reflected view ray, the cube's texel there, in display terms
# (^ 1 / 2.2), 8-bit; the slot aliased to it (PC_TRACK_SLOT_ALIASES). The statues of the same family take it too.
PC_LITSPHERE_FROM_CUBE = {'monkeyball': b'hdr_skycubemap'}
# Graffiti City's helicopters, pipe hazards, steamrollers and pillars (blinnfresnel_detail_ddnse) reflect a cube; their mobile stand-in reads a flat
# lit-sphere picture. The track's own (jetset_env, its cars') in the cube's place on those materials only: the buildings' glass and metal read
# the cube itself (samplerCube) and keep it (2026-12-23, out/tmp/gc_samp.py)
PC_FLAT_REFLECTION = {'jetsetradio': (b'blinnfresnel_detail_ddnse', b'jetset_env')}


def pc_flat_reflection(pc, track, report):
    if track not in PC_FLAT_REFLECTION:
        return
    shader, picture = PC_FLAT_REFLECTION[track]
    tex = {r.name_hash: r for r in pc if r.type == vc.TEXTURE_TYPE}
    flat = [h for h, r in tex.items() if picture + b'.' in bytes(r.payload)]
    if len(flat) != 1:
        raise ValueError('PC flat reflection: %d pictures named %s' % (len(flat), picture.decode()))
    cube = lambda h: h in tex and tex[h].gpu[:4] == b'DDS ' and struct.unpack_from('<I', tex[h].gpu, 112)[0] & 0x200
    for k, r in enumerate(pc):
        if r.type != vc.MATERIAL_TYPE or shader not in bytes(r.payload):
            continue
        p = bytearray(r.payload)
        for o, i in r.fixups:
            if i >> 4 == vc.TEXTURE_TYPE and cube(struct.unpack_from('<I', p, o)[0]):
                struct.pack_into('<I', p, o, flat[0])
                report['PC cube reflection -> the flat city picture (%s)' % track] += 1
        pc[k] = vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), r.gpu)


def _litsphere_from_cube_dds(d, size=256):
    import math
    w = struct.unpack_from('<I', d, 16)[0]
    face = w * w * 8

    def texel(f, x, y):
        o = 128 + f * face + (y * w + x) * 8
        return struct.unpack_from('<3e', d, o)
    px = bytearray(size * size * 4)
    acc, nacc = [0.0, 0.0, 0.0], 0
    outside = []
    for v in range(size):
        ny = 1.0 - (v + 0.5) / size * 2.0
        for u in range(size):
            nx = (u + 0.5) / size * 2.0 - 1.0
            r2 = nx * nx + ny * ny
            i = (v * size + u) * 4
            if r2 > 1.0:
                outside.append(i)
                continue
            nz = math.sqrt(1.0 - r2)
            # view space: the eye looks along -z; R = I - 2 (N.I) N, I = (0, 0, -1); world: x right, y up, the camera looking along +z
            dx, dy, dz = 2.0 * nz * nx, 2.0 * nz * ny, 1.0 - 2.0 * nz * nz
            ax, ay, az = abs(dx), abs(dy), abs(dz)
            if ax >= ay and ax >= az:  # D3D cube faces +X, -X, +Y, -Y, +Z, -Z
                f, sc, tc, ma = (0, -dz, -dy, ax) if dx > 0 else (1, dz, -dy, ax)
            elif ay >= az:
                f, sc, tc, ma = (2, dx, dz, ay) if dy > 0 else (3, dx, -dz, ay)
            else:
                f, sc, tc, ma = (4, dx, -dy, az) if dz > 0 else (5, -dx, -dy, az)
            x = min(max(int((sc / ma + 1.0) * 0.5 * w), 0), w - 1)
            y = min(max(int((tc / ma + 1.0) * 0.5 * w), 0), w - 1)
            c = [min(max(max(t, 0.0) ** (1.0 / 2.2), 0.0), 1.0) for t in texel(f, x, y)]
            for k in range(3):
                acc[k] += c[k]
            nacc += 1
            px[i:i + 4] = bytes((int(c[2] * 255 + 0.5), int(c[1] * 255 + 0.5), int(c[0] * 255 + 0.5), 255))
    mean = bytes((int(acc[2] / nacc * 255 + 0.5), int(acc[1] / nacc * 255 + 0.5), int(acc[0] / nacc * 255 + 0.5), 255))
    for i in outside:
        px[i:i + 4] = mean
    hdr = bytearray(128)
    struct.pack_into('<4s7I', hdr, 0, b'DDS ', 124, 0x1007 | 0x8, size, size, size * 4, 0, 1)
    struct.pack_into('<8I', hdr, 76, 32, 0x41, 0, 32, 0x00ff0000, 0x0000ff00, 0x000000ff, 0xff000000)
    struct.pack_into('<I', hdr, 108, 0x1000)
    return bytes(hdr) + bytes(px)


# The PC's plain unlit shader (constcolour_d: texture x painted vertex colour x gColourMul, all linear light) as the mobile one takes it, in display
# values (owner, 2026-12-23, Sunshine Tour: "The giant floating characters have become dull/shaded"). Two losses: gColourMul (the butterfly's 5, the
# monkey's 3, Amiga's 3 1.9 3) capped at 1 by TRACK_PC_SHINE, and the paint (0.05 - 1) decoded as if it were gamma, ^2.2 too dark. The butterfly's
# head at paint 0.6: 58 on screen, the PC's formula 148 - 156, its video ~172. Both encoded here; / 1.3 = the runtime's tonemap_bias
PC_UNLIT_LINEAR = {'classic_d'}
MODELS_WITHOUT_TRIANGLES = {}
MODELS_BLANKED = {}  # {track: {Vita model: all its vertices and indices 0, nothing drawn}}: nodes that stay (their collision, children) where the PC's piece is another object
NIGHTS_SKY_UNITS = 2.0 ** 2.2 * 1.3  # (the final pass's scene scale and tonemap_bias)
PC_UNLIT_SKY = b'constalphasky'  # (the Vita's sky is the one drawn)


# (+ the portals, the same day: "The swirl 'portals' have also become dim". Their gColourMul 2 - 6.65 capped too, and the PC lifts them against the
# exposure: x (1 + gInverseToneMappingBlend x (gITMGF - 1)), gITMGF taken as 1 / exposure (its name; the value itself is not in the files). The
# constants stay linear, gColourMul.w = -(1 + blend) tells the runtime (gles_host patch_unlit_itm_fs). Not the boost pads or Ristar's glows)
PC_UNLIT_ITM = (b'constcolour_d_nontonemapped.b', b'constcolour_animscrollspinspin_ddd.b', b'constcolour_advert_dddddd.b')
PC_UNLIT_ITM_OUT = (b'boostshadow_', b'boosttop_', b'glows.material')


def pc_unlit_itm(m):
    q = bytes(m.payload)
    return any(x in q for x in PC_UNLIT_ITM) and not any(x in q for x in PC_UNLIT_ITM_OUT)


def pc_unlit_plain(m):
    q = bytes(m.payload)
    return (b'constcolour_d.b' in q or b'constcolour_distancefade_d.b' in q) and PC_UNLIT_SKY not in q


def pc_unlit_paint(pc, report):
    """The painted colours (usage 2, 4 bytes) of the PC models' constcolour_d segments, ^(1 / 2.2), in place in pc."""
    import pc_model
    mats = {r.name_hash: pc_unlit_plain(r) or pc_unlit_itm(r) for r in pc if r.type == vc.MATERIAL_TYPE}
    enc = bytes(int(255 * (i / 255) ** (1 / 2.2) + 0.5) for i in range(256))
    for k, r in enumerate(pc):
        if r.type != vc.MODEL_TYPE:
            continue
        ms = [struct.unpack_from('<I', r.payload, o)[0] for o, i in sorted(r.fixups) if i >> 4 == vc.MATERIAL_TYPE]
        if not any(mats.get(h) for h in ms):
            continue
        p, g, fix = bytearray(r.payload), bytearray(r.gpu), dict(r.fixups)
        m = struct.unpack_from('<24I', p, struct.unpack_from('<I', p, 12)[0])
        use = {}  # (CPU?, first byte, stride, count) -> does every segment reading it draw plain unlit?
        for s in range(m[9]):
            w = struct.unpack_from('<14I', p, m[10] + pc_model.SEG_SIZE * s)
            d = struct.unpack_from('<7I', p, w[6])
            for e in (struct.unpack_from('<HHBBBB', p, d[4] + 8 * i) for i in range(d[3])):
                if e[4] == 2 and e[5] == 0:
                    if vc.TYPE_SIZE[e[2]] * e[3] != 4:
                        raise SystemExit('PC unlit paint: colour of type %d x %d' % (e[2], e[3]))
                    v = struct.unpack_from('<11I', p, w[7 + e[0]])
                    key = (fix.get(w[7 + e[0]] + 24, 0x10) == 0, v[6] + e[1], v[4], v[3])
                    use[key] = use.get(key, True) and bool(w[1] < len(ms) and mats.get(ms[w[1]]))
        for (cpu, at, stride, count), ok in use.items():
            if not ok:
                report['PC unlit paint: stream shared with a lit part, or a lit part'] += 1
                continue
            b = p if cpu else g
            for v in range(count):
                o = at + stride * v
                b[o:o + 3] = b[o:o + 3].translate(enc)
            report['PC unlit paint encoded for display (streams)'] += 1
        n = vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), bytes(g))
        pc[k] = n


def pc_world_places(res, pc, track, report):
    """Baked models (vertices in their folder's space) stand where the PC's scene has them. A PC bake in a Vita slot kept the Vita's folder: Dream Valley's
    trees, 2107 units outside the track (the Vita's were modelled off to the side and moved back; race nt4, 2026-12-23). An added one (PC_STATIC_MODELS)
    stood at the origin: its Gilwing plants and rock island, whose PC folders are at -1446 58 709 and about. Check: tools/survey/folder_offsets.py."""
    import lightbake
    u32 = lambda q, o: struct.unpack_from('<I', q, o)[0]
    ident = struct.pack('<16f', *[1.0 if k % 5 == 0 else 0.0 for k in range(16)])

    def scene(rs):
        folders = {u32(r.payload, 20): k for k, r in enumerate(rs) if r.type == lightbake.FOLDER_TYPE and len(r.payload) >= 0x140}
        kids, by_model = {}, {}
        for k, r in enumerate(rs):
            q = r.payload
            if r.type != ENTITY_INSTANCE_TYPE or len(q) < 0x184:
                continue
            a, b = u32(q, 0x40), u32(q, 0x68)
            par, mod = (u32(q, o) if 0x140 <= o <= len(q) - 4 else 0 for o in (a, b))
            kids[par] = kids.get(par, 0) + 1
            by_model.setdefault(mod, []).append((k, folders.get(par), par))
        return kids, by_model
    kids, ours = scene(res)
    _, theirs = scene(pc)
    static = pc_static_hashes(track)
    local = lambda r: bytes(r.payload[0x100:0x140])

    def put(k, m):  # (its three copies of the matrix)
        r = res[k]
        q = bytearray(r.payload)
        for o in (0x80, 0xc0, 0x100):
            q[o:o + 64] = m
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(q), list(r.fixups), r.gpu)
    near = lambda a, b: max(abs(x - y) for x, y in zip(struct.unpack('<16f', a), struct.unpack('<16f', b))) < 1e-3
    for n in TRACK_PC_MODELS.get(track, []):
        if not isinstance(n, tuple) or b'bakeddefinition' not in n[1]:
            continue
        h = vc.fnv1(n[0].decode())
        src = [r for r in pc if r.type == vc.MODEL_TYPE and n[1] in bytes(r.payload)]
        o, t = ours.get(h, []), theirs.get(src[0].name_hash, []) if len(src) == 1 else []
        if len(o) != 1 or len(t) != 1 or t[0][1] is None or o[0][1] is None:
            continue
        want, want_own = local(pc[t[0][1]]), local(pc[t[0][0]])
        have, have_own = local(res[o[0][1]]), local(res[o[0][0]])
        if near(want, have) or not near(want_own, have_own):
            continue
        if h in static:  # (all added ones share one folder, at the origin: the place goes on the model itself)
            if not near(have, ident) or not near(have_own, ident):
                raise ValueError('PC world place: %s is not at the origin' % n[0].decode())
            put(o[0][0], want)
        elif kids.get(o[0][2]) == 1:
            put(o[0][1], want)
        else:
            raise ValueError('PC world place: the folder of %s holds other models' % n[0].decode())
        report['placed as on the PC (%s): %s' % (track, n[1].decode().split('bakeddefinition_')[-1])] += 1


def pc_track_models(res, track, conv):
    names = TRACK_PC_MODELS.get(track)
    if not names:
        return
    conv.ctx.vita_cb_for_pc = vita_material_cbuffers(track, VITA_CONSTANTS_FOR_PC[track]) if track in VITA_CONSTANTS_FOR_PC else {}
    import pc_model
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                       vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    if track in PC_LITSPHERE_FROM_CUBE:  # (the reflection cube as the mobile lit-sphere image - see PC_LITSPHERE_FROM_CUBE)
        for k_, r_ in enumerate(pc):
            if r_.type == vc.TEXTURE_TYPE and PC_LITSPHERE_FROM_CUBE[track] in bytes(r_.payload) and r_.gpu[:4] == b'DDS ' and r_.gpu[84:88] == b'q\0\0\0':
                pc[k_] = vc.Resource(r_.type, r_.version, r_.header, r_.payload, list(r_.fixups), _litsphere_from_cube_dds(r_.gpu))
                conv.report['PC reflection cube made a lit-sphere image (%s)' % track] += 1
    if track in PC_UNLIT_LINEAR:
        pc_unlit_paint(pc, conv.report)
    pc_flat_reflection(pc, track, conv.report)
    pc_rig_swap(res, pc, track, conv.report)
    pc_rig_entity_bones(res, pc, track, conv.report)
    pc_bone_bake(res, pc, track, conv.report)
    pc_static_bake(pc, track, conv.report)
    before = conv.report['racer models taken from the PC']
    conv.ctx.constant_patch_skip = ('rock_a_diff_mat.material', 'rock_b_diff_mat.material') if track == 'shinobi' else \
        BH_PC_CONSTANTS if track == 'billyhatcher' else ()
    conv.ctx.colour_scale_skip = ('crystal_b.material', 'crystal_c.material') if track == 'billyhatcher' else ()
    conv.ctx.pc_cutout_no_depth = True  # (vita_convert.convert_material: the track models' cut-outs blended without depth writes)
    conv.ctx.pc_shader_map_extra = PC_TRACK_SHADER_MAP.get(track, {})
    conv.ctx.still_tickers = PC_TRACK_STILL_TICKERS.get(track, ())
    conv.ctx.pc_cutout_extra = PC_TRACK_CUTOUTS.get(track, set())
    conv.ctx.pc_cutout_opaque_extra = PC_TRACK_CUTOUT_OPAQUE.get(track, ())
    conv.ctx.slot_alias_extra = {vc.fnv1(k): v for k, v in PC_TRACK_SLOT_ALIASES.get(track, {}).items()}
    conv.ctx.slot_fill_extra = {vc.fnv1(k): black_texture(res) for k in PC_TRACK_SLOT_BLACK.get(track, ())}
    try:
        pc_model.upgrade_scene(res, pc, conv, names, conv.report, by_name=True,
                               mat_patch=lambda m, d: pc_model.scale_constants(m, d, track_pc_shine(m, track), conv.report))
    finally:
        conv.ctx.pc_cutout_no_depth = False
        conv.ctx.constant_patch_skip = ()
        conv.ctx.colour_scale_skip = ()
        conv.ctx.vita_cb_for_pc = {}
        conv.ctx.pc_shader_map_extra = {}
        conv.ctx.still_tickers = ()
        conv.ctx.pc_cutout_extra = set()
        conv.ctx.pc_cutout_opaque_extra = ()
        conv.ctx.slot_alias_extra = {}
        conv.ctx.slot_fill_extra = {}
    conv.report['track models taken from the PC (%s)' % track] += conv.report['racer models taken from the PC'] - before
    pc_world_places(res, pc, track, conv.report)
    for h_, (at_, n_) in MODELS_WITHOUT_TRIANGLES.get(track, {}).items():
        k_ = next(i for i, r in enumerate(res) if r.type == vc.MODEL_TYPE and r.name_hash == h_)
        r_ = res[k_]
        if len(r_.gpu) != at_ + 2 * n_ or max(struct.unpack_from('<%dH' % n_, r_.gpu, at_)) * 24 + 24 != at_:
            raise SystemExit('%s: model %08x is not as expected' % (track, h_))
        res[k_] = vc.Resource(r_.type, r_.version, r_.header, r_.payload, list(r_.fixups), bytes(r_.gpu[:at_]) + bytes(2 * n_))
        conv.report['models of the Vita not on the PC, triangles taken out (%s)' % track] += 1
    for h_ in sorted(MODELS_BLANKED.get(track, ())):
        k_ = next(i for i, r in enumerate(res) if r.type == vc.MODEL_TYPE and r.name_hash == h_)
        r_ = res[k_]
        res[k_] = vc.Resource(r_.type, r_.version, r_.header, r_.payload, list(r_.fixups), bytes(len(r_.gpu)))
        conv.report['models of the Vita blanked, the PC has another object there (%s)' % track] += 1
    for h_, (gamma_, scale_) in PC_MODEL_SKY_HDR.get(track, {}).items():  # (the PC sky model's float texture: as the HDR skies, not raw)
        k_ = next((i for i, r in enumerate(res) if r.type == vc.TEXTURE_TYPE and r.name_hash == h_), None)
        src_ = next((r for r in pc if r.type == vc.TEXTURE_TYPE and r.name_hash == h_), None)
        if k_ is not None and src_ is not None:
            res[k_] = _pc_sky_hdr(src_, h_, res[k_], gamma_, scale_)
            conv.report['PC sky model texture through the HDR sky path (%s)' % track] += 1
    if track in PC_PVS_TRACKS:  # the PC's visibility table with the PC's track (its per-sector masks are made for it)
        k = next((i for i, x in enumerate(res) if x.type == vc.PVS_TYPE), None)
        pcp = next((x for x in pc if x.type == vc.PVS_TYPE), None)
        if k is not None and pcp is not None and res[k].name_hash == pcp.name_hash:
            res[k] = vc.convert_pvs(pcp)
            conv.report['PVS (visibility) taken from the PC (%s)' % track] += 1
            if track in PC_PVS_ANIMATOR_GROUPS:
                pc_pvs_animator_groups(res, pc, track, conv.report)
        else:
            conv.report['*** PC PVS not swapped (%s)' % track] += 1
    conv.report['racer models taken from the PC'] = before
    rehash_racer_shader_copies(res, conv.report)
    seen, keep = set(), []
    for r in res:
        k = (r.type, r.name_hash)
        if r.type in (vc.CBDESC_TYPE, vc.PACK_TYPE, vc.SHADER_TYPE) and k in seen:
            continue
        seen.add(k)
        keep.append(r)
    res[:] = keep


def bake_capsule_colours(res, report):
    by_name = {}
    for k, r in enumerate(res):
        if r.type == vc.TEXTURE_TYPE:
            m = re.search(rb'([\w]+)\.(?:tga|dds)', r.payload[:0x200])
            if m:
                by_name[m.group(1)] = k
    if CAPSULE_MASKS not in by_name:
        return
    MW, MH, mask = _texture_rgba(res[by_name[CAPSULE_MASKS]])
    for body in CAPSULE_BODIES:
        if body not in by_name:
            continue
        k = by_name[body]
        r = res[k]
        W, H, px = _texture_rgba(r)
        if (W, H) != (MW, MH):
            continue
        for i in range(0, W * H * 4, 4):
            mr, mg, mb = mask[i], mask[i + 1], mask[i + 2]
            if mr > 140 and mg > 140 and mb < 110:
                px[i:i + 3] = bytes((mr, mg, mb))
        levels, lw, lh, lvl = [], W, H, bytes(px)
        while True:
            b2 = bytearray(lvl)
            b2[0::4], b2[2::4] = lvl[2::4], lvl[0::4]  # RGBA -> BGRA (engine format 1)
            levels.append(bytes(b2))
            if lw == 1 and lh == 1:
                break
            nw, nh = max(lw // 2, 1), max(lh // 2, 1)
            nxt = bytearray(nw * nh * 4)
            for y in range(nh):
                for x in range(nw):
                    for c in range(4):
                        acc = 0
                        for dy in (0, 1):
                            for dx in (0, 1):
                                sx, sy = min(2 * x + dx, lw - 1), min(2 * y + dy, lh - 1)
                                acc += lvl[(sy * lw + sx) * 4 + c]
                        nxt[(y * nw + x) * 4 + c] = acc // 4
            lw, lh, lvl = nw, nh, bytes(nxt)
        gpu = b''.join(l + vc.guard(len(l)) for l in levels)
        p = bytearray(r.payload)
        struct.pack_into('<I', p, 24, 1)              # engine format 1 (BGRA)
        struct.pack_into('<I', p, 28, len(levels))   # mips
        struct.pack_into('<I', p, 56, len(gpu))      # GPU size
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(p), list(r.fixups), gpu)
        report['capsule body textures baked (yellow "?")'] += 1


# Afterburner's sea (owner, 2026-10-25: water completely black). AfterburnerWaterShaderDefinitionNode (_closeWater /
# _distantWater) names its reflection texture by path: the Vita's is hdr_skycubemap.dds (a cube map), mobile's
# afterburnersky.tga (2D, 512x512); every other value is identical. Mobile's water shader samples it as 2D, so the sea
# reflected black. The two nodes (self-contained: internal pointers only) and the sky texture come from the mobile
# scene.
# The water node's four textures (by name hash at payload +208..+220): sphere map, trail foam, normal/foam, trail
# shadow (= sFoamMapping, which the shader multiplies the colour by: missing, the water drew black; capture 8614 of
# 2026-10-25 had all three samplers on the 16x16 fallback). All four are taken from the mobile track if the converted
# scene lacks them; the sphere map is then replaced by the Vita sky (SKY_SPHERE_TRACKS, tools/sky_sphere.py).
MOBILE_NODES = {'afterburner': (0x0d666f38, rb'AfterburnerWaterShaderDefinitionNode_\w+',
                                [b'afterburnersky.tga', b'watertrail_foam.tga', b'afterburner_norm_foam.tga',
                                 b'afterburner_trails_shadow.tga'])}
# track: (Vita sky cubemap name, mobile reflection cube, mobile sphere map) -> the sphere map rendered from the Vita sky
SKY_SPHERE_TRACKS = {'afterburner': (b'/hdr_skycubemap.dds', b'afterburner_envcube_ref.dds', b'afterburnersky.tga')}


def vita_sources(track):
    """The Vita track scene's raw resources (with GPU data)."""
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    return vc.read_scene(s[0], s[1])


# Adder's Lair's lava sheets under the boat sections (owner, 2026-11-02: flat yellow and black, no flow). They are Water13
# surfaces drawn with LavaShader1, the same flow-map shader as the lava meshes, so WATER13_UV_SCALE does not apply: mobile's
# tile UVs (0x70-0x8c) lay one flow map over the whole sheet (0.0003 per unit along U, 0.0018 along V), ours 0.0052 wrapped
# per tile. The Vita data has no such UVs; the records are otherwise the mobile ones (same layout and references; the
# simulation is byte-identical), and only the lift differs in the vertex colours.
MOBILE_WATER_RENDERABLES = {'goldenaxe'}
# ... and the boat sections' lava mesh (owner, 2026-11-02: hard-edged strips in the flow): the Vita's
# se_entity_goldenaxe_mini_water is built differently (3768 vs 3753 vertices, 161 without a mobile position, UVs off by up to
# 0.016, against 0.0003 for the flying sections' lava mesh, which shows no strips); the shader repeats these UVs many times.
MOBILE_LAVA_MODELS = {'goldenaxe': {0xda8d94bc}}


# Mobile's vegetation bake in place of the Vita's (owner, 2026-11-19: Ocean View's palms "bigger and fuller on PC", their
# shadows reaching across the road; the loop's shadow already matched - same sun). The PC and mobile palms are palm_a
# (swaying leaves and trunks); the Vita drew its own reduced palmtrees_vita and kept the vegetation bake nearly empty (1.7 KB
# against mobile's 3.2 MB, the same model hash 5ba5ee50, so the track's node draws it). Mobile's model is in the game's format:
# taken with its materials, their shaders / packs / cbdescs and the textures the scene lacks (the mobile lightmap, palm normal
# maps); textures the scene has under the same hash stay ours (leaf_diff 1024 x 512).
MOBILE_VEGETATION = {}  # (seasidehill2 [0x5ba5ee50] until 2026-11-20: now the PC's bake, TRACK_PC_MODELS)


def mobile_vegetation(res, track, report):
    hashes = MOBILE_VEGETATION.get(track)
    if not hashes:
        return
    mob = mob_scene_resources(TRACK_REPLACES[track][0])
    byk = {(r.type, r.name_hash): r for r in mob}
    have = {(r.type, r.name_hash) for r in res}
    add, seen = [], set()
    def take(t, h):
        if (t, h) in seen or (t, h) in have or (t, h) not in byk:
            return
        seen.add((t, h))
        r = byk[(t, h)]
        for o, i in r.fixups:
            if i >> 4:
                take(i >> 4, struct.unpack_from('<I', r.payload, o)[0])
        add.append(r)
    for k, r in enumerate(res):
        if r.type == vc.MODEL_TYPE and r.name_hash in hashes:
            m = byk.get((vc.MODEL_TYPE, r.name_hash))
            if m is None:
                report['*** mobile vegetation model missing: %08x' % r.name_hash] += 1
                continue
            for o, i in m.fixups:
                if i >> 4:
                    take(i >> 4, struct.unpack_from('<I', m.payload, o)[0])
            res[k] = m
            report['vegetation models taken from the mobile track'] += 1
    missing = {(i >> 4, struct.unpack_from('<I', r.payload, o)[0]) for r in add + [x for x in res if x.type == vc.MODEL_TYPE and x.name_hash in hashes]
               for o, i in r.fixups if i >> 4} - have - seen
    for t, h in sorted(missing):
        report['*** mobile vegetation reference not found: %08x %08x' % (t, h)] += 1
    report['mobile vegetation resources added'] += len(add)
    # the scene's order: cbdescs, packs, shaders, then textures, materials, models (as upgrade_scene)
    order = {vc.CBDESC_TYPE: 0, vc.PACK_TYPE: 1, vc.SHADER_TYPE: 2}
    deps = [r for r in add if r.type in order]
    rest = [r for r in add if r.type not in order]
    if deps:
        at = next((i for i, r in enumerate(res) if r.type in order), 0)
        allo = sorted([r for r in res if r.type in order] + deps, key=lambda d: order[d.type])
        res[:] = [r for r in res if r.type not in order]
        res[at:at] = allo
    tex = [r for r in rest if r.type == vc.TEXTURE_TYPE]
    mats = [r for r in rest if r.type != vc.TEXTURE_TYPE]
    at = next(i for i, r in enumerate(res) if r.type in (vc.TEXTURE_TYPE, vc.MATERIAL_TYPE, vc.MODEL_TYPE))
    res[at:at] = tex
    at = next(i for i, r in enumerate(res) if r.type in (vc.MATERIAL_TYPE, vc.MODEL_TYPE))
    res[at:at] = mats


# Mobile's own, more detailed track models in place of the Vita's (owner, 2026-11-20: "Adder's Lair cave looks higher poly
# on mobile"; quality scan, same model hash on both: Adder's Lair se_entity_root_track b00530fa mobile 1427 KB vs Vita 632
# KB, AfterBurner's environment bake b25adf2c 8.1 vs 5.2 MB, Dragon Canyon d67fc250 360 vs 145 KB; owner, 2026-11-26: "do
# the mobile model swaps"). Taken as mobile_vegetation (the model, and what it refers to that the scene lacks: the mobile
# lightmap, its textures, shaders...), except that a material the scene has under the same hash but with other contents
# (the Vita's, pointing at the Vita's lightmap: another bake) is added as mobile's copy under a new hash
# (sumo_hash('saartplus_mobile_<hash>')) and the swapped model points at that copy. Textures, shaders, packs and cbdescs
# the scene has under the same hash stay ours (ours are the same or better: Vita / PC upgrades).
# (AfterBurner out, owner 2026-11-28: "object pieces pop in and out and shadows on the ground seem broken" - capture 18727: the
# deck drawn twice, by mobile's environment bake and a Vita model still drawn, z-fighting: mobile's bake holds geometry the
# Vita keeps in other models; the PC's models instead, TRACK_PC_MODELS)
MOBILE_MODEL_SWAPS = {'goldenaxe': {0xb00530fa}, 'panzerdragoon': {0xd67fc250}}


def mobile_model_swaps(res, track, report):
    hashes = MOBILE_MODEL_SWAPS.get(track)
    if not hashes:
        return
    mob = mob_scene_resources(TRACK_REPLACES[track][0])
    byk = {(r.type, r.name_hash): r for r in mob}
    ours = {(r.type, r.name_hash): r for r in res}
    add, done = [], {}  # done: (type, hash) -> the hash to refer to

    def renamed(r, mapping):
        """r with its references rewritten by mapping {old hash: new hash} (only the referring words)."""
        if not mapping:
            return r
        p = bytearray(r.payload)
        for o, i in r.fixups:
            if i >> 4:
                h = struct.unpack_from('<I', p, o)[0]
                if h in mapping:
                    struct.pack_into('<I', p, o, mapping[h])
        return vc.Resource(r.type, r.version, r.header, bytes(p), r.fixups, r.gpu)

    def take(t, h):
        """The hash the swapped model's tree refers to for (t, h); mobile's resource added when needed."""
        if (t, h) in done:
            return done[(t, h)]
        m = byk.get((t, h))
        if m is None:
            done[(t, h)] = h
            if (t, h) not in ours:
                report['*** mobile model swap: reference not found %08x %08x' % (t, h)] += 1
            return h
        have = ours.get((t, h))
        if have is not None and (t != vc.MATERIAL_TYPE or (have.payload == m.payload and have.gpu == m.gpu)):
            done[(t, h)] = h  # ours: the same, or a texture / shader we keep
            if t != vc.MATERIAL_TYPE and t != vc.TEXTURE_TYPE and have.payload != m.payload:
                report['mobile model swap: ours kept although mobile differs, type %08x' % t] += 1
            return h
        new_h = h if have is None else sumo_hash('saartplus_mobile_%08x' % h)
        done[(t, h)] = new_h
        mapping = {}
        for o, i in m.fixups:
            if i >> 4:
                rh = struct.unpack_from('<I', m.payload, o)[0]
                nh = take(i >> 4, rh)
                if nh != rh:
                    mapping[rh] = nh
        r = renamed(m, mapping)
        if new_h != h:
            p = bytearray(r.payload)
            struct.pack_into('<I', p, 0, new_h)
            r = vc.Resource(r.type, r.version, r.header, bytes(p), r.fixups, r.gpu)
            report['mobile model swap: mobile materials added under new hashes'] += 1
        add.append(r)
        return new_h

    for k, r in enumerate(res):
        if r.type != vc.MODEL_TYPE or r.name_hash not in hashes:
            continue
        m = byk.get((vc.MODEL_TYPE, r.name_hash))
        if m is None:
            report['*** mobile model swap: mobile model missing %08x' % r.name_hash] += 1
            continue
        mapping = {}
        for o, i in m.fixups:
            if i >> 4:
                rh = struct.unpack_from('<I', m.payload, o)[0]
                nh = take(i >> 4, rh)
                if nh != rh:
                    mapping[rh] = nh
        report['mobile model swap: %08x %d -> %d KB (%s)' % (r.name_hash, (len(r.payload) + len(r.gpu)) // 1024,
                                                             (len(m.payload) + len(m.gpu)) // 1024, track)] += 1
        res[k] = renamed(m, mapping)
    report['mobile model swap: resources added'] += len(add)
    # the scene's order: cbdescs, packs, shaders, then textures, materials, models (as mobile_vegetation)
    order = {vc.CBDESC_TYPE: 0, vc.PACK_TYPE: 1, vc.SHADER_TYPE: 2}
    deps = [r for r in add if r.type in order]
    rest = [r for r in add if r.type not in order]
    if deps:
        at = next((i for i, r in enumerate(res) if r.type in order), 0)
        allo = sorted([r for r in res if r.type in order] + deps, key=lambda d: order[d.type])
        res[:] = [r for r in res if r.type not in order]
        res[at:at] = allo
    tex = [r for r in rest if r.type == vc.TEXTURE_TYPE]
    mats = [r for r in rest if r.type != vc.TEXTURE_TYPE]
    if tex:
        at = next(i for i, r in enumerate(res) if r.type in (vc.TEXTURE_TYPE, vc.MATERIAL_TYPE, vc.MODEL_TYPE))
        res[at:at] = tex
    if mats:
        at = next(i for i, r in enumerate(res) if r.type in (vc.MATERIAL_TYPE, vc.MODEL_TYPE))
        res[at:at] = mats


def mobile_water_renderables(res, track, report):
    if track not in MOBILE_WATER_RENDERABLES:
        return
    mob = {r.name_hash: r for r in mob_scene_resources(TRACK_REPLACES[track][0]) if r.type == vc.WATER13_RENDERABLE}
    for k, r in enumerate(res):
        if r.type == vc.WATER13_RENDERABLE:
            m = mob[r.name_hash]
            if len(m.payload) != len(r.payload) or m.fixups != r.fixups:
                raise ValueError('water13 renderable %08x: mobile layout differs' % r.name_hash)
            res[k] = m
            report['water13 renderables taken from the mobile track'] += 1
    models = {r.name_hash: r for r in mob_scene_resources(TRACK_REPLACES[track][0]) if r.type == vc.MODEL_TYPE}
    for k, r in enumerate(res):
        if r.type == vc.MODEL_TYPE and r.name_hash in MOBILE_LAVA_MODELS.get(track, ()):
            res[k] = models[r.name_hash]
            report['lava models taken from the mobile track'] += 1


# ... and the PC build's sharper lava (owner, 2026-11-02, after flat facets stayed with mobile's mesh and data): same resource
# hashes, same image (lava_river correlates 0.98 with mobile's), 4x and 2x the pixels. One texel of the 128x128 pattern
# covers about a unit next to the boat, and the shader clamps it hard. The PC texture data is a whole .dds file: 128-byte
# header, then the mip chain without guards. Not lava_grad: the PC's has no mips, and the game's sampler state needs them.
PC_TEXTURES = {'goldenaxe': {0xc6355bcb: 8, 0xc68740ca: 32}}  # hash -> bits per pixel in the .dds


# Mobile's own copy of a texture where it has more pixels than the Vita's (owner, 2026-11-17: Adder's Lair "textures look a
# lot worse than the mobile version" - mobile re-exported some at 4x the size: tunnel_b_vita_diff 512 against the Vita's 128,
# wood_a / tree_d / flag_a 256 against 64, Ristar and the throne 512 against 128). Replaced tracks only (the same scene
# names and hashes); the mobile resource is already in the game's format. Taken when the formats agree on alpha: the same
# format, our DXT1 (4, no alpha) against mobile's ETC1 (25, no alpha), or mobile's RGBA8 (1); normal maps and cubes left
# alone.
# Materials pointed at a better texture of the same image (owner, 2026-11-17: Adder's Lair's cave walls "muddy, low quality"
# - capture 9058: the walls' albedo 64x64 = tunnel_b_3ds_diff, a 3DS-era copy the Vita kept on its area / lap-2 dropout
# materials; the PC draws its cave rock with tunnel_b_diff, 1024x1024 here): {track: {texture name: texture name}}.
TEXTURE_RETARGET = {'goldenaxe': {'tunnel_b_3ds_diff': 'tunnel_b_diff'}}
# ... by name hash where both share a file name (owner, 2026-11-19: Ocean View's palm leaves smooth and 'glossy' next to the
# mobile game's, capture 18368: the Vita's palm material slmdb_leaf_diff_vita_clip draws seasidehill/leaf_diff 256 x 128; the
# scene's seasidehill2/leaf_diff is the same leaf sheet at 1024 x 512, the bushes', mobile's palms use it at 512 x 512)
TEXTURE_RETARGET_HASH = {'seasidehill2': {0xfc5e4fd2: 0xf16d6b80}}


def retarget_textures(res, track, report):
    pairs = TEXTURE_RETARGET.get(track, {})
    byname = {}
    for r in res:
        if r.type == vc.TEXTURE_TYPE and len(r.payload) > 0x40:
            n = r.payload[0x40:r.payload.index(b'\0', 0x40)].decode('latin-1').split('/')[-1].split('.')[0]
            byname[n] = r.name_hash
    swap = {byname[a]: byname[b] for a, b in pairs.items() if a in byname and b in byname}
    have = {r.name_hash for r in res if r.type == vc.TEXTURE_TYPE}
    swap.update({a: b for a, b in TEXTURE_RETARGET_HASH.get(track, {}).items() if a in have and b in have})
    # ... and every _3ds texture with a counterpart of more pixels in the scene (owner, 2026-11-17: "check for any other
    # instances of these 3ds textures": 61 in use over 17 tracks, about half with a larger copy - Graveyard Gig's floors,
    # Jet Set Radio's bridges / tiles, Sky Sanctuary's road / rock walls, Shinobi's gateway, Samba's skydome ...): the name
    # without _3ds, or its _vita variant
    sizes = {r.name_hash: struct.unpack_from('<16I', r.payload)[3] * struct.unpack_from('<16I', r.payload)[4]
             for r in res if r.type == vc.TEXTURE_TYPE and len(r.payload) > 0x40}
    for n, h in byname.items():
        if '_3ds' not in n or h in swap:
            continue
        base = n.replace('_3ds', '')
        for c in (base, base.replace('_diff', '_vita_diff')):
            if c in byname and sizes.get(byname[c], 0) > sizes.get(h, 0):
                swap[h] = byname[c]
                break
    for k, r in enumerate(res):
        if r.type != vc.MATERIAL_TYPE:
            continue
        out = None
        for o, i in r.fixups:
            if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE:
                h = struct.unpack_from('<I', r.payload, o)[0]
                if h in swap:
                    out = out or bytearray(r.payload)
                    struct.pack_into('<I', out, o, swap[h])
        if out is not None:
            res[k] = vc.Resource(r.type, r.version, r.header, bytes(out), r.fixups, r.gpu)
            report['material textures retargeted (TEXTURE_RETARGET)'] += 1


def mobile_larger_textures(res, track, report):
    if track not in TRACK_REPLACES:
        return
    mob = {r.name_hash: r for r in mob_scene_resources(TRACK_REPLACES[track][0])
           if r.type == vc.TEXTURE_TYPE and len(r.payload) > 0x40 and r.gpu}
    for k, r in enumerate(res):
        if r.type != vc.TEXTURE_TYPE or r.name_hash not in mob or len(r.payload) <= 0x40:
            continue
        m = mob[r.name_hash]
        a, b = struct.unpack_from('<16I', r.payload, 0), struct.unpack_from('<16I', m.payload, 0)
        name = r.payload[0x40:r.payload.index(b'\0', 0x40)].decode('latin-1')
        if a[8] or b[8] or '_norm' in name or b[3] * b[4] <= a[3] * a[4]:
            continue
        # (engine format ids: 1 RGBA8, 4 DXT1, 6 DXT5, 25 ETC1 - mobile's RGBA keeps any alpha)
        if not (a[6] == b[6] or b[6] == 1 or (a[6] == 4 and b[6] == 25)):
            report['mobile texture larger, formats differ in alpha (kept)'] += 1
            continue
        res[k] = m
        report['textures taken from the mobile track (more pixels)'] += 1


def pc_textures(res, track, report):
    wanted = PC_TEXTURES.get(track)
    if not wanted:
        return
    pc = {r.name_hash: r for r in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                                                vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
          if r.type == vc.TEXTURE_TYPE and r.name_hash in wanted}
    for k, r in enumerate(res):
        if r.type != vc.TEXTURE_TYPE or r.name_hash not in wanted:
            continue
        d = pc[r.name_hash].gpu
        if d[:4] != b'DDS ':
            raise ValueError('PC texture %08x is not a .dds' % r.name_hash)
        h, w = struct.unpack_from('<2I', d, 12)
        mips = struct.unpack_from('<I', d, 28)[0]
        compressed = wanted[r.name_hash] != 32
        pos, gpu = 128, bytearray()
        for m in range(mips):
            lw, lh = max(w >> m, 1), max(h >> m, 1)
            n = ((lw + 3) // 4) * ((lh + 3) // 4) * 8 if compressed else lw * lh * 4
            gpu += d[pos:pos + n] + vc.guard(n)
            pos += n
        if pos != len(d):
            raise ValueError('PC texture %08x: %d of %d bytes used' % (r.name_hash, pos, len(d)))
        out = bytearray(r.payload)
        struct.pack_into('<2I', out, 12, w, h)
        struct.pack_into('<I', out, 28, mips)
        struct.pack_into('<I', out, 56, len(gpu))
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(out), r.fixups, bytes(gpu))
        report['textures taken from the PC track'] += 1


# Every track texture with more pixels on the PC (owner, 2026-11-17: "do all" - survey: 16-157 per track, +1-22 MB of texture
# memory per race, ~+250 MB add-on): the PC's .dds data (128-byte header, the mip chain without guards) in place of ours,
# after the mobile swap (so: the PC's copy if largest, else mobile's, else the Vita's). Engine ids: DXT1 4 (opaque
# variant), DXT3 5, DXT5 6, BGRA8 1 (the .dds A8R8G8B8 byte order). Taken only when no alpha is lost: our alpha formats
# (1 / 5 / 6) take DXT3 / DXT5 / BGRA8 only; ours without alpha (4 DXT1, 25 ETC1) take any. Normal maps, cubes, and .dds
# files of other formats left as they are (reported).
DDS_ENGINE = {b'DXT1': (4, 8), b'DXT3': (5, 16), b'DXT5': (6, 16)}


def pc_larger_textures(res, track, report):
    try:
        pcres = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                              vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    except (OSError, KeyError, ValueError, FileNotFoundError):
        return
    pc = {r.name_hash: r.gpu for r in pcres if r.type == vc.TEXTURE_TYPE and r.gpu and r.gpu[:4] == b'DDS '}
    for k, r in enumerate(res):
        if r.type != vc.TEXTURE_TYPE or r.name_hash not in pc or len(r.payload) <= 0x40:
            continue
        w0 = struct.unpack_from('<16I', r.payload)
        name = r.payload[0x40:r.payload.index(b'\0', 0x40)].decode('latin-1')
        d = pc[r.name_hash]
        h, w = struct.unpack_from('<2I', d, 12)
        if w0[8] or '_norm' in name or w * h <= w0[3] * w0[4]:
            continue
        mips = max(1, struct.unpack_from('<I', d, 28)[0])
        flags, fourcc, bits = struct.unpack_from('<I4sI', d, 80)
        rmask = struct.unpack_from('<I', d, 92)[0]
        if fourcc in DDS_ENGINE:
            fmt, block = DDS_ENGINE[fourcc]
        elif not flags & 4 and bits == 32 and rmask == 0x00ff0000:
            fmt, block = 1, None
        else:
            report['PC texture larger, .dds format not handled (kept)'] += 1
            continue
        if w0[6] in (1, 5, 6) and fmt == 4:
            report['PC texture larger, would lose alpha (kept)'] += 1
            continue
        pos, gpu = 128, bytearray()
        for m in range(mips):
            lw, lh = max(w >> m, 1), max(h >> m, 1)
            n = ((lw + 3) // 4) * ((lh + 3) // 4) * block if block else lw * lh * 4
            gpu += d[pos:pos + n] + vc.guard(n)
            pos += n
        if pos > len(d):
            report['PC texture larger, .dds shorter than its mips (kept)'] += 1
            continue
        out = bytearray(r.payload)
        struct.pack_into('<2I', out, 12, w, h)
        struct.pack_into('<I', out, 24, fmt)
        struct.pack_into('<I', out, 28, mips)
        struct.pack_into('<I', out, 56, len(gpu))
        res[k] = vc.Resource(r.type, r.version, r.header, bytes(out), r.fixups, bytes(gpu))
        report['textures taken from the PC track (more pixels)'] += 1


# Sky and backdrop textures with more pixels on the PC (owner, 2026-11-03; survey of every track's sky by name and hash: the main
# skies are the same size on both, these are the ones that are not). {track: {hash here: the PC's hash}}: a different hash is a
# low-resolution copy of the same image under another name hash (Classic A's star layers).
PC_SKY_TEXTURES = {
    'seasidehill2': {0x1857255b: 0x1857255b},       # sega_cloudfront_diff, 1024x256 -> 1024x512
    'billyhatcher': {0x1c54aa09: 0x1c54aa09},       # skydomestars_diff, 512 -> 1024
    'shinobi': {0x71c3921f: 0x71c3921f},            # backdrop_a_diff, 512 -> 1024
    'nights': {0x175cc06e: 0x175cc06e},             # cloudmulti_diff, 128 -> 256
    'starlightcarnival': {0x3c828c6b: 0x3c828c6b},  # horizon01light_diff, 512x128 -> 1024x256
    'classic_a': {0xd9e50cfc: 0x62abe5fb, 0x66766dbd: 0x0bc40cf2, 0x91fe85cb: 0xab042d0e},  # skydomestars foreground / background / noise
}


# PC HDR skies (A16B16G16R16F .dds, no mips) for a Vita sky under another name hash (owner, 2026-11-16: Graveyard Gig's sky
# "low quality" with a seam - survey: its Vita sky_diff is 2048x1024 DXT1, the PC's sky_b_diff the same panorama 1024x512 float;
# Samba Studios' Vita sky_diff is 512x256 DXT1, the PC's 1024x512 float). {track: {Vita hash: (PC hash, gamma, scale)}}:
# colour -> (min(x, 1) ^ (1 / gamma)) x scale + HDR_TAIL x max(0, x - 1), alpha 1, as half-float BGRA (engine format 13, as
# the Vita HDR skies), mips by 2x2 means. gamma / scale match the Vita copy's average: Samba PC 0.200 vs Vita 0.247 (x1.24);
# Graveyard Gig's PC sky is linear (0.016) - gamma 2.2 gives 0.138 vs 0.114 (x0.83).
PC_SKY_HDR = {'samba': {0xb4db61c2: (0xbfd7a239, 1.0, 1.24)},
              'houseofthedead': {0x1615f964: (0xc927f946, 2.2, 0.83)},
              # Shibuya (owner, 2026-12-17: "Why is the sky not the pc skybox?" - same 1024 x 512 image and material (x 8 8 10) on both,
              # so the 11-03 pixel survey skipped it; the Vita's copy is 8-bit linear, ~1.19x the PC's (medians 0.059 0.125 0.184 vs
              # 0.049 0.105 0.156), its sun boosted; the PC's float, sun to ~900): the PC's own values, gamma 1, scale 1
              'classic_b': {0x25729450: (0x25729450, 1.0, 1.0)}}  # (A/B 2026-12-17: trim still grey with the Vita sky - not the sky)


def _pc_sky_hdr(pc_r, name_hash, vita_r, gamma, scale):
    d = pc_r.gpu
    h, w = struct.unpack_from('<2I', d, 12)
    if d[84:88] != b'q\0\0\0':
        raise ValueError('PC sky %08x: not A16B16G16R16F' % pc_r.name_hash)
    px = struct.unpack_from('<%de' % (w * h * 4), d, 128)
    tail = vc.HDR_TAIL
    lvl = []  # BGRA floats
    for i in range(0, len(px), 4):
        rgb = [0.0 if x != x else max(0.0, min(x, 60000.0)) for x in px[i:i + 3]]
        c = [(min(x, 1.0) ** (1.0 / gamma)) * scale + tail * max(0.0, x - 1.0) for x in rgb]
        lvl += [c[2], c[1], c[0], 1.0]
    gpu, lw, lh, mips = bytearray(), w, h, 0
    while True:
        b = struct.pack('<%de' % len(lvl), *[min(x, 60000.0) for x in lvl])
        gpu += b + vc.guard(len(b))
        mips += 1
        if lw == 1 and lh == 1:
            break
        nw, nh = max(lw // 2, 1), max(lh // 2, 1)
        nxt = []
        for y in range(nh):
            for x in range(nw):
                for ch in range(4):
                    acc = 0.0
                    for dy in (0, 1):
                        for dx in (0, 1):
                            sx, sy = min(2 * x + dx, lw - 1), min(2 * y + dy, lh - 1)
                            acc += lvl[(sy * lw + sx) * 4 + ch]
                    nxt.append(acc / 4)
        lvl, lw, lh = nxt, nw, nh
    out = bytearray(0x40)
    struct.pack_into('<16I', out, 0, name_hash, 1, 0x40, w, h, 1, vc.HALF_FLOAT_FORMAT, mips, 0, 0, 0xb4000017, 0, 0, 0, len(gpu), 0)
    nm = vita_r.payload[0x40:]  # the converted Vita texture's own name (the runtime matches some textures by name)
    out += nm[:nm.index(b'\0') + 1]
    return vc.Resource(vc.TEXTURE_TYPE, vc.ANDROID_VERSION, vita_r.header, bytes(out), [(0x8, 0), (0x24, 0), (0x34, 0x10)], bytes(gpu))


def pc_sky_textures(res, track, report):
    hdr = PC_SKY_HDR.get(track)
    if hdr:
        pcs = {r.name_hash: r for r in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                                                     vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
               if r.type == vc.TEXTURE_TYPE and r.name_hash in {v[0] for v in hdr.values()}}
        for k, r in enumerate(res):
            if r.type == vc.TEXTURE_TYPE and r.name_hash in hdr:
                pch, gamma, scale = hdr[r.name_hash]
                res[k] = _pc_sky_hdr(pcs[pch], r.name_hash, r, gamma, scale)
                report['HDR skies taken from the PC'] += 1
    wanted = PC_SKY_TEXTURES.get(track)
    if not wanted:
        return
    import pc_model
    pc = {r.name_hash: r for r in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                                                vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
          if r.type == vc.TEXTURE_TYPE and r.name_hash in wanted.values()}
    for k, r in enumerate(res):
        if r.type == vc.TEXTURE_TYPE and r.name_hash in wanted:
            t = pc_model.pc_texture(pc[wanted[r.name_hash]])
            p = bytearray(t.payload)
            struct.pack_into('<I', p, 0, r.name_hash)
            res[k] = vc.Resource(t.type, t.version, t.header, bytes(p), t.fixups, t.gpu)
            report['sky textures taken from the PC'] += 1


def mobile_nodes(res, track, report):
    if track not in MOBILE_NODES or track not in TRACK_REPLACES:
        return
    import layout_learn
    ntype, pattern, textures = MOBILE_NODES[track]
    folder, stem = TRACK_REPLACES[track]
    z = layout_learn.obb()
    base = 'data/hd/data/levels/%s/%s.etc.' % (folder, stem)
    mob = {re.search(pattern, r.payload).group(0): r for r in vc.read_scene(z.read(base + 'cpu.sao'), z.read(base + 'gpu.sao'))
           if r.type == ntype and re.search(pattern, r.payload)}
    for k, r in enumerate(res):
        m = re.search(pattern, r.payload) if r.type == ntype else None
        if m and m.group(0) in mob:
            res[k] = mob[m.group(0)]
            report['nodes taken from the mobile track'] += 1
    have = {(r.type, r.name_hash) for r in res}
    for name in textures:
        t = mobile_texture(folder, name)
        if (t.type, t.name_hash) not in have:
            res.insert(next(i for i, r in enumerate(res) if r.type == vc.TEXTURE_TYPE), t)
            report['textures taken from the mobile track'] += 1
    # ... and their texture-reference records (type 0x7b0aae, name hash 0, payload names "<path>.texture"): the node
    # binds its textures through them; without one the sampler kept the 16x16 fallback even with the texture present
    # (capture 4828, 2026-10-25: all three water samplers still on texture 2)
    for name in textures:
        tag = b'/' + name + b'.texture'
        if any(r.type == TEXREF_TYPE and tag in r.payload for r in res):
            continue
        ref = next((r for r in mob_scene_resources(folder) if r.type == TEXREF_TYPE and tag in r.payload), None)
        if ref is None:
            report['*** mobile texture reference missing: %s' % name.decode()] += 1
            continue
        res.insert(next(i for i, r in enumerate(res) if r.type == TEXREF_TYPE), ref)
        report['texture references taken from the mobile track'] += 1
    if track in SKY_SPHERE_TRACKS:
        import sky_sphere
        vita_cube, mob_cube, mob_sky = SKY_SPHERE_TRACKS[track]
        cube = next((r for r in vita_sources(track) if r.type == vc.TEXTURE_TYPE and vita_cube in r.payload), None)
        if cube is None:
            report['*** Vita sky cubemap not found for the sphere map'] += 1
            return
        m = mobile_texture(folder, mob_sky)
        level0, _, _, _ = sky_sphere.build(cube, mobile_texture(folder, mob_cube), m, report)
        new = sky_sphere.texture_resource(m, level0)
        for k, r in enumerate(res):
            if r.type == m.type and r.name_hash == m.name_hash:
                res[k] = new
                report['water sphere map from the Vita sky'] += 1


# Distance fog (owner, 2026-10-26: Seaside Hill's distant scenery has no haze, the "really bright sun" of the Vita
# shots). Every fog node (SeFogInstanceNode, 0x0ebcd905), Vita and mobile alike, has its enable flag (parameters
# +0x14, payload +0x94) at 0, and SeFogInstanceNode::OnUpdateForSceneManagerTask (ELF 0x399244) then sends a fog cap
# of 0 (gFogParams.z): no fog on mobile. The Vita most likely draws it as a post pass (SlSceneFogTask) from the same
# parameters. With the flag set, the game's per-vertex fog uses them: colour x intensity (+0x80 rgba, +0x90),
# start / end / cap (+0x98, +0x9c, +0xa0).
FOG_NODE_TYPE = 0x0ebcd905
FOG_TRACKS = None  # every converted track (owner, 2026-10-26: Seaside Hill's haze looked right)
# ... except (Vita folder names): Samba Studios (Vita 'samba'; pale blue 0.63/0.81/1.0, 600-2500 units, cap 0.8) washed its
# giant set pieces (the hangar dinosaur, the gorillas) out to pale white; the Vita shows them saturated (owner's Vita
# shot, 2026-10-27) - an indoor studio, where the haze does not belong
# (Samba Studios back in 2026-12-18 - the PC has the same fog node (0.627 0.812 1.0, 600 - 2500, cap 0.8); owner: the PC's implementations)
FOG_EXCLUDE = set()


def enable_fog(track, allres, conv):
    if (FOG_TRACKS is not None and track not in FOG_TRACKS) or track in FOG_EXCLUDE:
        return
    for r in allres:
        if r.type == FOG_NODE_TYPE and len(r.payload) >= 0xa4 and struct.unpack_from('<I', r.payload, 0x94)[0] == 0:
            p = bytearray(r.payload)
            struct.pack_into('<I', p, 0x94, 1)
            r.payload = bytes(p)
            conv.report['fog enabled (Vita fog parameters)'] += 1


# Cameos (animated background set dressing: Samba's performers, Shinobi's koi, Starlight's Egg Chaser ships...):
# restored at the owner's request (2026-10-26). The mobile game still has the whole cameo system
# (CameoObjectManager / CameoObjectInstanceNode / CameoBehaviour*, 281 functions).
RESTORE_CAMEOS = True


def vita_mode_navs(track):
    """The mode suffixes of a Vita track's extra navigation files (finallevels/<track>/<track>_<mode>.navvita)."""
    vita_pack.find(VITA, 'finallevels/%s/%s.navvita' % (track, track))  # builds the index
    pre = 'finallevels/%s/%s_' % (track, track)
    return sorted(p[len(pre):-len('.navvita')] for p in vita_pack._INDEX[VITA][1] if p.startswith(pre) and p.endswith('.navvita'))


# AfterBurner's second ship's superstructure (owner, 2026-11-28: "the second ship is still missing the 'building' part"; "go ahead
# with the second ship"). The Vita baked it into the environment model, which is now the PC's; the PC places it as its own
# entity (se_entity_root_carriersuperstruct_c). The Vita's first-ship entity (carriersuperstruct_a_entity.mb) is copied here
# (after conversion, see below): its model definition (0941231b, named as the model: name hash = fnv1(model name)), the
# model itself and the root instance (0e874eed: name hash at +0x14, its definition's hash at +0x21c, world matrix +0x100..+0x13c,
# +0xf0 as the PC's). Every 'carriersuperstruct_a' becomes 'carriersuperstruct_c' (same length: no offset moves), the
# instance's unique id another; the instance takes the PC's placement of _c (252.6 -0.7 -1921.0, turned ~188 deg). The copied
# model is then replaced by the PC's _c (TRACK_PC_MODELS, by name). The radars (skeleton, animation, their nodes) and the
# collision are not copied: drawn only.
# (Run on the CONVERTED resources - conv.convert re-reads the Vita stream by index, so copies added before it were ignored and the
# keep indices shifted. The converted layouts differ from the Vita's, so everything is patched by value: the names (same length),
# the old hashes, the instance's unique id, the Vita placement bytes.)


# The same for the PC's other separately placed ships whose Vita counterparts were baked into the replaced environment and kept
# only their collision there (owner, 2026-11-28: "I also tapped where a boat should be that is invisible" - capture 6936, the
# camera 177 units from the PC's second battleship): PC model -> a stand-in name of exactly 20 characters (the template's
# 'carriersuperstruct_a' is replaced in place, so nothing moves), one instance per PC placement.
PC_PLACED_MODELS = [(b'carriersuperstruct_c', b'se_entity_root_carriersuperstruct_c.model'),
                    (b'battleship_saart_x01', b'se_entity_root_battleship.model'),
                    # (owner, same day: "the other ship in the water is still missing" - captures 5486 / 5753 by the PC's cruiser at
                    # 112 -42 -2058; the Vita's cruisers bake 023e8793 holds three others, at ~30 -1585, -290 -1790, 320 -1338)
                    (b'cruiserenemy_saart01', b'se_entity_root_cruiserenemy.model')]
# An instance holds three matrices: +0x80 and +0xc0 relative to its parent, +0x100 the world (owner: "second ship building is
# there now but in the wrong spot" - only the last row of the relative one had been set, under the template's parent, which
# sits at -54.1 0 -418.5 without rotation). Each copy: relative = the PC's world placement less that parent's translation.


def add_second_ship_building(res, report):
    old = b'carriersuperstruct_a'
    model_name = b'assets/default/levels/afterburner/scenes/carriersuperstruct_a_entity.mb:se_entity_root_carriersuperstruct_a_lod2.model'
    mh = vc.fnv1(model_name.decode())
    mhb = struct.pack('<I', mh)
    model = next((k for k, r in enumerate(res) if r.type == vc.MODEL_TYPE and r.name_hash == mh), None)
    defn = next((k for k, r in enumerate(res) if r.type != vc.MODEL_TYPE and r.type != ENTITY_INSTANCE_TYPE and model_name in bytes(r.payload)
                 and mhb in bytes(r.payload)), None)
    inst = next((k for k, r in enumerate(res) if r.type == ENTITY_INSTANCE_TYPE and mhb in bytes(r.payload) and
                 b'se_entity_root_carriersuperstruct_a.model[' in bytes(r.payload)), None)
    if model is None or defn is None or inst is None:
        report['*** PC-placed models: template nodes not found (model %s, definition %s, instance %s)' % (model, defn, inst)] += 1
        return
    vita = vc.read_scene(vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/afterburner/afterburner.mux.svt'))[0], b'')
    vinst = next((r for r in vita if r.type == ENTITY_INSTANCE_TYPE and b'se_entity_root_carriersuperstruct_a.model[' in bytes(r.payload)), None)
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/afterburner/afterburner.cpu.spc'), b'')
    if vinst is None:
        report['*** PC-placed models: the Vita template instance not found'] += 1
        return
    v_place = bytes(vinst.payload[0x80:0x140])
    vp = struct.unpack_from('<48f', vinst.payload, 0x80)
    parent_t = (vp[44] - vp[12], vp[45] - vp[13], vp[46] - vp[14])  # world t - relative t (both rotations identity)
    if any(abs(vp[k] - (1.0 if k in (0, 5, 10, 32, 37, 42) else 0.0)) > 1e-4 for k in list(range(12)) + list(range(32, 44))):
        report['*** PC-placed models: the template instance is rotated - the parent rule does not hold'] += 1
        return
    old_name = re.search(rb'[ -~]*se_entity_root_carriersuperstruct_a\.model\[[^\]]*\]', bytes(res[inst].payload)).group(0)
    ob = struct.pack('<I', vc.fnv1(old_name.decode('latin-1')))
    add = []
    for stand_in, pc_model_name in PC_PLACED_MODELS:
        assert len(stand_in) == len(old)
        new_mh = vc.fnv1(model_name.replace(old, stand_in).decode())
        new_mhb = struct.pack('<I', new_mh)
        places = []
        for r in pc:
            if r.type == ENTITY_INSTANCE_TYPE and pc_model_name + b'[' in bytes(r.payload):
                w = list(struct.unpack_from('<16f', r.payload, 0x100))  # the PC's world matrix
                rel = w[:12] + [w[12] - parent_t[0], w[13] - parent_t[1], w[14] - parent_t[2], w[15]]
                places.append(struct.pack('<16f', *rel) * 2 + struct.pack('<16f', *w))
        if not places:
            report['*** PC-placed models: no PC instance of %s' % pc_model_name.decode()] += 1
            continue

        def copy(r, word0=None):
            q = bytearray(bytes(r.payload).replace(old, stand_in).replace(mhb, new_mhb))
            if word0 is not None:
                struct.pack_into('<I', q, 0, word0)
            return q
        add.append((model, vc.Resource(res[model].type, res[model].version, res[model].header, bytes(copy(res[model], new_mh)),
                                       list(res[model].fixups), res[model].gpu)))
        add.append((defn, vc.Resource(res[defn].type, res[defn].version, res[defn].header, bytes(copy(res[defn])), list(res[defn].fixups),
                                      res[defn].gpu)))
        for n_place, place in enumerate(places):
            q = copy(res[inst])
            pat = re.escape(b'se_entity_root_' + stand_in + b'.model[') + rb'(\d)'
            m = re.search(pat, bytes(q))
            if m is None or q.count(v_place) != 1:
                report['*** PC-placed models: id / placement not found in the instance copy (%s)' % stand_in.decode()] += 1
                break
            q[m.start(1)] = ord('9') - n_place if q[m.start(1)] != ord('9') - n_place else ord('1')  # unique id, same length
            new_name = re.search(rb'[ -~]*' + re.escape(b'se_entity_root_' + stand_in + b'.model[') + rb'[^\]]*\]', bytes(q)).group(0)
            if q.count(ob) != 1:
                report['*** PC-placed models: instance name hash found %d times' % q.count(ob)] += 1
                break
            q = bytearray(bytes(q).replace(ob, struct.pack('<I', vc.fnv1(new_name.decode('latin-1')))).replace(v_place, place))
            add.append((inst, vc.Resource(res[inst].type, res[inst].version, res[inst].header, bytes(q), list(res[inst].fixups), res[inst].gpu)))
            report['PC-placed model %s at %.1f %.1f %.1f' % ((pc_model_name.decode(),) + struct.unpack_from('<3f', place, 0xb0))] += 1
    for at, r in sorted(add, key=lambda x: -x[0]):  # (after the originals; highest position first so the others stay valid)
        res.insert(at + 1, r)


# PC-only world-space models (geometry in world space, one instance at the origin, identity) added to a track: each a copy of a
# Vita template that is placed the same way - its model, model definition and instance with the template's name replaced by a
# stand-in of the same length (nothing moves) and a new instance id - then filled with the PC model by name (TRACK_PC_MODELS).
# Burning Rangers (owner, 2026-12-01, the PC environment: "is a replacement for the glass possible?", the underwater view "a blue
# void"): the PC's glass panes, glass tubes and start tanks; template the Vita's corridor lights (world space, at the origin).
# Their sector (PVS) tables are the PC's - valid on the Vita track: the two SlPvsData are byte-identical.
PC_WORLD_MODELS = {'burningrangers': (b'corridorlight_vita', [(b'glass_pc_saart_x01', b'se_entity_glass.model'),
                                                              (b'glasstube_pc_saart', b'se_entity_glass_tube.model'),
                                                              (b'starttanks_pc_x001', b'se_entity_starttanks.model')])}


def add_pc_world_models(res, track, report):
    if track not in PC_WORLD_MODELS:
        return
    old, pairs = PC_WORLD_MODELS[track]
    model_name = b'assets/default/levels/%s/scenes/%s_entity.mb:se_entity_root_%s.model' % (track.encode(), old, old)
    mh = vc.fnv1(model_name.decode())
    mhb = struct.pack('<I', mh)
    model = next((k for k, r in enumerate(res) if r.type == vc.MODEL_TYPE and r.name_hash == mh), None)
    defn = next((k for k, r in enumerate(res) if r.type not in (vc.MODEL_TYPE, ENTITY_INSTANCE_TYPE) and model_name in bytes(r.payload)
                 and mhb in bytes(r.payload)), None)
    inst = next((k for k, r in enumerate(res) if r.type == ENTITY_INSTANCE_TYPE and model_name + b'[' in bytes(r.payload)), None)
    if model is None or defn is None or inst is None:
        report['*** PC world models: template nodes not found (model %s, definition %s, instance %s)' % (model, defn, inst)] += 1
        return
    w = struct.unpack_from('<16f', res[inst].payload, 0x100)
    if any(abs(w[k] - (1.0 if k in (0, 5, 10, 15) else 0.0)) > 1e-4 for k in range(16)):
        report['*** PC world models: the template instance is not at the origin'] += 1
        return
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    old_name = re.search(rb'[ -~]*' + re.escape(model_name + b'[') + rb'[^\]]*\]', bytes(res[inst].payload)).group(0)
    ob = struct.pack('<I', vc.fnv1(old_name.decode('latin-1')))
    add = []
    for n_pair, (stand_in, pc_model_name) in enumerate(pairs):
        assert len(stand_in) == len(old), stand_in
        places = [r for r in pc if r.type == ENTITY_INSTANCE_TYPE and pc_model_name + b'[' in bytes(r.payload)]
        pw = [struct.unpack_from('<16f', r.payload, 0x100) for r in places]
        if len(pw) != 1 or any(abs(pw[0][k] - (1.0 if k in (0, 5, 10, 15) else 0.0)) > 1e-4 for k in range(16)):
            report['*** PC world models: %s not one instance at the origin (%d)' % (pc_model_name.decode(), len(pw))] += 1
            continue
        new_mh = vc.fnv1(model_name.replace(old, stand_in).decode())
        new_mhb = struct.pack('<I', new_mh)

        def copy(r, word0=None):
            q = bytearray(bytes(r.payload).replace(old, stand_in).replace(mhb, new_mhb))
            if word0 is not None:
                struct.pack_into('<I', q, 0, word0)
            return q
        add.append((model, vc.Resource(res[model].type, res[model].version, res[model].header, bytes(copy(res[model], new_mh)),
                                       list(res[model].fixups), res[model].gpu)))
        add.append((defn, vc.Resource(res[defn].type, res[defn].version, res[defn].header, bytes(copy(res[defn])), list(res[defn].fixups),
                                      res[defn].gpu)))
        q = copy(res[inst])
        m = re.search(re.escape(b'se_entity_root_' + stand_in + b'.model[') + rb'(\d)', bytes(q))
        if m is None or q.count(ob) != 1:
            report['*** PC world models: id / name hash not found in the instance copy (%s)' % stand_in.decode()] += 1
            continue
        d = ord('9') - n_pair
        q[m.start(1)] = d if q[m.start(1)] != d else ord('1')  # unique id, same length
        new_name = re.search(rb'[ -~]*' + re.escape(b'se_entity_root_' + stand_in + b'.model[') + rb'[^\]]*\]', bytes(q)).group(0)
        q = bytearray(bytes(q).replace(ob, struct.pack('<I', vc.fnv1(new_name.decode('latin-1')))))
        add.append((inst, vc.Resource(res[inst].type, res[inst].version, res[inst].header, bytes(q), list(res[inst].fixups), res[inst].gpu)))
        report['PC world model %s added (%s)' % (pc_model_name.decode(), track)] += 1
    for at, r in sorted(add, key=lambda x: -x[0]):
        res.insert(at + 1, r)


# PC-only models placed at their PC world matrix through a copy of a simple Vita template entity (one model, one definition): the
# template's name piece replaced by a stand-in of the same length (nothing moves), a new instance id, and the instance's relative
# matrices set so that template parent x relative = the PC's world matrix (the template's parent: world x relative^-1, scale + translation).
# Filled with the PC model by name (TRACK_PC_MODELS). Shibuya (owner, 2026-12-17: invisible subway walls / ceilings and grated floors):
# the PC keeps its subway tunnel and the track's construction pieces as their own models (tunnel_entity.mb se_entity_root_tunnel, the
# track's se_entity_trackconstruction_noshadow); the Vita baked them into the environment / track bakes this track's PC swap replaced.
# Template: the Vita's island water (islandwater_entity.mb:se_entity_island, parent scale 0.8).
PC_EXTRA_MODELS = {'classic_b': (b'islandwater_entity.mb:se_entity_island', [
    (b'tunnelsaart_entity.mb:se_entity_tunnel', b'tunnel_entity.mb:se_entity_root_tunnel.model['),
    (b'trackconstr_entity.mb:se_entity_trconx', b'se_entity_root_track|se_entity_trackconstruction_noshadow.model[')])}


def add_pc_extra_models(res, track, report):
    if track not in PC_EXTRA_MODELS:
        return
    old, pairs = PC_EXTRA_MODELS[track]
    model_name = b'assets/default/levels/%s/scenes/%s.model' % (track.encode(), old)
    mh = vc.fnv1(model_name.decode())
    mhb = struct.pack('<I', mh)
    model = next((k for k, r in enumerate(res) if r.type == vc.MODEL_TYPE and r.name_hash == mh), None)
    defn = next((k for k, r in enumerate(res) if r.type not in (vc.MODEL_TYPE, ENTITY_INSTANCE_TYPE) and model_name in bytes(r.payload)
                 and mhb in bytes(r.payload)), None)
    inst = next((k for k, r in enumerate(res) if r.type == ENTITY_INSTANCE_TYPE and model_name + b'[' in bytes(r.payload)), None)
    if model is None or defn is None or inst is None:
        report['*** PC extra models: template nodes not found (model %s, definition %s, instance %s)' % (model, defn, inst)] += 1
        return
    vita = vc.read_scene(vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))[0], b'')
    vinst = next((r for r in vita if r.type == ENTITY_INSTANCE_TYPE and model_name + b'[' in bytes(r.payload)), None)
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    v_place = bytes(vinst.payload[0x80:0x140])
    rel = struct.unpack_from('<16f', vinst.payload, 0x80)
    wld = struct.unpack_from('<16f', vinst.payload, 0x100)
    if any(abs(rel[k] - (1.0 if k in (0, 5, 10, 15) else 0.0)) > 1e-4 for k in range(12)) or \
            any(abs(wld[k]) > 1e-4 for k in (1, 2, 3, 4, 6, 7, 8, 9, 11)) or abs(wld[0] - wld[5]) > 1e-4 or abs(wld[0] - wld[10]) > 1e-4:
        report['*** PC extra models: the template is rotated - the parent rule does not hold'] += 1
        return
    ps = wld[0]  # the parent's uniform scale; its translation: world t - scale x relative t
    pt = [wld[12 + i] - ps * rel[12 + i] for i in range(3)]
    if bytes(res[inst].payload).count(v_place) != 1:
        report['*** PC extra models: the template placement not found in the converted instance'] += 1
        return
    old_name = re.search(rb'[ -~]*' + re.escape(model_name + b'[') + rb'[^\]]*\]', bytes(res[inst].payload)).group(0)
    ob = struct.pack('<I', vc.fnv1(old_name.decode('latin-1')))
    add = []
    for n_pair, (stand_in, pc_inst_name) in enumerate(pairs):
        assert len(stand_in) == len(old), (stand_in, len(stand_in), len(old))
        pci = [r for r in pc if r.type == ENTITY_INSTANCE_TYPE and pc_inst_name in bytes(r.payload)]
        if len(pci) != 1:
            report['*** PC extra models: %d PC instances of %s' % (len(pci), pc_inst_name.decode())] += 1
            continue
        w = struct.unpack_from('<16f', pci[0].payload, 0x100)
        if any(abs(w[k]) > 1e-4 for k in (1, 2, 3, 4, 6, 7, 8, 9, 11)):
            report['*** PC extra models: %s rotated (not handled)' % pc_inst_name.decode()] += 1
            continue
        r_ = [w[0] / ps, 0, 0, 0, 0, w[5] / ps, 0, 0, 0, 0, w[10] / ps, 0] + [(w[12 + i] - pt[i]) / ps for i in range(3)] + [1.0]
        place = struct.pack('<16f', *r_) * 2 + struct.pack('<16f', *w)
        new_mh = vc.fnv1(model_name.replace(old, stand_in).decode())
        new_mhb = struct.pack('<I', new_mh)

        def copy(r, word0=None):
            q = bytearray(bytes(r.payload).replace(old, stand_in).replace(mhb, new_mhb))
            if word0 is not None:
                struct.pack_into('<I', q, 0, word0)
            return q
        add.append((model, vc.Resource(res[model].type, res[model].version, res[model].header, bytes(copy(res[model], new_mh)),
                                       list(res[model].fixups), res[model].gpu)))
        add.append((defn, vc.Resource(res[defn].type, res[defn].version, res[defn].header, bytes(copy(res[defn])), list(res[defn].fixups),
                                      res[defn].gpu)))
        q = copy(res[inst])
        nm = model_name.replace(old, stand_in)
        m = re.search(re.escape(nm + b'[') + rb'(\d)', bytes(q))
        if m is None or q.count(ob) != 1:
            report['*** PC extra models: id / name hash not found in the instance copy (%s)' % stand_in.decode()] += 1
            continue
        d = ord('9') - n_pair
        q[m.start(1)] = d if q[m.start(1)] != d else ord('1')  # unique id, same length
        new_name = re.search(rb'[ -~]*' + re.escape(nm + b'[') + rb'[^\]]*\]', bytes(q)).group(0)
        q = bytearray(bytes(q).replace(ob, struct.pack('<I', vc.fnv1(new_name.decode('latin-1')))).replace(v_place, place))
        add.append((inst, vc.Resource(res[inst].type, res[inst].version, res[inst].header, bytes(q), list(res[inst].fixups), res[inst].gpu)))
        report['PC extra model %s added at scale %.3f (model %08x)' % (pc_inst_name.decode(), w[0], new_mh)] += 1
    for at, r in sorted(add, key=lambda x: -x[0]):
        res.insert(at + 1, r)


# PC-only models that hang on an animator (skeleton, one or a few rigid pieces a bone), baked static in world space: each piece's vertices,
# run boxes and culling sphere moved by instance world x bone rest pose, the skeleton dropped. They take a copy of the Vita environment bake's
# own nodes (model, definition, instance at the origin) under a stand-in name of the same length. Sky Sanctuary (2026-12-21): the corner building
# (615 KB), its tipped pillar, the pillar corner and the large tipped pillar are animated objects on the PC and part of the environment bake on the
# Vita (the building's bounds identical, -468 -62 -596 .. 56 125 -206); the PC's environment has nothing there, so its swap alone left holes. Rest
# pose: the small pieces do not fall as on the PC. (the crash pillar: on neither the Vita's track nor its collision - left out)
# track -> [(stand-in, 11 characters, PC model name, PC instance name without its LOD)]
PC_STATIC_MODELS = {'skysanctuary': [
    (b'pccornerbld', b'|se_animator_tippillar|se_entity_building.model'),
    (b'pctippillar', b'|se_animator_tippillar|se_entity_tippillar.model'),
    (b'pcpilcorner', b'|se_animator_flightpillarcorner|se_entity_flightpillarcorner.model'),
    (b'pctippedtop', b'|se_animator_pillartipped|se_entity_largepillartippedtop.model'),
    (b'pctippedbas', b'|se_animator_pillartipped|se_entity_largepillartippedbase.model')],
    # Seasonal Shrines' seasons (owner, 2026-12-21: "we can finally complete that task"): the PC's summer and autumn sets - trees, bushes, bamboo,
    # Fuji, distant land - and their ground decals, world-space bakes the Vita never had. All in the scene at once; the runtime draws the current
    # season's (overrides.cpp kSeasonModels). + the PC's rough-road decals. (third item 'world': no skeleton, nothing to bake)
    'shinobi': [
    (b'summermodel', b'se_entity_bakeddefinition_summermodels.model', 'world'),
    (b'autumnmodel', b'se_entity_bakeddefinition_autumnmodels.model', 'world'),
    (b'summerdecal', b'se_entity_decals_def_summer_decals.model', 'world'),
    (b'autumndecal', b'se_entity_decals_def_autumn_decals.model', 'world'),
    (b'roaddecalpc', b'se_entity_decals_def_instances.model', 'world')]}

# PC objects a track's Vita scene lacks, whole: their nodes as the PC has them (Vita and PC nodes are the same format: 1700 pairs of Graffiti City, sizes,
# versions and references alike), skeletons, animations and models, with the parent groups up to one the Vita has. By a piece of the name.
# Graffiti City (2026-12-23; first as still copies): the construction lifts, cut-out signs, roof fans, building m's part, mall props and an air
# conditioner (the PC's groups are called 3DS_Vita_Disabled_..), Cube (the Jet Set Radio character, a grind and jump), one more policeman and
# nine heavy ones. Without the lifts' collision (the mobile game's flight paths do not know them).
PC_OBJECTS = {'jetsetradio': (b'racebuildings_j|se_animator_rotatingfans', b'root_cutout_j', b'root_cutout_bfrms', b'root_constructionlift', b'root_cube',
                              b'airconditioner_b', b'mallprops_d', b'constructionbuilding_m|se_animator_constructionbuilding_m1', b'root_policeman'),
              # Chilly Castle (2026-12-23): 14 more chicks, the flags on the PC's definitions
              'billyhatcher': (b'root_chickvillager01', b'root_chickvillager02', b'entity_chickvillager03', b'root_flag_d'),
              # Adder's Lair (2026-12-23): the road by the lap (lap_01, the broken lap_02 with its collision, the piece lap 3 loses), the warrior statues
              'goldenaxe': (b'se_entity_root_track|se_entity_lap_0', b'se_entity_root_track|se_entity_remove_lap_03', b'warriorstatues')}
# ... Vita nodes the PC's copy (same id) replaces: events that switch such objects; and Vita nodes with no PC counterpart, taken away. Adder's Lair: the
# PC's Volcanoe_Lap2 (lap_01 off, lap_02 and the lap 3 piece on), the two that take the lap 3 piece away, the cave exit's (the collision there), the
# blue flames; the Vita's own dropout pieces (lap 2, lap 3, each with its collision) and its instance of the lap 3 collision (the PC's: f2067419)
PC_OBJECT_TAKE = {'goldenaxe': {0x1c830c56, 0x518bcb61, 0x3dfebabd, 0xf0eaf887, 0xee0ac380}}
PC_OBJECT_DROP = {'goldenaxe': {0x942dec69, 0xa9f21934, 0xe25d97ac, 0xfadd35ee, 0x5c852c91}}
PC_OBJECTS_COLLIDE = {'goldenaxe'}  # (tracks whose PC objects bring their collision)
PC_OBJECT_DATA = (vc.MODEL_TYPE, vc.SKELETON_TYPE, vc.ANIM_TYPE)
PC_OBJECT_COLLISION = (0x004d9bcb, 0x08fe4509)
PC_INSTANCE_TYPES = (0x0e874eed, 0x0cec5b91, 0x01b63e0c, 0x0e8f4954)


def _node_id(r):
    """A scene node's hash (payload +0x14: of its own name, in the node's strings), or None."""
    if r.type in PC_OBJECT_DATA + (vc.MATERIAL_TYPE, vc.TEXTURE_TYPE, vc.COLLISION_TYPE) or len(r.payload) < 0x40:
        return None
    p = bytes(r.payload)
    h = struct.unpack_from('<I', p, 0x14)[0]
    return h if any(vc.fnv1(x.decode()) == h for x in re.findall(rb'[ -~]{4,}', p)) else None


# {track: {PC node: the Vita's of the same thing under another name}}: PC objects hung on the Vita's rig (Egg Hangar's ships: root_spaceship, there root_spaceship_lod2)
PC_OBJECT_ALIAS = {}
# {track: {PC model: the Vita entity that has no model in its scene}}
PC_OBJECT_MODELS = {}


def pc_objects(track):
    """(data, nodes, replaced): the PC resources of PC_OBJECTS[track] in the PC's order; the ids of Vita nodes they take the place of."""
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), b'')
    node = {}
    for r in pc:
        i = _node_id(r)
        if i:
            node[i] = r
    alias, models = PC_OBJECT_ALIAS.get(track, {}), PC_OBJECT_MODELS.get(track, {})
    have = {_node_id(r) for r in vita_sources(track)} - {None}
    if not set(alias.values()) | set(models.values()) <= have:
        raise ValueError('PC objects: the Vita lacks a node to hang on')
    have |= set(alias)
    keys = PC_OBJECTS[track]
    mine = {i for i, r in node.items() if any(k in bytes(r.payload) for k in keys)}
    # (instances the Vita kept without their definitions - the roof fans, building m's part: the PC's in their place)
    lost = {i for i in mine & have if node[i].type in PC_INSTANCE_TYPES and any(k in bytes(node[i].payload) for k in keys if b'|' in k)}
    take = PC_OBJECT_TAKE.get(track, set())
    if not take <= set(node):
        raise ValueError('PC objects: the PC lacks a node to take')
    lost |= take
    collide = track in PC_OBJECTS_COLLIDE
    todo, got = [i for i in mine | take if i not in have or i in lost], set()
    while todo:
        i = todo.pop()
        if i in got or (node[i].type in PC_OBJECT_COLLISION and not collide):
            continue
        got.add(i)
        p = bytes(node[i].payload)
        for o in range(0x18, len(p) - 3):  # (the references: in the unaligned tail, after the names)
            h = struct.unpack_from('<I', p, o)[0]
            if h in node and h not in got and (h not in have or h in lost):
                todo.append(h)
    data = [r for r in pc if (r.type in PC_OBJECT_DATA or (collide and r.type == vc.COLLISION_TYPE)) and (r.name_hash in got or r.name_hash in models)]
    skels = {struct.unpack_from('<I', r.payload, o)[0] for r in data for o, i in r.fixups if i >> 4 == vc.SKELETON_TYPE}
    if not skels <= {r.name_hash for r in data if r.type == vc.SKELETON_TYPE} | set(alias):
        raise ValueError('PC objects: a skeleton is missing')

    def hung(r):  # (its references to the PC's rig: the Vita's)
        q = bytes(r.payload)
        for a, b in alias.items():
            q = q.replace(struct.pack('<I', a), struct.pack('<I', b))
        return r if q == bytes(r.payload) else vc.Resource(r.type, r.version, r.header, q, list(r.fixups), r.gpu)
    return data, [hung(r) for r in pc if _node_id(r) in got and node[_node_id(r)] is r], lost | PC_OBJECT_DROP.get(track, set())


def add_pc_objects(res, track, conv):
    if track not in PC_OBJECTS:
        return
    import pc_anim
    data, nodes, lost = pc_objects(track)
    res[:] = [r for r in res if _node_id(r) not in lost]
    have = {(r.type, r.name_hash) for r in res if r.type in PC_OBJECT_DATA + (vc.COLLISION_TYPE,)}
    out = []
    for r in data:
        if r.type == vc.COLLISION_TYPE and (r.type, r.name_hash) in have:
            continue  # (on both: pc_collision_swap's)
        if (r.type, r.name_hash) in have:
            raise ValueError('PC objects: %08x %08x is in the scene already' % (r.type, r.name_hash))
        if r.type == vc.MODEL_TYPE:  # (a stand-in with its hash and name: pc_model.upgrade_scene brings the model, its materials and pictures)
            name = _pc_model_name(r)
            q = struct.pack('<I', PC_OBJECT_MODELS.get(track, {}).get(r.name_hash, r.name_hash)) + name + b'\0' * (4 - len(name) % 4)
            fx = []
            for o, i in r.fixups:  # (on the Vita's skeleton: the stand-in's, which upgrade_scene keeps)
                h = struct.unpack_from('<I', r.payload, o)[0]
                if i >> 4 == vc.SKELETON_TYPE and h in PC_OBJECT_ALIAS.get(track, {}):
                    fx.append((len(q), i))
                    q += struct.pack('<I', PC_OBJECT_ALIAS[track][h])
            out.append(vc.Resource(r.type, vc.ANDROID_VERSION, r.header, q, fx, b''))
        elif r.type == vc.COLLISION_TYPE:
            out.append(vc.convert_collision(r))
        else:
            q = vc.header_swap(r)
            q = (pc_anim.convert_anim(q) or q) if r.type == vc.ANIM_TYPE else q
            out.append(vc.Resource(q.type, vc.ANDROID_VERSION, r.header, q.payload, list(q.fixups), q.gpu))
    at = max(k for k, r in enumerate(res) if r.type in PC_OBJECT_DATA) + 1
    res[at:at] = out
    out = []
    for r in nodes:
        if r.type in vc.NODE_RULE_TYPES:
            out.append(vc.convert_node_rule(r))
        else:
            if r.type not in conv.learned:
                conv.learned[r.type] = vc.LearnedConverter(r.type)
            out.append(conv.learned[r.type].convert(r))
    types = {r.type for r in nodes}
    at = max(k for k, r in enumerate(res) if r.type in types) + 1
    res[at:at] = out
    conv.report['PC objects added whole (%s): %d nodes, %d models, skeletons and animations; %d Vita nodes replaced' % (track, len(nodes), len(data), len(lost))] += 1


def _pc_model_name(r):
    for x in re.findall(rb'[ -~]{8,}', bytes(r.payload)):
        for m in re.finditer(rb'\.model', x):  # (the name may run on: '.modelResource', and up against bytes before it)
            for b in {0, max(x.find(b'assets/'), 0)}:
                if vc.fnv1(x[b:m.end()].decode()) == r.name_hash:
                    return x[b:m.end()]
    raise ValueError('PC objects: no name for model %08x: %s' % (r.name_hash, re.findall(rb'[ -~]{8,}', bytes(r.payload))[:4]))
PC_STATIC_NAME = b'environment:se_entity_afterburn_bakeddefinition_%s.model'
PC_STATIC_INST = b'SE_ENTITY_AFTERBURN_BakedInstance_%s'


def pc_static_hashes(track):
    return {vc.fnv1((PC_STATIC_NAME % s_[0]).decode()) for s_ in PC_STATIC_MODELS.get(track, [])}


def add_pc_static_models(res, track, report):
    if track not in PC_STATIC_MODELS:
        return
    name, iname = PC_STATIC_NAME % b'environment', PC_STATIC_INST % b'Environment'
    if not any(r.type == ENTITY_INSTANCE_TYPE and iname in bytes(r.payload) for r in res):
        iname = PC_STATIC_INST % b'environment'  # (Shinobi's spelling)
    hb, ib = struct.pack('<I', vc.fnv1(name.decode())), struct.pack('<I', vc.fnv1(iname.decode()))
    model = [k for k, r in enumerate(res) if r.type == vc.MODEL_TYPE and r.payload[:4] == hb]
    defn = [k for k, r in enumerate(res) if r.type == ENTITY_DEF_TYPE and name in bytes(r.payload)]
    inst = [k for k, r in enumerate(res) if r.type == ENTITY_INSTANCE_TYPE and iname in bytes(r.payload)]
    if (len(model), len(defn), len(inst)) != (1, 1, 1):
        raise ValueError('PC static models: template nodes %d %d %d' % (len(model), len(defn), len(inst)))
    w = struct.unpack_from('<16f', res[inst[0]].payload, 0x100)
    if any(abs(w[k] - (1.0 if k in (0, 5, 10, 15) else 0.0)) > 1e-4 for k in range(16)):
        raise ValueError('PC static models: the template instance is not at the origin')
    add = []
    for si in [s_[0] for s_ in PC_STATIC_MODELS[track]]:
        assert len(si) == len(b'environment'), si
        nn, ni = PC_STATIC_NAME % si, PC_STATIC_INST % si
        for k in (model[0], defn[0], inst[0]):
            r = res[k]
            q = bytes(r.payload)
            if r.type == ENTITY_INSTANCE_TYPE:
                if q.count(ib) != 1 or q.count(hb) != 1:
                    raise ValueError('PC static models: the instance holds its hashes %d / %d times' % (q.count(ib), q.count(hb)))
                q = q.replace(iname, ni).replace(ib, struct.pack('<I', vc.fnv1(ni.decode()))).replace(hb, struct.pack('<I', vc.fnv1(nn.decode())))
            elif r.type == vc.MODEL_TYPE:  # (its hash is word 0; the geometry comes with the PC model)
                q = struct.pack('<I', vc.fnv1(nn.decode())) + q.replace(name, nn)[4:]
            else:
                q = q.replace(name, nn).replace(hb, struct.pack('<I', vc.fnv1(nn.decode())))
            add.append((k, vc.Resource(r.type, r.version, r.header, q, list(r.fixups), r.gpu)))
        report['PC static model %s added (%s)' % (si.decode(), track)] += 1
    for at, r in sorted(add, key=lambda x: -x[0]):
        res.insert(at + 1, r)


def pc_static_copies(pc, track):
    """The entries of PC_STATIC_MODELS with a number instead of 'world': that placement (sorted by position) of a PC model placed several times.
    Each becomes a model of its own - the PC's under another name of the same length ('root_' -> 'roo<n>_') - with its one placement."""
    for si, name, *world in PC_STATIC_MODELS.get(track, []):
        if not world or not isinstance(world[0], int):
            continue
        n, base = world[0], pc_static_base(name)
        k = [i for i, r in enumerate(pc) if r.type == vc.MODEL_TYPE and base in bytes(r.payload)]
        inst = sorted((r for r in pc if r.type == ENTITY_INSTANCE_TYPE and base + b'[' in bytes(r.payload)),
                      key=lambda r: struct.unpack_from('<3f', r.payload, 0x130))
        if len(k) != 1 or n >= len(inst):
            raise ValueError('PC static copy %s: %d models, %d placements' % (name.decode(), len(k), len(inst)))
        for r in (pc[k[0]], inst[n]):
            pc.append(vc.Resource(r.type, r.version, r.header, bytes(r.payload).replace(base, name), list(r.fixups), r.gpu))


def pc_static_base(name):
    return re.sub(rb'roo\d_', b'root_', name)


def pc_static_bake(pc, track, report):
    import pc_model
    pc_static_copies(pc, track)
    for si, pc_name, *world in PC_STATIC_MODELS.get(track, []):
        if world and world[0] == 'world':
            r0 = [r for r in pc if r.type == vc.MODEL_TYPE and pc_name in bytes(r.payload)]
            if len(r0) != 1 or any(i >> 4 == vc.SKELETON_TYPE for _, i in r0[0].fixups):
                raise ValueError('PC static model %s: %d models, or on a skeleton' % (pc_name.decode(), len(r0)))
            continue
        k = [i for i, r in enumerate(pc) if r.type == vc.MODEL_TYPE and pc_name in bytes(r.payload)]
        inst = [r for r in pc if r.type == ENTITY_INSTANCE_TYPE and pc_name + b'[' in bytes(r.payload)]
        if len(k) != 1 or len(inst) != 1:
            raise ValueError('PC static bake: %s: %d models, %d instances' % (pc_name.decode(), len(k), len(inst)))
        r0 = pc[k[0]]
        sh = next((struct.unpack_from('<I', r0.payload, o)[0] for o, i in r0.fixups if i >> 4 == vc.SKELETON_TYPE), None)
        W = _skel_worlds(next(r for r in pc if r.type == vc.SKELETON_TYPE and r.name_hash == sh))[2] if sh is not None else []
        w = struct.unpack_from('<16f', inst[0].payload, 0x100)
        I = [[w[4 * c + i] for c in range(4)] for i in range(4)]
        p, gpu, fix = bytearray(r0.payload), bytearray(r0.gpu), dict(r0.fixups)
        rb = struct.unpack_from('<I', p, 12)[0]
        m = struct.unpack_from('<24I', p, rb)
        ib = struct.unpack_from('<11I', p, m[22])
        if ib[4] != 2 or m[23]:
            raise ValueError('PC static bake: index buffer of %s' % pc_name.decode())
        idx = struct.unpack_from('<%dH' % ib[3], r0.gpu, ib[6])
        o, bone, seg_bone, sph_bone = m[11], -1, {}, {}
        while True:
            t, size = struct.unpack_from('<HH', p, o)
            if t == 2 or size == 0:
                break
            if t == 0:  # CmdTestVisibility: sphere +4, bone +6, visibility attribute +8
                sp, bone = struct.unpack_from('<Hh', p, o + 4)
                sph_bone.setdefault(sp, set()).add(bone)
                struct.pack_into('<hi', p, o + 6, -1, -1)
            elif t == 10:
                if struct.unpack_from('<h', p, o + 4)[0] != -1:
                    raise ValueError('PC static bake: command 10 of %s on a bone' % pc_name.decode())
                bone = -1
                struct.pack_into('<i', p, o + 6, -1)
            elif t == 1:
                sg = struct.unpack_from('<H', p, o + 4)[0]
                seg_bone.setdefault(sg, set()).add(bone)
                struct.pack_into('<h', p, o + 6, -1)
                struct.pack_into('<I', p, o + 0x10, 0)  # (no material animation: its values are the skeleton's attributes, gone here - Graffiti City's crash, 2026-12-23)
            else:
                raise ValueError('PC static bake: render command %d in %s' % (t, pc_name.decode()))
            o += size
        if any(len(b) != 1 for b in list(seg_bone.values()) + list(sph_bone.values())):
            raise ValueError('PC static bake: a piece of %s on two bones' % pc_name.decode())
        mat = lambda b: _m4mul(I, W[b]) if b >= 0 else I
        def pt(C, v):
            return [sum(C[i][c] * v[c] for c in range(3)) + C[i][3] for i in range(3)]
        def dirn(C, v):
            d = [sum(C[i][c] * v[c] for c in range(3)) for i in range(3)]
            l = math.sqrt(sum(x * x for x in d)) or 1.0
            return [x / l for x in d]
        def box(C, cen, ext):
            return pt(C, cen), [sum(abs(C[i][c]) * ext[c] for c in range(3)) for i in range(3)]
        done = {}  # (vertex position in the data, element offset) -> bone
        boxes = {}
        for sg, bs in seg_bone.items():
            b = next(iter(bs))
            C = mat(b)
            # (normals under a non-uniform scale: the inverse transpose)
            N = [list(x) for x in zip(*_m4inv(C)[:3])][:3]
            N = [n + [0.0] for n in N]
            x = struct.unpack_from('<14I', p, m[10] + pc_model.SEG_SIZE * sg)
            decl = struct.unpack_from('<7I', p, x[6])
            els = [struct.unpack_from('<HHBBBB', p, decl[4] + 8 * i) for i in range(decl[3])]
            st = [struct.unpack_from('<11I', p, s) for s in x[7:10] if s]
            if x[11] or any(fix.get(s + 24, 0x10) == 0 for s in x[7:10] if s):
                raise ValueError('PC static bake: %s is skinned' % pc_name.decode())
            used = set()
            for q in range(x[4]):
                ro = x[5] + 0x2c * q
                f, c = struct.unpack_from('<2I', p, ro + 0x18)
                used |= set(idx[x[3] + f:x[3] + f + c])
                if boxes.setdefault(ro, b) != b:
                    raise ValueError('PC static bake: a run box of %s on two bones' % pc_name.decode())
                cen, ext = box(C, struct.unpack_from('<3f', p, ro), struct.unpack_from('<3f', p, ro + 12))
                struct.pack_into('<6f', p, ro, *cen, *ext)
            for v in used:
                for s_, eo, et, ec, eu, ei in els:
                    if eu not in (0, 1, 4, 5):
                        continue
                    at = st[s_][6] + (x[2] + v) * st[s_][4] + eo
                    if at in done:
                        if done[at] != b:
                            raise ValueError('PC static bake: a vertex of %s on two bones' % pc_name.decode())
                        continue
                    done[at] = b
                    fm = {vc.FLOAT_TYPE: '<3f', vc.HALF_TYPE: '<3e'}[et]
                    val = struct.unpack_from(fm, gpu, at)
                    struct.pack_into(fm, gpu, at, *(pt(C, val) if eu == 0 else dirn(N if eu == 1 else C, val)))
        for si_ in range(m[12]):  # culling spheres: centre, radius; box centre; half extents (0: the whole model's)
            bs = sph_bone.get(si_)
            C = mat(next(iter(bs)) if bs else -1)
            e = m[13] + 48 * si_
            sp = struct.unpack_from('<12f', p, e)
            sc = max(math.sqrt(sum(C[i][c] ** 2 for i in range(3))) for c in range(3))
            cen, ext = box(C, sp[4:7], sp[8:11])
            struct.pack_into('<12f', p, e, *pt(C, sp[0:3]), sp[3] * sc, *cen, sp[7], *ext, sp[11])
        for word, val in ((3, 0), (5, 0), (7, 0), (14, 0xffffffff), (15, 0xffffffff), (16, 0xffffffff)):  # (as a model without a skeleton)
            struct.pack_into('<I', p, rb + 4 * word, val)
        pc[k[0]] = vc.Resource(r0.type, r0.version, r0.header, bytes(p), [(o_, i_) for o_, i_ in r0.fixups if i_ >> 4 != vc.SKELETON_TYPE], bytes(gpu))
        report['PC static bake: %s, %d pieces, %d vertex elements' % (si.decode(), len(seg_bone), len(done))] += 1


def track_files(conv, track):
    """{OBB-style path: bytes} for a Vita-only track: scene, navigation (.navvita is the .navdroid format: Shinobi's and
    OutRun's are byte-identical between the builds), ghosts (same format; the mobile game reads ghost_wt_class_*,
    the Vita has ghost_class_* for the new tracks: used under the mobile names)."""
    if track in LIGHT_BAKE_TRACKS:
        register_light_bake(track)
    # (the whole track's materials - the pad pool is the shared effects' boostshadow_constantd, not a PC track model's)
    conv.ctx.hide_materials = PC_HIDDEN_MATERIALS.get(track, set())
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    allres = vc.read_scene(s[0], b'')
    # the mobile tracks dropped the cameo objects (animated background set dressing: Samba 3,864 generic nodes on the
    # Vita, 3 on Android); their node layouts are the least covered by pairs, so they are dropped here too
    # ... and so are their models, skeletons, animations, materials and nodes (assets/default/cameos/...): drawn
    # without the cameo objects their skinning was never set up (device crash 2026-10-21, cameos/mk_masks/monkey_05a).
    # Their textures stay (track materials share some); nothing kept references a dropped resource.
    keep = set(range(len(allres))) if RESTORE_CAMEOS else \
        {k for k, r in enumerate(allres) if not ((r.type == CAMEO_TYPE and b'CameoObject' in r.payload[:0x200]) or
                                                 (b'/cameos/' in r.payload and r.type != vc.TEXTURE_TYPE))}
    conv.report['cameo resources dropped'] += len(allres) - len(keep)
    # Vita-only set pieces the mobile version of the same track left out (MOBILE_DROPPED_ENTITIES): dropped with
    # their models, nodes and materials (every reference to them stays inside the group)
    for k, r in enumerate(allres):
        if k in keep and r.type != vc.TEXTURE_TYPE and any(m in r.payload for m in MOBILE_DROPPED_ENTITIES.get(track, ()) + MOBILE_DROPPED_ENTITIES['*']):
            keep.discard(k)
            conv.report['Vita-only set pieces mobile left out, dropped'] += 1
    # ... and the star pickups' item-box points: pod instances (type 0x01e95dc8) whose MessageHash (payload +368) is
    # 0x54d8412f, the All-Star coin (WeaponPodInstanceNode::IsAllStarCoin): with their models gone they still
    # collected with the chime (owner, 2026-10-24). Mobile tracks have none.
    for k, r in enumerate(allres):
        if k in keep and r.type == STAR_POD_TYPE and r.payload[368:372] == struct.pack('<I', STAR_POD_MESSAGE):
            keep.discard(k)
            conv.report['star-coin pick-up points dropped'] += 1
    # speed lines (genericfx/scenes/speedlines_entity: the Super Monkey Ball screen streaks): the track's own copies of
    # the shared genericfx definitions (no name hash, so not caught above) drew the effect stretched on wide screens;
    # dropped at the owner's request (2026-10-21)
    # (kept since 2026-11-01, owner: wanted back - DROP_SPEED_LINES)
    for k, r in enumerate(allres):
        if DROP_SPEED_LINES and k in keep and (b'genericfx/scenes/speedlines' in r.payload[:0x400] or b'speed_mod_diff' in r.payload[:0x400]):
            keep.discard(k)
            conv.report['speed-line effect resources dropped'] += 1
    # shadow-caster proxies (Monkey Ball's shadowcaster_a / shadowcastor_entity): meshes the Vita only renders into its
    # shadow maps; one was placed with an ordinary entity node, so on mobile it was drawn as solid black shapes in the
    # arches before the whirlpool (found from the camera position in the owner's log, 2026-10-21)
    for k, r in enumerate(allres):
        if k in keep and r.type != vc.TEXTURE_TYPE and re.search(rb'scenes/shadowcast[a-z_]*\.mb', r.payload):
            keep.discard(k)
            conv.report['shadow-caster proxies dropped'] += 1
    # the Vita tracks embed copies of the shared effect scenes' definitions (~1,000 particle systems / emitters /
    # styles / entities each, no name hash); on mobile they come once from genericfx etc. The track copies shadowed
    # them: no drift-level exhaust glow on any converted track (owner, 2026-10-22). Dropped, except names the stock
    # tracks keep too (genericfx texture definitions, a gravity affector); instance nodes stay (resolve by name).
    shared_defs, stock_kept = shared_scene_definitions()
    for k, r in enumerate(allres):
        if k in keep and r.type != vc.TEXTURE_TYPE:
            lab = _def_label(r)
            if lab in shared_defs and lab not in stock_kept and r.type not in instance_types():
                keep.discard(k)
                conv.report['shared effect definitions left to the shared scenes'] += 1
    # stand-ins of racer parts (Monkey Ball: tails_car_standin's animator and idle stream, under the names of Tails's
    # real car animator): registered by the track, they took the place of Tails's own (crash in SlMaterial2::Instance
    # when Tails was raced there, 2026-10-21). Racer textures (characters/common_library) stay.
    for k, r in enumerate(allres):
        if k in keep and r.type != vc.TEXTURE_TYPE and re.search(rb'assets/default/characters/(?!common_library/)', r.payload[:0x400]):
            keep.discard(k)
            conv.report['racer stand-ins dropped'] += 1
    # resources the mobile game loads from its shared scenes (weapons, genericfx: always loaded in a race) are left to
    # those: a second copy registered by the track broke the weapon pufferfish's skinning (device crash 2026-10-21)
    shared = shared_scene_resources()
    # ... except textures the track's own materials use: every stock track keeps its own copy of such textures too (the
    # material is bound from the track's scene). Dragon Canyon's blue wall arrows (material 0x97c3d1ff,
    # constcolour_d_nontonemapped x (0.1, 3, 50)) lost gatearrowsgrey_a_diff (0x00d9ea27, also in genericfx) and drew
    # whatever texture was still bound, the water's noise map: big blotchy cyan sheets (owner, 2026-10-24).
    used_textures = {struct.unpack_from('<I', r.payload, o)[0] for k, r in enumerate(allres)
                     if k in keep and r.type == vc.MATERIAL_TYPE for o, i in r.fixups
                     if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE}
    # ... and textures the track's own particle styles name (owner, 2026-11-17: Adder's Lair's giant skeleton lost the blue
    # flames in its palms, the smoke stayed - SeDefinitionParticleSystem_BlueFlames_01's flame / glow styles name fire_01_diff
    # and white_bullet_diff by hash in their data (no fixup; e.g. Style_Flame_A at +464), both also in genericfx, so both were
    # left to it - and a style finds its texture in its own scene, as the stock GoldenAxe scene keeps both)
    style_tex = {r.name_hash for r in allres if r.type == vc.TEXTURE_TYPE and (r.type, r.name_hash) in shared}
    style_blobs = [r.payload for k, r in enumerate(allres) if k in keep and r.type == PARTICLE_STYLE_TYPE]
    used_textures |= {h for h in style_tex if any(struct.pack('<I', h) in b for b in style_blobs)}
    for k, r in enumerate(allres):
        if k in keep and r.type == vc.TEXTURE_TYPE and r.name_hash in used_textures and (r.type, r.name_hash) in shared:
            conv.report['shared textures kept for the track\'s own materials'] += 1
            continue
        if k in keep and r.name_hash and (r.type, r.name_hash) in shared:
            keep.discard(k)
            conv.report['resources left to shared scenes'] += 1
        elif k in keep and r.type in MOBILE_ABSENT_TYPES:
            keep.discard(k)
            conv.report['node types the mobile tracks do not use, dropped'] += 1
    # a replaced mobile track: materials it shares with that mobile scene use that scene's own shaders (constant
    # layouts differ between scenes: vita_convert.MaterialContext.prefer_scene)
    if track in TRACK_REPLACES:
        folder, stem = TRACK_REPLACES[track]
        n = conv.ctx.prefer_scene('data/hd/data/levels/%s/%s.etc.cpu.sao' % (folder, stem))
        conv.report["materials offered the mobile scene's own shader"] += n
    try:
        vc.WATER13_PC_UVS = track in PCWATER_UV_TRACKS
        res = conv.convert(s[0], s[1], keep=keep)
    finally:
        conv.ctx.prefer_scene(None)
    # (mobile_furniture: tried for the cyan sheets on 2026-10-24, wrong cause, not applied)
    rehash_racer_shader_copies(res, conv.report)
    if track == 'afterburner':
        add_second_ship_building(res, conv.report)
    add_pc_world_models(res, track, conv.report)
    add_pc_extra_models(res, track, conv.report)
    add_pc_static_models(res, track, conv.report)
    add_pc_objects(res, track, conv)
    mobile_nodes(res, track, conv.report)
    mobile_water_renderables(res, track, conv.report)
    mobile_vegetation(res, track, conv.report)
    mobile_model_swaps(res, track, conv.report)
    retarget_textures(res, track, conv.report)
    mobile_larger_textures(res, track, conv.report)
    pc_textures(res, track, conv.report)
    pc_larger_textures(res, track, conv.report)
    shared_cube_upgrade(res, track, conv.report)
    pc_sky_textures(res, track, conv.report)
    bake_capsule_colours(res, conv.report)
    pc_far_capsules(res, conv)
    pc_track_models(res, track, conv)
    rainbows_without_depth(res, conv.report)
    swap_water_normals(res, conv.report)
    # boost pads (owner, 2026-10-28: Shinobi's Boost Race, World Tour event 15, showed only the pads' light): the
    # mobile game modes' own pad instances (GameModeData\BoostRace\<Track>_Data, mobile's) use the track's pad
    # resources, whose Vita copies differ in layout (all 6 on Shinobi: 0x0a8f3129 16 bytes shorter, entity vertex data
    # 4-40 bytes off); the mobile track's own pad resources are used on every mobile track rebuilt from the Vita
    mobile_layers(res, track, conv.report)
    pc_switched_off_folders(res, track, conv.report)
    pc_collision_shapes(res, track, conv.report)
    pc_collision_swap(res, track, conv.report)
    collision_cuts(res, track, conv.report)
    widen_dynamic_objects(res, conv.report)
    vita_only_off(res, track, conv.report)
    # (mobile's pad resources were tried here, 2026-10-29, and taken out again: they carry mobile's sector tables, so
    # with the Vita's PVS they were culled too; the boost pads come with the Vita's mode data instead: wt_vita_mode_pairs)
    mobile_material_textures(res, conv.report)
    retune_water_glints(res, conv.report, track)
    cap_water_scale(res, conv.report)
    enable_fog(track, res, conv)  # on the converted nodes (conv.convert re-reads the scene)
    add_stock_track_shaders(res, conv.report)  # after the re-hash: these keep their hashes
    # mobile exposure (every stock track: SeMobileExposureDefinition/InstanceNode; the converted tracks had none and
    # the drift-level glow at the exhausts was missing on all of them, owner 2026-10-22): the replaced mobile track's
    # own pair, else Seaside Hill's
    if not any(r.type in EXPOSURE_TYPES for r in res):
        res += mobile_exposure_nodes(*(TRACK_REPLACES.get(track) or EXPOSURE_DEFAULT))
        conv.report['mobile exposure nodes added'] += 1
    if not any(r.type == SH_DATA_TYPE for r in res):  # where the mobile scenes have it: after the shaders, before the PVS
        at = next((k for k, r in enumerate(res) if r.type in (vc.PVS_TYPE, vc.MATERIAL_TYPE)), len(res))
        sh, src = None, ''
        if track in TRACK_REPLACES:  # the Vita's bake, unedited (it replaces mobile's: see vita_sh_data raw)
            sh = vita_sh_data(track, raw=True)
            src = " (the Vita track's own, unedited)" if sh else ''
        if sh is None and track in TRACK_REPLACES:
            sh = mobile_sh_data(*TRACK_REPLACES[track])
            src = ' from the mobile track' if sh else ''
            if sh is not None and SH_CALM.get(track):
                sh = calm_mobile_sh(sh, SH_CALM[track], conv.report)
        if sh is not None and track in SH_FLAT_TRACKS:
            sh = flat_sh(sh)
            src += ', flattened to its average'
        if sh is None and track in VITA_LIGHTING:
            sh = vita_sh_data(track)
            src = " (the Vita track's own)" if sh else ' (uniform fallback)'
        res.insert(at, sh or sh_lighting_resource())
        conv.report['racer lighting (lighting.dat) added' + src] += 1
    layers = layered_materials(res, track, conv.report)
    flare = flare_file(track)
    # per process (parallel conversion); removed once read back (2026-10-31: 278 of these, 17 GB, had piled up in out/tmp)
    tmp = os.path.join(ROOT, 'out', 'tmp', 'track_%d' % os.getpid())
    os.makedirs(tmp, exist_ok=True)
    vc.write_scene(res, os.path.join(tmp, 'c'), os.path.join(tmp, 'g'))
    cpu_b, gpu_b = open(os.path.join(tmp, 'c'), 'rb').read(), open(os.path.join(tmp, 'g'), 'rb').read()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    if track in TRACK_REPLACES:  # the mobile track's own nav, ghosts and mode data stay
        folder, stem = TRACK_REPLACES[track]
        base = 'data/hd/data/levels/%s/' % folder
        out = {base + '%s.etc.cpu.sao' % stem: cpu_b,
               base + '%s.etc.gpu.sao' % stem: gpu_b}
        if track in TRACK_VITA_NAV:  # navigation differs from mobile's: the Vita's, matching the Vita scene
            out[base + '%s.navdroid' % folder] = vita_pack.read_file(VITA, 'finallevels/%s/%s.navvita' % (track, track))
        if layers:
            out[LAYERS_DIR + folder + '.bin'] = layers
        if flare:
            out[FLARE_DIR + folder + '.bin'] = flare
        return out
    name = TRACK_RENAMES.get(track, track)
    base = 'data/hd/data/levels/%s/' % name
    out = {base + '%s.etc.cpu.sao' % name: cpu_b,
           base + '%s.etc.gpu.sao' % name: gpu_b,
           base + '%s.navdroid' % name: vita_pack.read_file(VITA, 'finallevels/%s/%s.navvita' % (track, track))}
    # the modes' own navigation (<track>_ringrace / _rr: ring race; mobile's Sky Sanctuary ships both): without it Skies
    # of Arcadia's ring race (World Tour event 22) started as free flight, no rings, no timer (owner, 2026-11-02)
    if layers:
        out[LAYERS_DIR + name + '.bin'] = layers
    if flare:
        out[FLARE_DIR + name + '.bin'] = flare
    for mode in vita_mode_navs(track):
        out[base + '%s_%s.navdroid' % (name, mode)] = vita_pack.read_file(VITA, 'finallevels/%s/%s_%s.navvita' % (track, track, mode))
    for c in ('a', 'as', 'b', 'c'):
        try:
            out[base + 'ghost_wt_class_%s.dat' % c] = vita_pack.read_file(VITA, 'finallevels/%s/ghost_class_%s.dat' % (track, c))
        except FileNotFoundError:
            pass
    return out


# The PC's layered aircraft / ship materials (owner, 2026-12-08: "do 1-3" - item 1; AfterBurner's PC environment and enemy cruiser:
# blinnthreelayer_uv3_dddns / blinntwolayer_uv2_ddns, drawn here with mobile's blinn_dns (vita_convert SHADER_OVERRIDES): layer 1
# only - the decals (UV2) and the enemies' dazzle pattern (UV3) were lost). The PC's shader (tools/d3d9_dis.py on the PC scene's
# blinnthreelayer_uv3_dddns.shader, Lit0Light): c = A(uv1) x vertex colour; c = lerp(c, B(uv2).rgb, B.a x gConstAlpha.x);
# c = lerp(c, C(uv3).rgb, C.a x gConstAlpha.y). The meshes keep UV2 / UV3 (elements usage 3, index 1 / 2). Here: each layered
# material gets its own copy of its body texture (one bit of level 0's first block changed - a key of its own; the planes share
# fighterjetbody_diff with different decals), and data/hd/saartplus/layers/<folder>.bin 'LYR1': u32 textures, each {w, h, mips,
# layout (2 DXT1, 3 DXT5), bytes, data}; u32 entries, each {u32 colour key of the copy, i32 B, i32 C (texture index, -1 none),
# f32 gConstAlpha.x, .y}. The runtime (gles_host patch_layers) blends them on the colour texture.
LAYER_TRACKS = {'afterburner'}
# The PC's lens flare (owner, 2026-12-08: "the lens flare is also missing", "look into lens flare"): mobile's genericfx has no
# LensFlare_* definitions (the PC's has one a track; the library keeps the engine's lens-flare code, but no data reaches it). The
# PC's SeDefinitionLensFlareNode (type 05e85e3d, LensFlare_<track>): the light's world point at +0xb0, 16 elements of 0x50 bytes from
# +0xd0 {atlas uv rect, colour rgba, (axis position, 0, size x, 0), (size y, ...), type}, atlas texture hash at +0x5e0 (lensflare.tga,
# 2 x 2 atlas). data/hd/saartplus/flare/<folder>.bin 'FLR1': f32 x 3 light point, u32 w, h, the atlas as RGBA8 (its 256 level), u32 n,
# n x 11 f32 {u, v, du, dv, r, g, b, a, axis position, size x, size y} (size 0 left out). gl_bloom draws it (flare_*).
FLARE_TRACKS = {'afterburner', 'panzerdragoon', 'seasidehill2', 'classic_b'}  # (the sunny PC-environment tracks - owner, 2026-12-16: "Add it to afterburner, DC and ocean view")
#  # (Ocean View out 2026-12-16: its 2026-12-09 state)
#  # (+ Dragon Canyon: sunny, PC environment 2026-12-12)
#  # (+ Ocean View, PC environment - owner, 2026-12-10: "Lens flare also?")
FLARE_DIR = 'data/hd/saartplus/flare/'


def flare_file(track):
    if track not in FLARE_TRACKS or not os.path.isdir(PC):
        return None
    pc = vc.read_scene(vita_pack.read_file(PC, 'genericfx/genericfx.cpu.spc'), vita_pack.read_file(PC, 'genericfx/genericfx.gpu.spc'))
    want = ('LensFlare_%s' % track).encode()
    r = next((r for r in pc if r.type == 0x05e85e3d and bytes(r.payload).rstrip(b'\0').endswith(want)), None)
    if r is None:
        return None
    p = bytes(r.payload)
    light = struct.unpack_from('<3f', p, 0xb0)
    th = struct.unpack_from('<I', p, 0x5e0)[0]
    t = next((x for x in pc if x.type == vc.TEXTURE_TYPE and x.name_hash == th), None)
    if t is None or t.gpu[:4] != b'DDS ' or t.gpu[84:88] != b'DXT1':
        return None
    d = t.gpu
    hh, w = struct.unpack_from('<2I', d, 12)
    n0 = ((w + 3) // 4) * ((hh + 3) // 4) * 8
    w1, h1 = max(w // 2, 1), max(hh // 2, 1)
    n1 = ((w1 + 3) // 4) * ((h1 + 3) // 4) * 8
    px = vc.decode_dxt(d[128 + n0:128 + n0 + n1], w1, h1, 0x85)  # (the 256 level, RGBA8)
    els = []
    for k in range(16):
        o = 0xd0 + 0x50 * k
        uv, col = struct.unpack_from('<4f', p, o), struct.unpack_from('<4f', p, o + 16)
        pos, _, sx, _ = struct.unpack_from('<4f', p, o + 32)
        sy = struct.unpack_from('<f', p, o + 48)[0]
        if sx > 0.0 and sy > 0.0 and col[3] > 0.0:
            els.append(uv + col + (pos, sx, sy))
    print('lens flare %s: %d elements, atlas %d x %d' % (track, len(els), w1, h1))
    return (b'FLR1' + struct.pack('<3f2I', *light, w1, h1) + bytes(px) + struct.pack('<I', len(els)) +
            b''.join(struct.pack('<11f', *e) for e in els))
LAYERS_DIR = 'data/hd/saartplus/layers/'


def layered_materials(res, track, report):
    if track not in LAYER_TRACKS or not os.path.isdir(PC):
        return None
    import pc_model
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    pmat = {r.name_hash: r for r in pc if r.type == vc.MATERIAL_TYPE and (b'blinnthreelayer_uv3' in r.payload or b'blinntwolayer_uv2' in r.payload)}
    ptex = {r.name_hash: r for r in pc if r.type == vc.TEXTURE_TYPE}
    descs = {r.name_hash: r for r in pc if r.type == vc.CBDESC_TYPE}
    tname = lambda h: (re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(ptex[h].payload)).group(1).decode() if h in ptex and re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(ptex[h].payload)) else '')

    def const_alpha(m):
        vp, _, cbs = vc.material_parts(m, strict=True)
        for b, w, d in cbs.values():
            if d is None or w[3][2] not in descs:
                continue
            for h, (o, c) in pc_model._members(descs[w[3][2]], w[4]).items():
                if h == vc.fnv1('gConstAlpha') and c >= 1:  # (the two-layer shader's has one component)
                    return struct.unpack_from('<2f', m.payload, d + o) if c >= 2 else (struct.unpack_from('<f', m.payload, d + o)[0], 0.0)
        return None
    texs, tindex, entries = [], {}, []

    def tex(h):
        if h in tindex:
            return tindex[h]
        tindex[h] = -1
        d = ptex[h].gpu if h in ptex else b''
        if d[:4] != b'DDS ' or d[84:88] not in (b'DXT1', b'DXT5'):
            return -1
        hh, w = struct.unpack_from('<2I', d, 12)
        mips = max(1, struct.unpack_from('<I', d, 28)[0])
        bs = 8 if d[84:88] == b'DXT1' else 16
        n = sum(((max(w >> k, 1) + 3) // 4) * ((max(hh >> k, 1) + 3) // 4) * bs for k in range(mips))
        if 128 + n > len(d):
            return -1
        texs.append(struct.pack('<5I', w, hh, mips, 2 if bs == 8 else 3, n) + d[128:128 + n])
        tindex[h] = len(texs) - 1
        return tindex[h]
    copies = 0
    for m in [r for r in res if r.type == vc.MATERIAL_TYPE and r.name_hash in pmat]:  # (a list first: the copies are inserted)
        pm = pmat[m.name_hash]
        hs = [struct.unpack_from('<I', pm.payload, o)[0] for o, i in sorted(pm.fixups) if i >> 4 == vc.TEXTURE_TYPE]
        diffs = [h for h in hs if tname(h).endswith('_diff')]
        ca = const_alpha(pm)
        if len(diffs) < 2 or ca is None:
            report['*** layered material not understood: %08x' % m.name_hash] += 1
            continue
        b, c = tex(diffs[1]), (tex(diffs[2]) if len(diffs) > 2 else -1)
        if b < 0 and c < 0:
            continue
        fx = sorted((o, i) for o, i in m.fixups if i >> 4 == vc.TEXTURE_TYPE)
        alb = next(((o, i) for o, i in fx if struct.unpack_from('<I', m.payload, o)[0] == diffs[0]), None)
        ti = next((j for j, r in enumerate(res) if r.type == vc.TEXTURE_TYPE and r.name_hash == diffs[0]), None)
        if alb is None or ti is None:
            report['*** layered material without its body texture: %08x' % m.name_hash] += 1
            continue
        t = res[ti]
        w0 = struct.unpack_from('<16I', t.payload)
        w, hh, fmt = w0[3], w0[4], w0[6]
        if fmt == 13 or w0[8]:
            continue
        gpu = bytearray(t.gpu)
        copies += 1
        gpu[8 * copies] ^= 1  # (one bit of one 4 x 4 block's first colour: invisible, and a texture key of its own)
        nh = (diffs[0] ^ (m.name_hash * 0x9e3779b1)) & 0xffffffff
        q = bytearray(t.payload)
        struct.pack_into('<I', q, 0, nh)
        res.insert(ti + 1, vc.Resource(t.type, t.version, t.header, bytes(q), list(t.fixups), bytes(gpu)))
        mq = bytearray(m.payload)
        struct.pack_into('<I', mq, alb[0], nh)
        mi = next(j for j, r in enumerate(res) if r is m)
        res[mi] = vc.Resource(m.type, m.version, m.header, bytes(mq), list(m.fixups), m.gpu)
        key = texture_key(bytes(gpu), w, hh, _level0(fmt, w, hh))
        entries.append((key, b, c, ca[0], ca[1]))
        report['layered PC materials given their layers (%s)' % track] += 1
    if not entries:
        return None
    return (b'LYR1' + struct.pack('<I', len(texs)) + b''.join(texs) + struct.pack('<I', len(entries)) +
            b''.join(struct.pack('<Iiiff', *e) for e in entries))


# The item capsules' close-up model (owner, 2026-10-24: Vita shot, a clear glass jar with a 3D yellow "?" inside;
# mobile draws its own capsule with a flat "?"). Tracks only place capsules (instances of
# pickupred_entity.mb:se_entity_root_pickup_red / pickupspecial) and hold the far LOD; the close-up definitions come
# from GameModeAssets/Shared_Assets (and the BattleArena / BoostChallenge / OvertakeDestruction asset scenes), on the
# Vita from gamemodes/gamemodeassets/shared_assets. Same groups on both (entity, models, nodes, materials). The
# mobile groups (24 resources, nothing else in the scene refers to them) are replaced by the converted Vita groups,
# with the textures their materials use; same entity names, so the tracks' instances pick up the Vita capsule.
VITA_CAPSULE_SCENE = 'gamemodes/gamemodeassets/shared_assets/shared_assets.mux.svt'
CAPSULE_PATTERN = re.compile(rb'pickup(?:red|special)_entity\.mb')
CAPSULE_SCENES = ['data/hd/data/gamemodes/GameModeAssets/%s_Assets/%s_Assets' % (m, m)
                  for m in ('Shared', 'BoostChallenge', 'OvertakeDestruction', 'BattleArena')]


WEAPONS_SCENE = 'data/hd/data/weapons/weapons.etc'
CAPSULE_CUBE = 0x29a077f9  # city_ref2
CAPSULE_GLASS = {0x14c6cd4d: rb'pickupred_entity\.mb:glass\.material'}  # pickupjar_glassfresnel -> mobile capsule glass


def force_capsule_glass(conv):
    for vh, pat in CAPSULE_GLASS.items():
        if not conv.ctx.force_material(vh, CAPSULE_SCENES[0] + '.etc.cpu.sao', pat):
            raise SystemExit('mobile capsule glass material not found')


def vita_capsules(conv):
    """{OBB path: bytes}: the mobile asset scenes with the Vita's item capsules."""
    import layout_learn
    z = layout_learn.obb()
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, VITA_CAPSULE_SCENE))
    allres = vc.read_scene(s[0], b'')
    keep = {k for k, r in enumerate(allres) if r.type != vc.TEXTURE_TYPE and CAPSULE_PATTERN.search(r.payload)}
    used = {struct.unpack_from('<I', allres[k].payload, o)[0] for k in keep if allres[k].type == vc.MATERIAL_TYPE
            for o, i in allres[k].fixups if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE}
    keep |= {k for k, r in enumerate(allres) if r.type == vc.TEXTURE_TYPE and r.name_hash in used}
    vita = conv.convert(s[0], s[1], keep=keep)
    # The PC's capsule on the Vita's entities (owner, 2026-11-03; PC 513 triangles, mobile 141). Its materials and textures sit
    # in this scene on the PC, so they need nothing from the tracks: hashes of their own, as the tracks hold the Vita's copies
    # of them under the same names (far capsule) and the first one registered would win. The glass is the PC's too.
    taken = set()
    pc_capsule_upgrade(vita, conv, taken)
    rehash_racer_shader_copies(vita, conv.report, taken, 'capsule')
    rehash_racer_shader_copies(vita, conv.report)
    out = {}
    for base in CAPSULE_SCENES:
        mres = vc.read_scene(z.read(base + '.etc.cpu.sao'), z.read(base + '.etc.gpu.sao'))
        mobile = [r for r in mres if r.type == vc.TEXTURE_TYPE or not CAPSULE_PATTERN.search(r.payload)]
        have = {(r.type, r.name_hash) for r in mobile if r.name_hash}
        res = mobile + [r for r in vita if not r.name_hash or (r.type, r.name_hash) not in have]
        tmp = os.path.join(ROOT, 'out', 'tmp', 'capsules')
        os.makedirs(tmp, exist_ok=True)
        vc.write_scene(res, os.path.join(tmp, 'c'), os.path.join(tmp, 'g'))
        out[base + '.etc.cpu.sao'] = open(os.path.join(tmp, 'c'), 'rb').read()
        out[base + '.etc.gpu.sao'] = open(os.path.join(tmp, 'g'), 'rb').read()
        conv.report['capsule scenes: mobile capsule resources replaced'] += len(mres) - len(mobile)
    conv.report['capsule scenes: Vita capsule resources added (per scene)'] = len(vita)
    return out


PC_WEAPONS_SCENE = 'weapons/weapons'
ICE_NONREFRACT = {0x16af0f4b: 0xde921489, 0xe6838161: 0x0c0032fb, 0x6744cdd5: 0x0800c41f}  # icecube*_refract -> *_nonrefract


def pc_weapons(conv):
    """{OBB path: bytes}: mobile's weapons scene with the PC's item models, materials and textures (owner, 2026-11-03). Same
    triangle counts as mobile: the gain is the textures (the glove's 2.9 KB -> 87 KB). Effects keep mobile's textures."""
    import layout_learn
    import pc_model
    z = layout_learn.obb()
    res = vc.read_scene(z.read(WEAPONS_SCENE + '.cpu.sao'), z.read(WEAPONS_SCENE + '.gpu.sao'))
    pc = vc.read_scene(vita_pack.read_file(PC, PC_WEAPONS_SCENE + '.cpu.spc'), vita_pack.read_file(PC, PC_WEAPONS_SCENE + '.gpu.spc'))
    names = sorted({m.group() for x in pc if x.type == vc.MODEL_TYPE for m in [re.search(rb'se_entity_\w+\.model', x.payload)] if m})
    # The PC's ice uses a refraction shader, which reads a live copy of the screen that nothing makes here: a solid blue casing
    # on a frozen racer (owner, 2026-11-03). Mobile's own *_nonrefract materials instead, as its exporter did.
    for k, x in enumerate(pc):
        if x.type == vc.MODEL_TYPE:
            p = bytearray(x.payload)
            for o, i in x.fixups:
                if i >> 4 == vc.MATERIAL_TYPE:
                    h = struct.unpack_from('<I', p, o)[0]
                    struct.pack_into('<I', p, o, ICE_NONREFRACT.get(h, h))
            pc[k] = vc.Resource(x.type, x.version, x.header, bytes(p), list(x.fixups), x.gpu)
    taken = set()
    pc_model.upgrade_scene(res, pc, conv, names, conv.report, taken)
    # shaders of their own: a material points into its cbdesc chunk by offset, and a copy another scene registered first left
    # it with a null description (Tails on Monkey Ball, rehash_racer_shader_copies)
    rehash_racer_shader_copies(res, conv.report, {k for k in taken if k[0] in (vc.CBDESC_TYPE, vc.PACK_TYPE, vc.SHADER_TYPE)}, 'weapons')
    tmp = os.path.join(ROOT, 'out', 'tmp', 'capsules')
    os.makedirs(tmp, exist_ok=True)
    vc.write_scene(res, os.path.join(tmp, 'c'), os.path.join(tmp, 'g'))
    return {WEAPONS_SCENE + '.cpu.sao': open(os.path.join(tmp, 'c'), 'rb').read(),
            WEAPONS_SCENE + '.gpu.sao': open(os.path.join(tmp, 'g'), 'rb').read()}


# The "CHARACTER UNLOCKED!" popup's text (cFrontEndManager::GetUnlockCharacterDesc 0x48f428 -> RacerInfo +0x274, this column): mobile
# never unlocked these racers, so their rows hold the placeholder and the popup came up empty (owner, 2026-11-03: Vyse, NiGHTS).
RACER_UNLOCK_TEXT_COL = 0x65882d17
RACER_UNLOCK_NAMES = {'aiai': 'AiAi', 'alexkidd': 'Alex Kidd', 'beat': 'Beat', 'dragon': 'Ryo', 'gilius': 'Gilius', 'meemee': 'MeeMee', 'nights': 'NiGHTS',
                      'pudding': 'Pudding', 'reala': 'Reala', 'vyse': 'Vyse'}


# The reward cards' portrait (AccordionHelper::GetRewardChar 0x4530cc -> RacerInfo +0x194, this column, AccordionRewardEarned; an image of
# iOSMainFE): these racers hold 0x4f319e57, which is not there, so the card kept its default two-person icon (owner, 2026-11-03: Scorching
# Skies). The select tiles from the owner's renders, in the racers' image hash; Ryo has a portrait there already (his LeaderboardImageHash).
RACER_REWARD_IMAGE_COL = 0x2e569e05
RACER_REWARD_EXISTING = {'dragon': 0x71338f53}
RACER_REWARD_PORTRAITS = ['aiai', 'alexkidd', 'beat', 'gilius', 'meemee', 'nights', 'pudding', 'reala', 'vyse']
_REWARD_PAGES = None


def reward_portrait_pages():
    global _REWARD_PAGES
    if _REWARD_PAGES is None:
        import layout_learn
        import render_art
        obb = layout_learn.obb()
        en = obb.read(next(n for n in obb.namelist() if os.path.basename(n) == ui_tiles.SHOP + '_EN.stz'))
        sec = ui_tiles.stz_sections(en)
        tex, _base, imgs = ui_tiles.ptex_images(sec[3])
        pages = render_art.tile_pages(RACER_REWARD_PORTRAITS, ui_tiles.tile_background(sec, imgs, tex), silhouettes=False)
        _REWARD_PAGES = [(p[0], reward_circle_mask(p[2], p[-1]), p[2], p[-1]) for p in pages]
    return _REWARD_PAGES


# The cards draw these images with no circle of their own: the stock portraits' masks cut them to a centred circle (fitted to the lower edge
# of the 14 stock masks: radius 0.488 of the cell, mean error 0.3 of 254 px), and a full-tile cut-out spilled past the icon (owner, 2026-11-04).
REWARD_CIRCLE_RADIUS = 0.488


def reward_circle_mask(size, cells):
    import ui_upscale
    cell = int(round(size * 0.332))
    r, c = cell * REWARD_CIRCLE_RADIUS, cell / 2
    mask = bytearray(size * size * 3)
    for _h, cx, cy in cells:
        for y in range(cell):
            for x in range(cell):
                a = max(0.0, min(1.0, r - ((x + 0.5 - c) ** 2 + (y + 0.5 - c) ** 2) ** 0.5 + 0.5))
                if a:
                    o = 3 * ((cy * cell + y) * size + cx * cell + x)
                    mask[o:o + 3] = bytes([int(round(a * 255))] * 3)
    return ui_upscale.etc1_encode(bytes(mask), size, size)


# The Quick Race bubble's icon (runtime/quick_race.cpp). The main menu's bubble icons are 420 x 288 sprites drawn at that shape, with the
# glyph's foot about 260 down; the game's checkered flag (344 x 368) came out squashed there (owner, 2026-11-04). The flag redrawn at its
# own proportions on that frame, foot on the same line as the other icons.
QUICK_RACE_FLAG = 0x42bd9462
QUICK_RACE_FLAG_SPRITE = 'saartplus_quick_race_flag'
QUICK_RACE_FRAME = (420, 288)
QUICK_RACE_GLYPH_HEIGHT, QUICK_RACE_GLYPH_FOOT = 215, 260
_QUICK_RACE_PAGE = None


def quick_race_flag_page(stz):
    global _QUICK_RACE_PAGE
    if _QUICK_RACE_PAGE is None:
        import ui_upscale
        from sumo_hash import sumo_hash
        sec = ui_tiles.stz_sections(stz)
        tex, _base, imgs = ui_tiles.ptex_images(sec[3])
        uv, ti = next((i[1], i[2]) for i in imgs if i[0] == QUICK_RACE_FLAG)
        mask, w, _h = ui_tiles.texture_rgb(sec[5], tex[ti + 1])
        x0, y0, x1, y1 = (int(round(v * w)) for v in (min(uv[0::2]), min(uv[1::2]), max(uv[0::2]), max(uv[1::2])))
        alpha = lambda x, y: mask[3 * (y * w + x) + 1]
        solid = [(x, y) for y in range(y0, y1) for x in range(x0, x1) if alpha(x, y) > 128]
        gx0, gy0 = min(p[0] for p in solid), min(p[1] for p in solid)
        gx1, gy1 = max(p[0] for p in solid) + 1, max(p[1] for p in solid) + 1
        scale = (gy1 - gy0) / QUICK_RACE_GLYPH_HEIGHT
        fw, fh = QUICK_RACE_FRAME
        ox, oy = (fw - (gx1 - gx0) / scale) / 2, QUICK_RACE_GLYPH_FOOT - QUICK_RACE_GLYPH_HEIGHT
        size = 512
        out = bytearray(size * size * 3)
        for y in range(fh):
            for x in range(fw):
                sx, sy = gx0 + (x + 0.5 - ox) * scale - 0.5, gy0 + (y + 0.5 - oy) * scale - 0.5
                if not (gx0 - 1 <= sx < gx1 and gy0 - 1 <= sy < gy1):
                    continue
                ix, iy = int(sx // 1), int(sy // 1)
                fx, fy = sx - ix, sy - iy
                a = ((alpha(ix, iy) * (1 - fx) + alpha(ix + 1, iy) * fx) * (1 - fy) + (alpha(ix, iy + 1) * (1 - fx) + alpha(ix + 1, iy + 1) * fx) * fy)
                o = 3 * (y * size + x)
                out[o:o + 3] = bytes([int(round(a))] * 3)
        white = ui_upscale.etc1_encode(b'\xff' * (size * size * 3), size, size)
        cell = (sumo_hash(QUICK_RACE_FLAG_SPRITE), 0.0, 0.0, fw / size, fh / size)
        _QUICK_RACE_PAGE = (white, ui_upscale.etc1_encode(bytes(out), size, size), size, [cell])
    return _QUICK_RACE_PAGE


def racer_unlock_hash(name):
    return sumo_hash('SAARTPLUS_UNLOCKED_' + name.upper())


# Mobile Tour locked popup (owner, 2026-11-09: as the locked multiplayer bubble did): the game's own locked-mode popup
# shows the multiplayer economy item's how-to-unlock title / text; runtime/quick_race.cpp lends it these two keys.
# In iOSCommonStrings and iOSPopups (wherever the popup looks its lines up).
MOBILE_TOUR_LOCKED_TEXTS = {'SAARTPLUS_MOBILE_TOUR_LOCKED_TITLE': b'MOBILE TOUR MODE LOCKED!',
                            'SAARTPLUS_MOBILE_TOUR_LOCKED_DESC': b'Unlock this mode by completing WORLD TOUR and GRAND PRIX!'}


def mobile_tour_locked_texts():
    return {sumo_hash(k): v for k, v in MOBILE_TOUR_LOCKED_TEXTS.items()}


# Opponents (owner, 2026-11-09: 'outpacing them significantly even on expert'). Upgrades applied only to the human player
# (UpgradeManager::OnCheckStats returns unless Racer::IsLocalHumanPlayer), so a fully upgraded racer outran a field on
# base stats. The runtime now gives opponents upgrade levels by difficulty (runtime/overrides.cpp ai_upgrades); with
# that, mobile's opponent profiles (catch-up up to 1.12x on cars, Expert) would make them too strong, so the console's
# own profiles are used (the same 70 tables, rows and columns; catch-up up to ~1.065x).
AI_PROFILES_DAT = 'data/common/data/Gamedata/AIProfiles.dat'


def console_ai_profiles():
    import ssrt
    import layout_learn
    m = ssrt.parse_all(layout_learn.obb().read(AI_PROFILES_DAT))[1]
    data = vita_pack.read_file(VITA, 'gamedata/aiprofiles.dat')
    v = ssrt.parse_all(data)[1]
    if len(m) != len(v) or any(mt.name != vt.name or [r.name for r in mt.rows] != [r.name for r in vt.rows] or
                               any([f[:2] for f in mr.fields] != [f[:2] for f in vr.fields] for mr, vr in zip(mt.rows, vt.rows))
                               for (mt, mp), (vt, vp) in zip(m, v)):
        raise SystemExit('console AIProfiles.dat: layout differs from mobile\'s')
    return data


def racer_unlock_texts():
    return {racer_unlock_hash(k): ('%s is now available in the Garage!' % v).encode() for k, v in RACER_UNLOCK_NAMES.items()}


def enable_racers(racers):
    """Racers.dat with AvailableOnMobile = 1 for the given racers (the field the mobile character lists filter on,
    with AvailableInFrontEnd: FeGameDatabaseHelpers::GetAllCharactersInternal 0x4b6540 -> RacerInfo +0x154 / +0x15a,
    set by RacerInfo::Populate 0x4d4814). An in-place value change: rows and string pool untouched."""
    import struct
    import layout_learn
    from sumo_hash import sumo_hash
    z = layout_learn.obb()
    d = bytearray(z.read(RACERS_DAT))
    nrows = struct.unpack_from('<I', d, 0x20 + 68)[0]
    offs = struct.unpack_from('<%dI' % nrows, d, 0x20 + 72)
    col, done = sumo_hash('AvailableOnMobile'), []
    for o in offs:
        n, rh = struct.unpack_from('<2I', d, o)
        name = bytes(d[o + 8:o + 72]).split(b'\0')[0].decode()
        if name not in racers:
            continue
        for k in range(n):
            f = o + 72 + 12 * k
            if struct.unpack_from('<I', d, f)[0] == col:
                struct.pack_into('<I', d, f + 8, 1)
                done.append(name)
    missing = set(racers) - set(done)
    if missing:
        raise SystemExit('racers not found in %s: %s' % (RACERS_DAT, sorted(missing)))
    for o in offs:  # (every row: Ryo's, 'dragon', is not one of the racers enabled above)
        n, rh = struct.unpack_from('<2I', d, o)
        name = bytes(d[o + 8:o + 72]).split(b'\0')[0].decode()
        for k in range(n):
            f = o + 72 + 12 * k
            c = struct.unpack_from('<I', d, f)[0]
            if c == RACER_UNLOCK_TEXT_COL and name in RACER_UNLOCK_NAMES:
                struct.pack_into('<I', d, f + 8, racer_unlock_hash(name))
            elif c == RACER_REWARD_IMAGE_COL and name in RACER_REWARD_PORTRAITS:
                import render_art
                struct.pack_into('<I', d, f + 8, render_art.tile_hash(name))
            elif c == RACER_REWARD_IMAGE_COL and name in RACER_REWARD_EXISTING:
                struct.pack_into('<I', d, f + 8, RACER_REWARD_EXISTING[name])
    # Pudding's (never used on mobile) row names Ulala's Maya file: the front end then looks for Ulala's entities in
    # Pudding's scene and draws nothing (invisible at character select, 2026-10-22). Point the field at the 'pudding'
    # string another field of the same row already uses (same pool, nothing moves).
    maya = sumo_hash('CharacterMayaFile')
    for o in offs:
        n, rh = struct.unpack_from('<2I', d, o)
        name = bytes(d[o + 8:o + 72]).split(b'\0')[0].decode()
        if name not in racers:
            continue
        fields = [struct.unpack_from('<3I', d, o + 72 + 12 * k) + (o + 72 + 12 * k,) for k in range(n)]
        pool = lambda v: bytes(d[v:d.index(b'\0', v)]) if 0 < v < len(d) else b''
        target = next((f for f in fields if f[0] == maya), None)
        if target is None or pool(target[2]).decode('latin-1').lower() == name:
            continue
        own = next((f for f in fields if f[1] == target[1] and pool(f[2]).decode('latin-1') == name), None)
        if own is None:
            raise SystemExit('%s: CharacterMayaFile is %r and no %r string to point it at' % (name, pool(target[2]), name))
        struct.pack_into('<I', d, target[3] + 8, own[2])
    return bytes(d)


ECONOMY_DAT = 'data/common/data/Gamedata/Economy.dat'
PRICE_COLUMN = 0x3ea4dc9e  # ring price of a character row (sonic 6000, amigo 3000)
NEW_RACER_PRICE = 1        # ~free while testing (owner, 2026-10-22): 0 made the character screen ask for stars; P5 sets real prices
ECONOMY_TEMPLATE = 'sonic'  # economy rows (price, unlock, rank, 20 upgrades) cloned per new racer; sonic = available from the start (testing; P5 sets real prices)


# Character select (owner, 2026-10-24). The select screen lists the Economy.dat character rows in table order
# (FeGameDatabaseHelpers::GetAllCharactersEconomyInfo 0x4a37d4 -> GameDatabase::GetEconomyCharFromIndex); saves keep
# economy state by item hash (cASNProfile::OnSave2 0x470578 / OnLoad2 0x463b78), so reordering rows is save-safe.
# Racers.dat GridOrder (RacerInfo +0x174, GetCharacterGridSortedOrder 0x4b541c) is set to the same order.
# 'dragon' is Ryo Hazuki (his forklift), 'segabot' is AGES.
CHARACTER_ORDER = ['sonic', 'tails', 'knuckles', 'amy', 'aiai', 'meemee', 'beat', 'gum', 'bdjoe', 'dragon', 'ulala',
                   'pudding', 'amigo', 'nights', 'reala', 'joemusashi', 'alexkidd', 'vyse', 'gilius', 'wreckitralph',
                   'shadow', 'metalsonic', 'eggman', 'segabot']
# Prices: Sonic owned from the start; Tails .. Eggman bought with rings, rising every step from PRICE_FIRST to
# PRICE_LAST (geometric, rounded to PRICE_STEP). The total (~90k) is about one pass of every World Tour event and cup
# won on Medium (58 x 1,100 + 5 x 3,600 = 81,800; analysis/ring_payouts.md). AGES costs every star the game's events
# give: 4 per World Tour event and per cup (one per difficulty class; GetWTRingsStarsWon 0x4c199c, UnlockNextGPEvent).
PRICE_FIRST, PRICE_LAST, PRICE_STEP = 1000, 10000, 250
# x2 (owner, 2026-11-09: double the locked characters' cost, not AGES; with the doubled Hard / Expert payouts): every
# price exactly twice the old one (the step doubles too)
PRICE_SCALE = 2
PRICE_FIRST, PRICE_LAST, PRICE_STEP = PRICE_FIRST * PRICE_SCALE, PRICE_LAST * PRICE_SCALE, PRICE_STEP * PRICE_SCALE
# The 'Mod' upgrades (Economy rows <racer>_Upgrade_Elite_*: BoostTime, DriftBoost, GridShuffle, RiskBoost, Tumbler; on
# sale after the Arcade cup) cost 7 stars, stars being mobile's paid currency: rings instead (owner, 2026-11-09). The
# loading-screen slot machine's reels (tumbler_reel_1..3: 500 rings, 1000 rings, 1 star): 400 / 800 / 1200 rings. Both
# buy with rings whenever a ring price is valid, else stars (ciOSPurchaseHelper::CanAffordEconomyItem 0x666c88,
# ciOSFruitMachine::TouchMenu_AreaReleased 0x48d404, the price labels ciOSCharacterSelect::SetupItemCost 0x489260).
ELITE_UPGRADE_RINGS = 5000
TUMBLER_RINGS = {'tumbler_reel_1': 400, 'tumbler_reel_2': 800, 'tumbler_reel_3': 1200}
# rings a new profile starts with (Economy rows INITIAL_RINGS_F2P / _VIP, BaseRingCost column; were 2000 / 4000):
# 0 (owner, 2026-10-24)
STARTING_RINGS = {'INITIAL_RINGS_F2P': 0, 'INITIAL_RINGS_VIP': 0}
# character art from the owner's HD renders in ~/SAART/renders (tools/render_art.py): select tiles and results-screen
# pictures. Read at build time only; nothing from them enters the repo.
RENDER_ART = True
STAR_CHARACTER = 'segabot'
# AGES's star price (owner, 2026-12-25: "custom characters can cost stars but we'll have to cut AGES down"; was 180). The ladder, multiples
# of 4: custom characters 24 (Rouge), 36, 48, 64, 80, 100, then AGES 120 = 472 of the 572 to earn (World Tour 232 + cups 20 + Mobile Tour 320).
# None = the total
STAR_PRICE = 120
# A character with an unlock route (a 'character' unlock in the GP / World Tour tables, or AGES by the ending:
# HandleUnlockOther 0x48ad90) starts Locked; the unlock only clears Locked (HandleUnlockCharacter 0x482c8c), so it then
# has to be bought. Every other character can be bought from the start. Economy columns (EconomyInfo::Populate
# 0x4bcfc8): Available +8, Purchased +9, Locked +0xc, ShowPrice +0xd, BaseRingCost +0x44, BaseStarCost +0x48;
# -1 = no price in that currency (ciOSPurchaseHelper::IsValidAmount).
ECON_LOCKED, ECON_SHOW_PRICE, ECON_PURCHASED, STAR_PRICE_COLUMN = 0x461c28dc, 0x6eb40b34, 0x2c5be72f, 0xfef39e74
UNLOCK_CHARACTER = 0x5a97585a  # sumo_hash('character')
ENDING_UNLOCKS = set()  # (AGES was here: locked until World Tour on Expert was finished. Owner, 2026-12-25: stars alone buy him)
# How-to-unlock hints of locked characters (Economy HowToUnlockTitleHash / HowToUnlockDescHash, texts in
# iOSCommonStrings_<lang>.stz). The chapters keep mobile's names, whose 'Unlock this character by completing <TOUR> in
# WORLD TOUR!' lines exist in every language; AGES keeps its own (the ending). A cup's line is new (English in every
# language): mobile has one only for the Boss and Rivals cups. Cup names: iOSGoalText, keyed by sumo_hash('GP<n>').
HINT_TITLE = 0x6624e5dd  # 'CHARACTER LOCKED!'
HINT_CHAPTER = {'Chp1': 0xd8e88d2a, 'Chp2': 0x9deafc80, 'Chp3': 0xfdc1ec31, 'Chp4': 0x2e88c3c8, 'Chp5': 0x876295cb,
                'Chp6': 0x9ca6265c}  # SUNSHINE COAST, FROZEN VALLEY, SCORCHING SKIES, TWILIGHT ENGINE, MOONLIGHT PARK, BOSS TOUR
HINT_ENDING = 0x3d197afa  # 'Unlock this character by playing WORLD TOUR mode on EXPERT difficulty!' (AGES's own)
GP_CUP_NAMES = {1: 'DRAGON', 2: 'ROGUE', 3: 'EMERALD', 4: 'ARCADE', 5: 'CONSOLE'}
COMMON_STRINGS = 'data/common/data/ui/felores/iOSCommonStrings/iOSCommonStrings_%s.stz'
ECON_HINT_TITLE, ECON_HINT_DESC = 0x8f7f641c, 0x24374f96
HINT_NONE = 0x6f6ec300  # the 'no hint' value of the buyable stock rows (Tails, Amy, ...)


def unlock_hint(route):
    """(desc text hash, new text or None) for an unlock route ('Chp3', 'GP5', 'ending')."""
    from sumo_hash import sumo_hash
    if route in HINT_CHAPTER:
        return HINT_CHAPTER[route], None
    if route == 'ending':
        return HINT_ENDING, None
    if route.startswith('GP') and int(route[2:]) in GP_CUP_NAMES:
        text = 'Unlock this character by completing the %s CUP GRAND PRIX!' % GP_CUP_NAMES[int(route[2:])]
        return sumo_hash('SAARTPLUS_UNLOCK_' + route), text.encode()
    raise SystemExit('no unlock hint for route %r' % route)


def write_common_strings(z, texts):
    """iOSCommonStrings in every language with {hash: bytes} added (tools/ui_text.py)."""
    import layout_learn
    import ui_text
    obb = layout_learn.obb()
    langs = [n.split('_')[-1][:-4] for n in obb.namelist() if n.startswith(COMMON_STRINGS.split('%')[0]) and n.endswith('.stz')]
    for lang in langs:
        write_ui(z, COMMON_STRINGS % lang, ui_text.set_texts(obb.read(COMMON_STRINGS % lang), texts))
    return langs


def write_results_art(z):
    """iOSRaceResults<Name>_<LANG>.stz of every character with the picture redrawn from the owner's render, framed
    like the old one (tools/render_art.py). -> {character: (atlas size, silhouette agreement with the old picture)}"""
    import layout_learn
    import render_art
    obb = layout_learn.obb()
    names = obb.namelist()
    report = {}
    for name in CHARACTER_ORDER:
        if name in render_art.OLD_ART:  # keeps the game's own picture
            continue
        stem = 'iOSRaceResults%s_' % render_art.RESULTS_FILES[name]
        files = sorted(n for n in names if os.path.basename(n).startswith(stem) and n.endswith('.stz'))
        en = next(n for n in files if n.endswith('_EN.stz'))
        colour, mask, size, agree = render_art.results_images(name, obb.read(en))
        if agree < 0.95:
            raise SystemExit('%s: render does not match the old results picture (%.3f)' % (name, agree))
        for n in files:  # already HD: not through write_ui's upscaler (their folder is in UI_UPSCALE)
            z.writestr(n, render_art.replace_results_textures(obb.read(n), colour, mask, size))
            _ui_written.add(n)
        report[name] = (size, round(agree, 3))
    return report


def character_prices():
    n = len(CHARACTER_ORDER) - 2  # Tails .. Eggman
    out, last = {}, 0
    for i, name in enumerate(CHARACTER_ORDER[1:-1]):
        p = PRICE_FIRST * (PRICE_LAST / PRICE_FIRST) ** (i / (n - 1))
        p = max(int(round(p / PRICE_STEP)) * PRICE_STEP, last + PRICE_STEP)
        out[name] = last = p
    return out


def character_routes(progression):
    """{character: [where it unlocks]} from the GP / World Tour tables being written (name -> bytes)."""
    import ssrt
    from sumo_hash import sumo_hash
    names = {sumo_hash(n): n for n in CHARACTER_ORDER}
    routes = {n: ['ending'] for n in ENDING_UNLOCKS}
    for fname, data in progression.items():
        for t, _ in ssrt.parse_all(data)[1]:
            for r in t.rows:
                for k in range(1, 11):
                    if r.get(sumo_hash('Unlock%d_Type' % k)) == UNLOCK_CHARACTER and r.get(sumo_hash('Unlock%d_Item' % k)) in names:
                        routes.setdefault(names[r.get(sumo_hash('Unlock%d_Item' % k))], []).append(r.name.decode())
    return routes


def total_stars(progression):
    import ssrt
    wt = next(d for f, d in progression.items() if f == WORLDTOUR_DAT)
    events = sum(len(t.rows) for t, _ in ssrt.parse_all(wt)[1] if t.name == b'WTEvents')
    cups = sum(1 for f in progression if f != WORLDTOUR_DAT)
    return 4 * (events + cups), events, cups


def set_grid_order(racers_dat):
    """Racers.dat with GridOrder = position in CHARACTER_ORDER (in-place value change)."""
    import struct
    from sumo_hash import sumo_hash
    d = bytearray(racers_dat)
    nrows = struct.unpack_from('<I', d, 0x20 + 68)[0]
    col, done = sumo_hash('GridOrder'), set()
    for o in struct.unpack_from('<%dI' % nrows, d, 0x20 + 72):
        n, rh = struct.unpack_from('<2I', d, o)
        name = bytes(d[o + 8:o + 72]).split(b'\0')[0].decode()
        if name not in CHARACTER_ORDER:
            continue
        for k in range(n):
            f = o + 72 + 12 * k
            if struct.unpack_from('<I', d, f)[0] == col:
                struct.pack_into('<I', d, f + 8, CHARACTER_ORDER.index(name) + 1)
                done.add(name)
    if set(CHARACTER_ORDER) - done:
        raise SystemExit('no GridOrder for %s' % sorted(set(CHARACTER_ORDER) - done))
    return bytes(d)


def add_economy(racers, images=None, progression=None):
    """Economy.dat with each racer's rows cloned from ECONOMY_TEMPLATE's (the mobile character select lists the
    economy entries: ciOSCharacterSelect::PreUpdate 0x4b8a20 -> GetEconomyInfoByHash; without them a racer is not
    shown), the character rows in CHARACTER_ORDER and their prices / locks (see CHARACTER_ORDER). Rows are appended;
    string offsets are re-based by tools/ssrt.py. -> (Economy.dat, report, {text hash: new hint text})"""
    import layout_learn
    import ssrt
    from sumo_hash import sumo_hash
    z = layout_learn.obb()
    head, tables, pool = ssrt.parse(z.read(ECONOMY_DAT))
    for r in racers:
        rows, pool = ssrt.clone_family(tables[0], pool, ECONOMY_TEMPLATE, r, sumo_hash)
        if not rows[0].set(PRICE_COLUMN, NEW_RACER_PRICE):
            raise SystemExit('no price column in the %s economy row' % ECONOMY_TEMPLATE)
        if images and r in images and not rows[0].set(ui_tiles.ITEM_IMAGE_HASH, images[r]):
            raise SystemExit('no ItemImageHash column in the %s economy row' % ECONOMY_TEMPLATE)
        tables[0].rows += rows
    t = tables[0]
    by_name = {r.name.decode(): r for r in t.rows}
    for name, h in (images or {}).items():  # render tiles replace the stock ones too
        if name in by_name and not by_name[name].set(ui_tiles.ITEM_IMAGE_HASH, h):
            raise SystemExit('%s: no ItemImageHash column' % name)
    for name, rings in STARTING_RINGS.items():
        if name not in by_name or not by_name[name].set(PRICE_COLUMN, rings):
            raise SystemExit('no %s economy row' % name)
    missing = [n for n in CHARACTER_ORDER if n not in by_name]
    if missing:
        raise SystemExit('no economy rows for %s' % missing)
    chars = [by_name[n] for n in CHARACTER_ORDER]
    first = min(t.rows.index(r) for r in chars)
    rest = [r for r in t.rows if r not in chars]
    t.rows = rest[:first] + chars + rest[first:]
    if progression is None:
        progression = {f: z.read(f) for f in [GP_DAT % i for i in range(1, CONSOLE_GP_CUPS + 1)] + [WORLDTOUR_DAT]}
    routes = character_routes(progression)
    prices = character_prices()
    stars, events, cups = total_stars(progression)
    report, texts = [], {}
    for name in CHARACTER_ORDER:
        r = by_name[name]
        locked = name in routes and name != 'sonic'
        ring = 0 if name == 'sonic' else -1 if name == STAR_CHARACTER else prices[name]
        star = (STAR_PRICE or stars) if name == STAR_CHARACTER else -1
        ok = (r.set(ECON_PURCHASED, int(name == 'sonic')) and r.set(ECON_LOCKED, int(locked)) and
              r.set(ECON_SHOW_PRICE, 1) and r.set(PRICE_COLUMN, ring) and r.set(STAR_PRICE_COLUMN, star))
        if locked:
            if len(routes[name]) != 1:
                raise SystemExit('%s unlocks in more than one place (%s): which hint?' % (name, routes[name]))
            desc, text = unlock_hint(routes[name][0])
            if text:
                texts[desc] = text
            ok = ok and r.set(ECON_HINT_TITLE, HINT_TITLE) and r.set(ECON_HINT_DESC, desc)
        elif name != 'sonic':
            # buyable from the start: no unlock hint, like Tails / Amy (mobile's own routes stayed on some rows: Ryo
            # "complete WEEKLY CHALLENGES", BD Joe "complete TWILIGHT ENGINE", owner 2026-10-25)
            ok = ok and r.set(ECON_HINT_TITLE, HINT_NONE) and r.set(ECON_HINT_DESC, HINT_NONE)
        if not ok:
            raise SystemExit('%s: economy row without Purchased / Locked / ShowPrice / costs' % name)
        report.append((name, 'free' if name == 'sonic' else '%d stars' % star if star != -1 else '%d rings' % ring,
                       'unlock: ' + ','.join(routes[name]) if locked else 'from start'))
    elite = 0
    for r in t.rows:
        n = r.name.decode()
        rings = ELITE_UPGRADE_RINGS if '_Upgrade_Elite_' in n else TUMBLER_RINGS.get(n)
        if rings is None:
            continue
        if not (r.set(PRICE_COLUMN, rings) and r.set(STAR_PRICE_COLUMN, -1)):
            raise SystemExit('%s: economy row without costs' % n)
        elite += '_Upgrade_Elite_' in n
    if elite != 5 * len(CHARACTER_ORDER) or not all(n in by_name for n in TUMBLER_RINGS):
        raise SystemExit('Mod upgrades: %d rows (expected %d), slot machine reels %s' % (elite, 5 * len(CHARACTER_ORDER), list(TUMBLER_RINGS)))
    report.append(('Mod upgrades', '%d rows: %d rings' % (elite, ELITE_UPGRADE_RINGS), ''))
    report.append(('slot machine', ', '.join('%d rings' % TUMBLER_RINGS[n] for n in sorted(TUMBLER_RINGS)), ''))
    report.append(('stars', 'game total %d = 4 x (%d events + %d cups)' % (stars, events, cups), ''))
    return ssrt.pack(head, tables, pool), report, texts


RACERS = ['aiai', 'alexkidd', 'beat', 'gilius', 'meemee', 'nights', 'pudding', 'reala', 'vyse']
# The mobile game's own racers replaced by the Vita's models (owner, 2026-10-25: "replace all mobile models" if the
# Vita's are better: about 1.7x the geometry at the same 512x512 texture size, e.g. Sonic 118,638 vs 68,389 indices
# against the owner's HD-mod models). Written over mobile's exact entries (mixed-case folders); Ryo ('dragon') has no
# Vita model and stays.
STOCK_RACERS_FROM_VITA = ['sonic', 'tails', 'knuckles', 'amy', 'shadow', 'metalsonic', 'eggman', 'gum', 'bdjoe', 'ulala',
                          'amigo', 'joemusashi', 'wreckitralph', 'segabot']
PC_RACERS = set(RACERS) | set(STOCK_RACERS_FROM_VITA)


def stock_racer_paths(racer):
    """{'race': [OBB cpu paths], 'fe': [OBB cpu path]} of a mobile racer (characters, localcharacters, fecharacters)."""
    import layout_learn
    out = {'race': [], 'fe': []}
    for n in layout_learn.obb().namelist():
        low = n.lower()
        if not low.endswith('.etc.cpu.sao'):
            continue
        if low.startswith(('data/hd/data/characters/%s/' % racer, 'data/hd/data/localcharacters/%s/' % racer)):
            out['race'].append(n)
        elif low.startswith('data/hd/data/fecharacters/%s_fe/' % racer):
            out['fe'].append(n)
    return out  # danicapatrick: dropped (owner, 2026-10-22)


# Ryo ('dragon': no Vita model, so the swap above never reached him; owner, 2026-11-30: his kart's transformation "looks low
# quality" - "try converting Ryo from PC"): the PC's body, car, boat, plane and All-Star missile laid over mobile's own scene
# (its skeletons, animations and seat stay), for the player's racer (localcharacters) and the character select (fe); the
# CPU's Ryo (characters) stays mobile's, as the other racers' CPU copies stay the Vita's (owner, 2026-11-30: "do not revert
# to mobile model"). The PC names some attributes
# differently from mobile's skeletons (matched only where mobile lacks the PC's own name).
RYO_PC_ALIASES = {(b'LOCATOR_SteeringWheel', b'bone'): b'SE_LOCATOR_SteeringWheel', (b'LOCATOR_Ground', b'bone'): b'SE_LOCATOR_Ground',
                  (b'LOCATOR_Ground', b'visibility'): b'SE_LOCATOR_Ground',
                  (b'LOCATOR_SteeringWheel', b'visibility'): b'SE_LOCATOR_SteeringWheel',
                  # (not SE_ENTITY_Dragon_Skeleton's: that is the hidden skeleton helper's - Ryo vanished in races, owner
                  # 2026-11-30; the body is drawn without a test)
                  (b'SE_ENTITY_Dragon_Meshes', b'visibility'): None}


def ryo_pc_scenes(conv):
    """{OBB path: bytes} - Ryo's localcharacters and fecharacters scenes with the PC's models."""
    import layout_learn
    import pc_model
    z = layout_learn.obb()
    paths = stock_racer_paths('dragon')
    out = {}
    # (the PC's player scene, localcharacters, as the other racers' - 2026-12-08)
    jobs = [(n, 'localcharacters/dragon/dragon' if vita_pack.find(PC, 'localcharacters/dragon/dragon.cpu.spc') else 'characters/dragon/dragon', False)
            for n in paths['race'] if '/localcharacters/' in n.lower()]
    jobs += [(n, 'fecharacters/dragon_fe/dragon_fe', True) for n in paths['fe']]
    for cpu_path, pc_base, by_name in jobs:
        gpu_path = cpu_path.replace('.etc.cpu.sao', '.etc.gpu.sao')
        res = vc.read_scene(z.read(cpu_path), z.read(gpu_path))
        pc = vc.read_scene(vita_pack.read_file(PC, pc_base + '.cpu.spc'), vita_pack.read_file(PC, pc_base + '.gpu.spc'))
        names = pc_model.racer_models(pc)
        conv.ctx.spec_scale = RACER_SPEC_SCALE
        conv.ctx.character = True
        try:
            # (the menu scene's skeletons have no visibility attributes at all: its PC parts are all drawn, as mobile's)
            pc_model.upgrade_scene(res, pc, conv, names, conv.report, by_name=by_name, aliases=RYO_PC_ALIASES, show_unmatched=by_name,
                                  refl_gamma=True, mat_patch=lambda m, d: brake_light_glow(m, d, conv.report))
        finally:
            conv.ctx.spec_scale = 1.0
            conv.ctx.character = False
        tmp = os.path.join(ROOT, 'out', 'tmp')
        os.makedirs(tmp, exist_ok=True)
        vc.write_scene(res, os.path.join(tmp, 'c'), os.path.join(tmp, 'g'))
        out[cpu_path] = open(os.path.join(tmp, 'c'), 'rb').read()
        out[gpu_path] = open(os.path.join(tmp, 'g'), 'rb').read()
    return out


# Vita audio (tools/vita_audio.py build -> out/audio/*.pck): the seven Wwise packages replace mobile's, stored (the game
# reads stored entries with fseek; a deflated one would be re-inflated from its start on every backward seek).
AUDIO_DIR = os.path.join(ROOT, 'out', 'audio')
AUDIO_PACKS = ['SoundBanks', 'StreamsEng', 'StreamsFra', 'StreamsGer', 'StreamsIta', 'StreamsSpa', 'StreamsMulti']
# English only (owner, 2026-11-08: plays in English; frees ~420 MB for track textures): the other voice packages are left
# out, so those languages fall back to mobile's own (whose voice lines do not match the Vita banks - not used here)
AUDIO_PACKS_SHIPPED = ['SoundBanks', 'StreamsEng', 'StreamsMulti']
# The add-on plus the OBB pass 2 GiB with the audio; runtime/obb_overlay.cpp reads 32-bit zip fields only (no zip64)
# and the game's zip code positions in u32, so the zip is written without zip64 records up to 4 GiB.
zipfile.ZIP64_LIMIT = (1 << 32) - 1


def write_audio(z):
    if not all(os.path.exists(os.path.join(AUDIO_DIR, pk + '.pck')) for pk in AUDIO_PACKS):
        print('audio: out/audio incomplete, mobile audio kept (run tools/vita_audio.py build)')
        return
    total = 0
    for pk in AUDIO_PACKS_SHIPPED:
        path = os.path.join(AUDIO_DIR, pk + '.pck')
        z.write(path, 'data/common/data/sound/%s.pck' % pk, compress_type=zipfile.ZIP_STORED)
        total += os.path.getsize(path)
    print('audio: Vita sound packages %d MB' % (total >> 20))
    print('UI: %d files of other languages left out (English only)' % len(_ui_skipped))


# The tuning files (owner, 2026-10-31: builds too long - a lighting tweak rebuilt and copied the whole 2.6 GB add-on):
# the per-track files only the app reads (data/hd/saartplus/lights, tonemap, grading, envcube, sunlit; a few MB) go to
# a second small zip, out/SAARTplus_tune.zip -> Documents/original/SAARTplus_tune.zip, which runtime/obb_overlay.cpp
# addon_read looks in first (then SAARTplus.zip). --tune writes only that zip (seconds); --single puts everything in
# SAARTplus.zip again (the finished build) and deletes the small one. Each file is cached (out/cache/tuning) under a key
# of the build tools' source and its track's source files (size + time), so a full build recomputes none of them
# unless something they come from changed.
TUNE_ZIP = os.path.join(ROOT, 'out', 'SAARTplus_tune.zip')
TUNE_CACHE = os.path.join(ROOT, 'out', 'cache', 'tuning')
TUNE_STAMP = 'data/hd/saartplus/tune_build.txt'


# The PC build's water (runtime/gl_pcwater.cpp, analysis/pc_water.md): data/hd/saartplus/pcwater/<folder>.bin. For each of the
# track's Vita water nodes (found at run time by the UV scale and velocity the game uploads) the PC WaterShader4 node's
# constants, as its OnUpdateMaterial and SetColourShader use them, its depth fog ramp and flow map; then the ripple maps.
# Burning Rangers uses PC WaterShader2, Afterburner its own shader (its UVs are linear in world x, z, so its meshes stay as
# they are). Adder's Lair's lava is left alone (owner).
PCWATER_DIR = 'data/hd/saartplus/pcwater/'
PCWATER_TRACKS = {'allstarfinale', 'billyhatcher', 'houseofthedead', 'monkeyball', 'nights', 'outrun', 'panzerdragoon', 'samba',
                  'seasidehill2', 'shinobi', 'skiesofarcadia'}
WATER_SHADER4_PC = 0x02c6a9ab
WATER13_RENDERABLE_TYPE = 0x007ef20d
DEFAULT_FLOW_HASH = 0xa4c77627
PCWATER_UV_TRACKS = PCWATER_TRACKS | {'burningrangers'}  # the meshes get the surface's own UVs (WATER13_PC_UVS)
WATER_SHADER2_PC = 0x0ccc71c6
AFTERBURNER_WATER_PC = 0x0d666f38
PCWATER_VALUES = 28 + 28  # floats per node: Values in runtime/gl_pcwater.cpp
PCWATER_NODE_WORDS = ('lake', 'cave', 'lower', 'upper', 'whirlpool', 'exit')
# Samba Studios' chilli-sauce pit stays the game's (owner, 2026-11-10, captures 4703-5199: dark olive with streaks; the
# Vita's is opaque orange with yellow flecks): the PC WaterShader4 is see-through and showed the pit's blue floor through
# an orange tint. Its node is still written (kind 4) so the match by UV scale finds it and declines.
# Nodes that also draw the game water shader's sparkle flecks (kind | 0x100; runtime/gl_pcwater.cpp FLECKS): Samba Studios'
# canal (owner, 2026-11-11: its flecks gone with the PC water - the PC node's own sparkle is a faint grey, 0.039).
# Back to the PC water (owner, 2026-11-12, later: the pit should glow orange from under the surface - the hybrid lights
# were the problem, not the PC water; with full lights the orange lamps under it show, the game's opaque surface hid them)
PCWATER_GAME_NODES = set()
PCWATER_FLECK_NODES = set()  # ('juice' until 2026-11-13: owner - the flecks 'look like confetti'; PCWATER_SPARKLE instead)
# Sparkle taken from another track's PC water node (sparkle params 4 + colour 3, values[10:17]): Samba Studios' canal gets
# Billy Hatcher's (power 30, white 1.97 - its glints reach HDR whites; owner, 2026-11-13: 'the glints I'm going for'); the
# canal's own was a faint grey 0.096
PCWATER_SPARKLE = {'juice': ('billyhatcher', 0)}  # (removed 2026-12-18 morning, back the same day - owner: the canal "missing the speckle (which we removed) add it back")
# ... and its sharpness (values[10], the exponent on the reflection): Billy Hatcher's 30 on the canal's finer ripples gave
# 'wayyy too many' glints (owner, 2026-11-13) - fewer, as bright
PCWATER_SPARKLE_POWER = {'juice': 160.0}  # (120 still 'too obvious': 160, and the colour x0.5 below)
PCWATER_SPARKLE_GAIN = {'juice': 0.5}
# Water ramps recoloured (r kept; g, b = r x these; alpha kept): the space set's sauce yellow (owner, 2026-11-13)
PCWATER_TINT = {}  # (chilli (0.85, 0.08) yellow undone: owner, 2026-11-13 'change the water back to orange')
# Water ramps (the colour by depth) made lighter: the space set's orange pit (owner, 2026-11-12: "not a light enough bright
# enough orange" with the space set's dark indoor lighting)
PCWATER_BRIGHTEN = {}  # (chilli 1.8 / 2.6 tried: its ramp's red is 255 already - only greener; replaced by PCWATER_GLOW)
# Glowing pools (kind | 0x200; runtime/gl_pcwater.cpp u_glow): the seen-through floor at least this bright (base) - the
# space-set sauce's ramp alpha is 2-85 in the shallows, so its colour is mostly the indoor zone's dark floor x orange
# (owner, 2026-11-13: 'still too dark')
PCWATER_GLOW = {}  # (chilli 0.5 undone: owner, 2026-11-13 - 'the lights under the water, not the water itself'; LAMP_TWEAKS)
# A glowing pool's own light (kind | 0x200, colour in the unused shallow slot values[28:31]; runtime/gl_pcwater.cpp u_glowc):
# the space-set sauce glows yellow-orange like lava in the owner's PC clip (2026-11-13, 1:02-1:15)
# Per node, the water's light x this (tuning, measured against PC footage - owner, 2026-12-18, Samba Studios' moon sauce: "a push towards
# yellow ... seems like a brightness issue"; tap 4174 vs PC 70734 (60 fps index): ours 155 98 18 / 180 128 40, the PC 202 123 16 / 240 178 20 -
# the hue already the PC's (G/R 0.63-0.71 vs 0.61-0.74), the tone curve's input ~2x short in linear = light x 2^(1/2.2) in the linear sum)
PCWATER_LIGHT_GAIN = {'samba': {'chilli': 1.37}}
PCWATER_SURFACE_GLOW = {}  # (Samba's chilli glow (0.95 0.53 0.10), removed 2026-12-18 - the PC's own water constants)  # owner 2026-11-13: a little too bright
PCWATER_SAMBA_ORDER = ('chilli', 'juice')
# ... the same on other tracks, by Vita water node index (owner, 2026-11-14: Graveyard Gig's poison water "not green like
# it's supposed to be" - capture 7367: the water adds almost nothing over a dark riverbed, lit by the blue moon at light
# scale 0.19; on PC (clip Ly2YjFtllhE) it glows bright lime green). A first value by eye, as the sauce's.
# Depth fog scale per track, in place of the node's own refraction.z (1 / its depth range). NiGHTS (owner, 2026-11-27:
# "yes do the water change"): PC node 1/50; LIGHT DEBUG WATER DEPTH (captures 6244 / 6809) showed the channel's middle past
# the ramp's end - the near-black colour - where the PC shows translucent green; 1/150 puts it mid-ramp (teal).
# Billy Hatcher (owner, 2026-11-29: cave water "still dark"; captures 4695 / 4752: the bed under it now 0.04 / 0.06 / 0.23, the
# river surface 0.004 / 0.018 / 0.048 - its ramp's near-black deep end; the PC clip shows the cave water pale cyan, the ramp's
# shallow end): PC node 1/100 -> 1/400.
PCWATER_DEPTH_SCALE = {'nights': 1.0 / 150.0}  # (Billy Hatcher's 1/400 out 2026-12-23: its water lit in the PC's linear light, the PC's own 1/100)
PCWATER_TRACK_SURFACE_GLOW = {}  # (Graveyard Gig's 0.30 0.85 0.12 out 2026-12-23: its canal lit in the PC's linear light)


def _dxt_rgba(d, w, h, alpha_blocks):
    """Level 0 of a DXT1 (alpha_blocks False) or DXT5 surface as RGBA bytes."""
    out = bytearray(w * h * 4)
    at = 128
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            al = [255] * 8
            abits = 0
            if alpha_blocks:
                a0, a1 = d[at], d[at + 1]
                abits = int.from_bytes(d[at + 2:at + 8], 'little')
                if a0 > a1:
                    al = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
                else:
                    al = [a0, a1] + [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255]
                at += 8
            c0, c1, bits = struct.unpack_from('<2HI', d, at)
            at += 8
            e = [((c >> 11 & 31) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31) for c in (c0, c1)]
            if c0 > c1 or alpha_blocks:
                pal = e + [tuple((2 * x + y) // 3 for x, y in zip(e[0], e[1])), tuple((x + 2 * y) // 3 for x, y in zip(e[0], e[1]))]
            else:
                pal = e + [tuple((x + y) // 2 for x, y in zip(e[0], e[1])), (0, 0, 0)]
            for y in range(4):
                for x in range(4):
                    if bx + x < w and by + y < h:
                        i = (by + y) * w + bx + x
                        k = bits >> (2 * (4 * y + x)) & 3
                        out[4 * i:4 * i + 4] = bytes(pal[k]) + bytes([al[abits >> (3 * (4 * y + x)) & 7]])
    return bytes(out)


def _dds_rgba(d, what):
    """(width, height, mip levels, RGBA bytes of all levels) of a .dds: BGRA, or level 0 of DXT1 / DXT5."""
    if d[:4] == b'DDS ' and d[84:88] in (b'DXT1', b'DXT5'):
        h, w = struct.unpack_from('<2I', d, 12)
        return w, h, 1, _dxt_rgba(d, w, h, d[84:88] == b'DXT5')
    if d[:4] != b'DDS ' or struct.unpack_from('<I', d, 88)[0] != 32 or struct.unpack_from('<I', d, 92)[0] != 0xff0000:
        raise SystemExit('pcwater: %s is not BGRA' % what)
    h, w = struct.unpack_from('<2I', d, 12)
    mips = max(struct.unpack_from('<I', d, 28)[0], 1)
    n = sum(max(w >> m, 1) * max(h >> m, 1) * 4 for m in range(mips))
    px = bytearray(d[128:128 + n])
    if len(px) != n:
        raise SystemExit('pcwater: %s is short' % what)
    px[0::4], px[2::4] = px[2::4], px[0::4]
    return w, h, mips, bytes(px)


def _strings(p):
    return re.findall(rb'assets/[\w./-]+\.texture', p)


def _pcwater_extra(shallow=(0, 0, 0), deep=(0, 0, 0), uv_scale=(0, 0, 0, 0), uv_speed=(0, 0, 0, 0), weights=(0, 0), foam=(0, 0, 0, 0),
                   fit_u=(0, 0, 0), fit_v=(0, 0, 0), foam_off=(0, 0)):
    return list(shallow) + list(deep) + list(uv_scale) + list(uv_speed) + list(weights) + list(foam) + list(fit_u) + list(fit_v) + list(foam_off)


def _plane_fit(samples, col):
    # least squares of a plane over (x, z): the normal equations by Cramer's rule
    xx = xz = x1 = zz = z1 = n = xc = zc = c1 = 0.0
    for q in samples:
        x, z, c = q[0], q[1], q[col]
        xx += x * x; xz += x * z; x1 += x; zz += z * z; z1 += z; n += 1; xc += x * c; zc += z * c; c1 += c
    det3 = lambda m: (m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]))
    d = det3((xx, xz, x1, xz, zz, z1, x1, z1, n))
    return (det3((xc, xz, x1, zc, zz, z1, c1, z1, n)) / d, det3((xx, xc, x1, xz, zc, z1, x1, c1, n)) / d,
            det3((xx, xz, xc, xz, zz, zc, x1, z1, c1)) / d)


def pcwater_node_values(track, node):
    """The 56 values of a built PC water node of another track (its pcwater file, parsed back)."""
    d = track_pcwater_file(track)
    nn, nr, nv = struct.unpack_from('<3I', d, 4)
    o = 20
    for i in range(nn):
        v = list(struct.unpack_from('<%df' % nv, d, o + 24))
        if i == node:
            return v
        o += 24 + 4 * nv + 1024
        fw, fh, _ = struct.unpack_from('<3I', d, o)
        o += 12 + fw * fh * 4
    raise ValueError('%s pcwater: no node %d' % (track, node))


def _pcwater_foot(nodes, normals, tex, old_k, foam=None, cube=None):
    head = b'PCW4' + struct.pack('<3I', len(nodes), len(normals), PCWATER_VALUES) + struct.pack('<f', old_k)
    tail = bytearray()
    for q in normals:
        w, h, mips, px = _dds_rgba(tex[q], q)
        if w != h:
            raise SystemExit('pcwater: ripple map %dx%d' % (w, h))
        tail += struct.pack('<2I', w, mips) + px
    if foam:
        tail += struct.pack('<2I', foam[0], foam[1]) + foam[2]
    else:
        tail += struct.pack('<2I', 0, 0)
    if cube:
        tail += struct.pack('<I', cube[0]) + cube[1]
    else:
        tail += struct.pack('<I', 0)
    return head + b''.join(nodes) + bytes(tail)


def _pcwater_node(kind, key, normal, values, fog=b'', flow=(0, 0, 0x1401, b'')):
    if len(values) != PCWATER_VALUES:
        raise ValueError('pcwater: %d values' % len(values))
    return (struct.pack('<4f', *key) + struct.pack('<2I', kind, normal) + struct.pack('<%df' % len(values), *values)
            + (fog or bytes(1024)) + struct.pack('<3I', flow[0], flow[1], flow[2]) + flow[3])


def track_afterburner_water(track):
    res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                        vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    tex = {}
    for r in res:
        if r.type == vc.TEXTURE_TYPE:
            at = bytes(r.payload).find(b'assets/')
            if at >= 0:
                tex[bytes(r.payload)[at:].split(b'\0')[0]] = r.gpu
    samples = []
    for r in res:
        if r.type == WATER13_RENDERABLE_TYPE:
            b = bytes(r.payload)
            vs = struct.unpack_from('<I', b, 22 * 4)[0]
            samples += [struct.unpack_from('<20f', b, vs + 80 * i) for i in range((len(b) - vs) // 80)]
    q = [(v[0], v[2], v[7], v[11]) for v in samples]
    fit_u, fit_v = _plane_fit(q, 2), _plane_fit(q, 3)
    err = max(max(abs(fit_u[0] * a[0] + fit_u[1] * a[1] + fit_u[2] - a[2]), abs(fit_v[0] * a[0] + fit_v[1] * a[1] + fit_v[2] - a[3])) for a in q)
    if err > 0.002:
        raise SystemExit('%s pcwater: UVs not linear in x, z (error %g)' % (track, err))
    lum = lambda c: 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    sb = track_sunlit_file(track)
    sun = pc_lights_summary(track)
    port = [a + b for a, b in zip(struct.unpack_from('<3f', sb, 8), struct.unpack_from('<3f', sb, 20))]
    unit = lum(port) / (lum(sun[1]) * sun[0])
    # Fields as the PC / Vita node holds them: the mobile class has one more (Foam_Blend) ahead of the normals' speed, so
    # from +0xf4: U, V speed, U, V scale, Z scale, sparkle normal scale, power. OnRegisterAttributes 0x40a9c0, values fit.
    # Foam map placement: the mobile node's world mapping (+0x114 .. +0x120). Each big wake then starts at a carrier's stern,
    # allied (0, -213) and (-54, -631), enemy (274, -2019) and (298, -2263); by the mesh UVs they start about 1180 units off.
    import layout_learn
    mob = next(r for r in vc.read_scene(layout_learn.obb().read('data/hd/data/levels/afterburner/Afterburner.etc.cpu.sao'), b'')
               if r.type == AFTERBURNER_WATER_PC)
    foam_place = struct.unpack_from('<4f', bytes(mob.payload), 0x114)
    print('  pcwater %s: foam map placement %s' % (track, ['%.5g' % x for x in foam_place]))
    nodes, normals = [], []
    # The close node for both surfaces: the PC gives the distant one a blank map, which would cut the wakes at the close mesh's
    # edge (z -3000) with the mobile placement.
    pc_nodes = [r for r in res if r.type == AFTERBURNER_WATER_PC and b'closeWater' in bytes(r.payload)]
    foam_rgba, foam_w, cube = None, 0, None
    for pn in pc_nodes:
        p = bytes(pn.payload)
        f = lambda o, n: list(struct.unpack_from('<%df' % n, p, o))
        names = _strings(p)
        by = lambda word: next(n for n in names if word in n)
        fr, rf = f(0xb0, 3), f(0xc0, 4)
        map_path = by(b'watertrail_uvmap')
        normal_path = by(b'normal_speckle')
        if normal_path not in normals:
            normals.append(normal_path)
        d = tex[map_path]
        w, h = struct.unpack_from('<2I', d, 16)[0], struct.unpack_from('<I', d, 12)[0]
        if d[84:88] == b'q\0\0\0':  # RGBA half float, level 0
            flow = (w, h, 0x8D61, d[128:128 + w * h * 8])
        else:
            mw, mh, _, px = _dds_rgba(d, map_path)
            flow = (mw, mh, 0x1401, px[:mw * mh * 4])
        colour = f(0x80, 4)
        sparkle_n, power = f(0x108, 1)[0], f(0x10c, 1)[0]
        speed_u, speed_v, scale_u, scale_v, scale_z = f(0xf4, 5)
        values = (fr + [1 / rf[0], rf[1], 1 / rf[2], rf[3]] + [scale_u, scale_v, scale_z] + [sparkle_n, sparkle_n, sparkle_n, power]
                  + [c * colour[3] * unit for c in colour[:3]] + [1.0] + [speed_u, speed_v, 0.0] + f(0xe0, 1) + [0.0] * 6
                  + _pcwater_extra(shallow=f(0x90, 3), deep=f(0xa0, 3), foam=[f(0xe4, 1)[0], f(0xe8, 1)[0], f(0xf0, 1)[0], f(0xec, 1)[0]],
                                   uv_scale=foam_place, fit_u=fit_u, fit_v=fit_v))
        key = (2.0, 20.0, 0.0, 0.0)  # Vita Foam_U, V as uploaded (m_vFoamScale.xy); the only node
        nodes.append(_pcwater_node(3, key, normals.index(normal_path), values, flow=flow))
        foam_path = by(b'watertrail_foam')
        fd = tex[foam_path]
        foam_w = struct.unpack_from('<I', fd, 16)[0]
        foam_rgba = _dds_rgba(fd, foam_path)[3]
        cube_path = by(b'skycubemap')
        cd = tex[cube_path]
        size = struct.unpack_from('<I', cd, 16)[0]
        cube = (size, cd[128:128 + 6 * size * size * 8])
    print('  pcwater %s: Afterburner shader, uv error %.2g, sparkle unit %.3f' % (track, err, unit))
    return _pcwater_foot(nodes, normals, tex, 1.0, foam=(foam_w, foam_w, foam_rgba), cube=cube)


def track_ws2_water(track):
    res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                        vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    tex = {}
    for r in res:
        if r.type == vc.TEXTURE_TYPE:
            at = bytes(r.payload).find(b'assets/')
            if at >= 0:
                tex[bytes(r.payload)[at:].split(b'\0')[0]] = r.gpu
    pn = next(r for r in res if r.type == WATER_SHADER2_PC)
    p = bytes(pn.payload)
    f = lambda o, n: list(struct.unpack_from('<%df' % n, p, o))
    names = _strings(p)
    if len(names) != 4 or names[2] not in tex:
        raise SystemExit('%s pcwater: WaterShader2 textures %r' % (track, names))
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    vita = vc.read_scene(s[0], b'')
    # OnUpdateMaterial 0x407dec: shallow, deep = colour x alpha; fresnel; refraction x, z inverted; z-scale .w dims the shadow
    fr, rf, zs = f(0xb0, 2), f(0xc0, 4), f(0x110, 4)
    a, b = f(0x80, 4), f(0x90, 4)
    values = (fr + [0.0] + [1 / rf[0], rf[1], 1 / rf[2], zs[3]] + [0.0] * 3 + [0.0] * 4 + [0.0] * 3 + [0.0] + [0.0] * 3 + [0.0] + [0.0] * 6
              + _pcwater_extra(shallow=[c * a[3] for c in a[:3]], deep=[c * b[3] for c in b[:3]], uv_scale=f(0xd0, 4), uv_speed=f(0xe0, 4), weights=zs[:2]))
    nodes = []
    for vn in (r for r in vita if r.type == WATER_SHADER5):
        vp = bytes(vn.payload)
        sx, sy = struct.unpack_from('<2f', vp, 0xb0)
        m = max(abs(sx), abs(sy))
        if m > WATER_SCALE_MAX:
            sx, sy = sx * WATER_SCALE_MAX / m, sy * WATER_SCALE_MAX / m
        nodes.append(_pcwater_node(2, [sx, sy] + list(struct.unpack_from('<2f', vp, 0xb8)), 0, values))
    print('  pcwater %s: WaterShader2, shallow %s deep %s, %d Vita nodes' % (track, ['%.3f' % c for c in values[28:31]], ['%.3f' % c for c in values[31:34]], len(nodes)))
    return _pcwater_foot(nodes, [names[2]], tex, _pcwater_old_k(vita))


def _pcwater_old_k(vita):
    # what the old water's UV scale must become on these UVs: old UV per new UV (WATER13_UV_SCALE x tile fields / vertex UVs)
    ratios = []
    for r in vita:
        if r.type != WATER13_RENDERABLE_TYPE:
            continue
        b = bytes(r.payload)
        vs, at = struct.unpack_from('<2I', b, 22 * 4)
        for k in range((vs - at) // 112):
            o = at + 112 * k
            i0, _, i2, _ = struct.unpack_from('<4H', b, o)
            u = struct.unpack_from('<4f', b, o + 80)
            v = struct.unpack_from('<4f', b, o + 96)
            a0 = struct.unpack_from('<f', b, vs + 80 * i0 + 28)[0], struct.unpack_from('<f', b, vs + 80 * i0 + 44)[0]
            a2 = struct.unpack_from('<f', b, vs + 80 * i2 + 28)[0], struct.unpack_from('<f', b, vs + 80 * i2 + 44)[0]
            d = math.hypot(a0[0] - a2[0], a0[1] - a2[1])
            if d > 1e-6:
                ratios.append(math.hypot(u[0] - u[2], v[0] - v[2]) * vc.WATER13_UV_SCALE / d)
    ratios.sort()
    return ratios[len(ratios) // 2] if ratios else 1.0


def track_pcwater_file(track):
    if not os.path.isdir(PC):
        return None
    if track == 'afterburner':
        return track_afterburner_water(track)
    if track == 'burningrangers':
        return track_ws2_water(track)
    if track not in PCWATER_TRACKS:
        return None
    res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                        vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    pc_nodes = [r for r in res if r.type == WATER_SHADER4_PC]
    if not pc_nodes:
        raise SystemExit('%s pcwater: no WaterShader4 node' % track)
    tex = {}
    for r in res:
        if r.type == vc.TEXTURE_TYPE:
            at = bytes(r.payload).find(b'assets/')
            if at >= 0:
                tex[bytes(r.payload)[at:].split(b'\0')[0]] = r.gpu
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    vita = vc.read_scene(s[0], b'')
    vita_nodes = [r for r in vita if r.type == WATER_SHADER5]
    if not vita_nodes:
        raise SystemExit('%s pcwater: no Vita water node' % track)

    def pc_node(i, name):
        if len(pc_nodes) == 1:
            return pc_nodes[0]
        word = PCWATER_SAMBA_ORDER[i] if track == 'samba' else next((w for w in PCWATER_NODE_WORDS if w in name), None)
        hit = [n for n in pc_nodes if word and re.search(b'WaterShader\\w*' + word.encode(), bytes(n.payload), re.I)]
        if len(hit) != 1:
            raise SystemExit('%s pcwater: Vita node %r matches %d PC nodes' % (track, name, len(hit)))
        return hit[0]

    # The node's light is in PC units; this port's scene in the lightmap's (ambient + flat-ground sun). Taken as is, Seaside
    # Hill's deep water came out 7x too bright against the seabed it blends with. Scale = luminance of the port's / the PC's.
    lum = lambda c: 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    sb = track_sunlit_file(track)
    if not sb or sb[:4] != b'SUN3':
        raise SystemExit('%s pcwater: no run-time sun data' % track)
    amb, port_sun = struct.unpack_from('<3f', sb, 8), struct.unpack_from('<3f', sb, 20)
    port_light = [a + b for a, b in zip(amb, port_sun)]
    sun = pc_lights_summary(track)
    if sun and lum(sun[1]) * sun[0] > 1e-3:
        unit = lum(port_light) / (lum(sun[1]) * sun[0])
        light = [c * sun[0] * unit for c in sun[1]]
    else:  # no PC sun: the port's light as it is
        unit, light = 1.0, port_light
    if track == 'billyhatcher':  # (lit in the PC's linear light, gl_pcwater set_linear: the PC's own units, lap 1's moon)
        unit, light = 1.0, [0.1098, 0.2314, 0.8824]

    old_k = _pcwater_old_k(vita)

    normals, built = [], []
    for i, vn in enumerate(vita_nodes):
        vp = bytes(vn.payload)
        at = vp.find(b'WaterShader5')
        name = vp[at:].split(b'\0')[0].decode(errors='replace').lower() if at >= 0 else ''
        pn = pc_node(i, name)
        p = bytes(pn.payload)
        f = lambda o, n: list(struct.unpack_from('<%df' % n, p, o))
        path = lambda o: p[struct.unpack_from('<I', p, o)[0]:].split(b'\0')[0]
        fog_path, normal_path, flow_path = path(0x160), path(0x180), path(0x1a0)
        for q in (fog_path, normal_path, flow_path):
            if not q.endswith(b'.texture') or q not in tex:
                raise SystemExit('%s pcwater: texture %s not found' % (track, q))
        sx, sy = struct.unpack_from('<2f', vp, 0xb0)
        m = max(abs(sx), abs(sy))
        if m > WATER_SCALE_MAX:  # cap_water_scale: what the game will upload
            sx, sy = sx * WATER_SCALE_MAX / m, sy * WATER_SCALE_MAX / m
        key = [sx, sy] + list(struct.unpack_from('<2f', vp, 0xb8))
        u_scale, v_scale, n_scale, z_scale = f(0x94, 1)[0], f(0x98, 1)[0], f(0x9c, 1)[0], f(0xa4, 1)[0]
        e0, e1, e2, e3 = f(0xe0, 4)
        colour = f(0xc0, 4)
        spark = f(0x110, 4)
        values = (f(0xd0, 3) + [1 / e0, e1, 1 / e2, e3] + [u_scale * n_scale, v_scale * n_scale, z_scale] + [max(spark[0], 1e-5)] + spark[1:]
                  + [c * colour[3] * spark[1] * unit for c in colour[:3]] + [f(0xf0, 1)[0]] + [-0.75, 0.0, 0.5] + f(0x90, 1)
                  + [0.2 * unit] * 3 + light + _pcwater_extra())
        fw, fh, _, fpx = _dds_rgba(tex[fog_path], fog_path)
        row = fh // 2 * fw * 4  # 1 or 16 rows, the same ramp
        if fw != 256:
            raise SystemExit('%s pcwater: fog ramp %d wide' % (track, fw))
        fog = fpx[row:row + 1024]
        if track == 'samba' and PCWATER_SAMBA_ORDER[i] in PCWATER_TINT:  # the ramp recoloured: g, b from r (alpha kept)
            tg, tb = PCWATER_TINT[PCWATER_SAMBA_ORDER[i]]
            q = bytearray(fog)
            for j in range(0, len(q), 4):
                q[j + 1], q[j + 2] = min(255, int(q[j] * tg)), min(255, int(q[j] * tb))
            fog = bytes(q)
        if track == 'samba' and PCWATER_SAMBA_ORDER[i] in PCWATER_BRIGHTEN:  # the ramp's colour lighter (alpha kept)
            k = PCWATER_BRIGHTEN[PCWATER_SAMBA_ORDER[i]]
            fog = bytes(min(255, int(round(b * k))) if j % 4 != 3 else b for j, b in enumerate(fog))
        if normal_path not in normals:
            normals.append(normal_path)
        flow = (0, 0, 0x1401, b'')
        kind = 0
        if struct.unpack_from('<I', p, 0x8c)[0] != DEFAULT_FLOW_HASH:
            fw2, fh2, _, fl = _dds_rgba(tex[flow_path], flow_path)
            flow = (fw2, fh2, 0x1401, fl[:fw2 * fh2 * 4])
            kind = 1
        if track == 'samba' and PCWATER_SAMBA_ORDER[i] in PCWATER_GAME_NODES:
            kind = 4  # left to the game's own water shader (runtime/gl_pcwater.cpp begin)
        if track == 'samba' and PCWATER_SAMBA_ORDER[i] in PCWATER_FLECK_NODES:
            kind |= 0x100  # + the game water's flecks
        if track == 'samba' and PCWATER_SAMBA_ORDER[i] in PCWATER_SPARKLE:
            src_track, src_node = PCWATER_SPARKLE[PCWATER_SAMBA_ORDER[i]]
            values = list(values)
            values[10:17] = pcwater_node_values(src_track, src_node)[10:17]
            if PCWATER_SAMBA_ORDER[i] in PCWATER_SPARKLE_POWER:
                values[10] = PCWATER_SPARKLE_POWER[PCWATER_SAMBA_ORDER[i]]
            if PCWATER_SAMBA_ORDER[i] in PCWATER_SPARKLE_GAIN:
                values[14:17] = [x * PCWATER_SPARKLE_GAIN[PCWATER_SAMBA_ORDER[i]] for x in values[14:17]]
        if track == 'samba' and PCWATER_SAMBA_ORDER[i] in PCWATER_SURFACE_GLOW:
            kind |= 0x200
            values = list(values)
            values[28:31] = list(PCWATER_SURFACE_GLOW[PCWATER_SAMBA_ORDER[i]])
        if track in PCWATER_DEPTH_SCALE:
            values = list(values)
            values[5] = PCWATER_DEPTH_SCALE[track]  # (fresnel 3, refraction 4: x, y, z, w)
        if i in PCWATER_TRACK_SURFACE_GLOW.get(track, {}):
            kind |= 0x200
            values = list(values)
            values[28:31] = list(PCWATER_TRACK_SURFACE_GLOW[track][i])
        if track == 'samba' and PCWATER_SAMBA_ORDER[i] in PCWATER_GLOW:
            kind |= 0x200  # glowing: the floor seen through at least 'base' bright
            values = list(values)
            values[22:25] = [PCWATER_GLOW[PCWATER_SAMBA_ORDER[i]]] * 3  # base (fresnel 3, refraction 4, normal 3, sparkle 4 + 3, velocity, flow 3 + 1)
        if PCWATER_SAMBA_ORDER[i] in PCWATER_LIGHT_GAIN.get(track, {}) if track == 'samba' else False:
            values = list(values)
            values[25:28] = [x * PCWATER_LIGHT_GAIN[track][PCWATER_SAMBA_ORDER[i]] for x in values[25:28]]  # (the light colour)
        if track in NO_LIGHTMAP_LAMP_TRACKS or track in PCWATER_BOX_UNSHADOWED:
            kind |= 0x400  # lit by the PC lamp where the sun is boxed in (gl_pcwater, Samba Studios' moon sauce)
        built.append(_pcwater_node(kind, key, normals.index(normal_path), values, fog=fog, flow=flow))
        print('  pcwater %s: node %d %r <- %s, key %s, flow %dx%d' % (track, i, name[:34], os.path.basename(fog_path.decode()), ['%.3g' % x for x in key], flow[0], flow[1]))
    print('  pcwater %s: light scale %.3f, light %s, old water UV x %.2f, %d ripple maps' % (track, unit, ['%.2f' % c for c in light], old_k, len(normals)))
    return _pcwater_foot(built, normals, tex, old_k)


def _tune_key(track):
    import hashlib
    h = hashlib.sha1()
    for f in ('saartplus_build.py', 'vita_convert.py', 'vita_pack.py', 'sh_grid.py', 'native.py', 'moonshade.cpp'):
        fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), f)
        if os.path.exists(fp):
            h.update(open(fp, 'rb').read())
    h.update(track.encode())
    for d in (VITA, PC):  # the packs the track's files live in (size + time of each)
        try:
            for n in sorted(os.listdir(d))[:64]:
                st = os.stat(os.path.join(d, n))
                h.update(repr((n, st.st_size, int(st.st_mtime))).encode())
        except OSError:
            pass
    return h.hexdigest()


# The scene's shadow-only models (owner, 2026-11-25: Samba Studios' moon surface "a white that's a little too bright instead of
# the dark blue" - capture 10027: the floor sunlit, nothing shading it; the moon set's shade is se_entityshadow_shadowcaster
# e7e7ec37, an 8-vertex box over the set, drawn by the console's / PC's shadow pass only: the mobile engine has none, so the
# real-time shadows, made from the game's draws, never had it). 12 of 21 tracks have such models (shadowcaster / shadowhulls /
# treeshadowcaster); 'shadowplane' (Burning Rangers) left out - a receiver. Their triangles - every sector run, each once - in
# world space: 'SHC1', u32 chunks, each {u32 vertices, u32 indices, float3 positions, u16 indices padded to 4}; runtime
# gl_shadows.cpp casts them from the race's start.
SHADOWCASTER_DIR = 'data/hd/saartplus/shadowcasters/'
SHADOWCASTER_NAME = re.compile(r'shadowcaster|shadowhull')
VITA_SHADOWCASTER_OFF = set()


def track_shadowcasters_file(track):
    import lightbake
    try:
        res = lightbake.scene(track)
    except (OSError, KeyError, ValueError):
        return None
    place = lightbake.placements(res)
    verts, idx = [], []
    for r in () if track in VITA_SHADOWCASTER_OFF else res:
        if r.type != vc.MODEL_TYPE or r.name_hash not in place:
            continue
        nm = re.search(rb'([A-Za-z0-9_]+)\.model', r.payload[:4000])
        if not nm or not SHADOWCASTER_NAME.search(nm.group(1).decode().lower()):
            continue
        try:
            segs = lightbake.segments(r)
        except (KeyError, ValueError, struct.error, IndexError):
            continue
        for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs) in segs:
            pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
            if pe is None or pe[2] not in (4, 5):
                continue

            def pos(i):
                o = base + i * stride + pe[1]
                return struct.unpack_from('<3f', src, o) if pe[2] == 5 else tuple(lightbake._half(src, o + 2 * k) for k in range(3))
            for rows in place[r.name_hash]:
                vmap, tris = {}, set()
                for a, n in runs:
                    for t in range(first + a, first + a + n - 2, 3):
                        try:
                            ids = tuple(struct.unpack_from('<H', gpu, ioff + 2 * (t + k))[0] + basev for k in range(3))
                        except struct.error:
                            break
                        if max(ids) >= count or ids in tris:
                            continue
                        tris.add(ids)
                        fb = PC_SHADOW_FLOOR_BELOW.get(track)
                        if fb is not None:  # (floor copies left out: flat and below the track's floor height - they self-shadow the floor)
                            wy = [lightbake.transform(rows, pos(i))[1] for i in ids]
                            if max(wy) < fb and max(wy) - min(wy) < 0.5:
                                continue
                        if len(verts) + 3 > 65535:
                            break
                        for i in ids:
                            if i not in vmap:
                                vmap[i] = len(verts)
                                verts.append(lightbake.transform(rows, pos(i)))
                            idx.append(vmap[i])
    chunks = [(verts, idx)] if idx else []
    chunks += _pc_shadow_chunks(track)
    if not chunks:
        return None
    out = bytearray(b'SHC1' + struct.pack('<I', len(chunks)))
    for verts, idx in chunks:
        out += struct.pack('<2I', len(verts), len(idx))
        out += struct.pack('<%df' % (3 * len(verts)), *[c for v in verts for c in v])
        out += struct.pack('<%dH' % len(idx), *idx)
        if len(idx) % 2:
            out += b'\0\0'
    return bytes(out)


# The PC environment's own shadow-only copy (owner, 2026-12-15: the canyon cracks without their deep shadow - stage dumps at the crack
# pixels: the composite took 5-18 %; a ray from them toward the sun meets the canyon rim 57-85 units up, above the screen: the game never
# draws it, so the caster capture never had it). The PC's shadow pass draws se_entityshadow_bakeddefinition_environment whatever the camera
# sees; cast here from the race's start like the scene's shadow-only models (chunks of at most 65535 vertices, u16 indices)
# (OFF - owner, 2026-12-15: "the change ruined lighting ... the map is covered in shade": the PC shadow copy holds the ground itself 0-0.06
# units over the real surface - 300 / 300 sunlit road samples blocked at 0.00-0.01 (scratchpad proxytest.py): self-shadowing everywhere
# without the PC's depth offset)
# (+ Samba Studios' kong shadow model - owner, 2026-12-18: the first studio's "light leak" at its entrance, tap 1939: the sun on the carpet past
# the doors - the roof above / behind the camera is not drawn, so it cast nothing; the PC's shadow pass draws se_entityshadow_bakeddefinition_kong
# wherever the camera is: 761 triangles over the first studio, roof and walls 80-200 up; its floor-like triangles (7: flat, under y -30, the
# Dragon Canyon self-shadowing) left out by PC_SHADOW_FLOOR_BELOW)
PC_SHADOW_MODELS = {'samba': {b'se_entityshadow_bakeddefinition_kong'}}
PC_SHADOW_FLOOR_BELOW = {'samba': -30.0}
# (+ Temple Trouble's colonnade roof - owner, 2026-12-19, PC frames 86876-87575: "Many skylights but they disappear as i pass and various
# shadows pop in and out": [castchk] taps 3677 / 3725 - the environment bake's roof piece (origin 71 67 511), cast only while the game draws
# it; the PC's shadow pass draws se_entityshadow_bakeddefinition_environment, over the colonnade a sparse beam roof (20-60 triangles per
# 40 units at y 60-90) - only its triangles inside PC_SHADOW_REGION (centroid), the visual pieces there not cast (gl_shadows))
PC_SHADOW_MODELS['monkeyball'] = {b'se_entityshadow_bakeddefinition_environment'}
PC_SHADOW_REGION = {'monkeyball': ((-80.0, 55.0, 300.0), (200.0, 130.0, 620.0))}
# (+ Seasonal Shrines' cave - owner, 2026-12-26: "entering the cave ... sunlight on the left wall even though its enclosed. Once im further
# in that light suddenly disappears"; tap 50978 at 398 -39 64: no caster there - the rock above is out of view, so it cast only once the game
# drew it. The PC has a shadow-only shell for the cave, one more placement of the scene's shadowcaster than the Vita: 100 % of 300 points on
# the cave's walls covered, the tapped one too, the PC clip's cave dark from its mouth (3382 s))
PC_SHADOW_MODELS['shinobi'] = {b'se_entityshadow_shadowcaster'}
PC_SHADOW_REGION['shinobi'] = ((300.0, -150.0, -200.0), (530.0, 70.0, 200.0))


def _pc_shadow_chunks(track):
    names = PC_SHADOW_MODELS.get(track)
    if not names:
        return []
    import lightbake
    try:
        pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                           vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    except (OSError, KeyError, ValueError, FileNotFoundError):
        return []
    place = lightbake.placements(pc)
    # (shadow-only models have an instance type of their own, 0x0768a066: name + matrix as the visible ones'; lightbake.placements does not read it)
    every = {}  # (all the placements of a model with several)
    for r in pc:
        if r.type == 0x0768a066 and len(r.payload) >= 0x140:
            nm = re.search(rb'([A-Za-z0-9_]+)\.model', bytes(r.payload))
            for q in pc if nm and nm.group(1) in names else ():
                if q.type == vc.MODEL_TYPE and q.name_hash in lightbake._hashes_in(r.payload, {q.name_hash}):
                    every.setdefault(q.name_hash, []).append(lightbake.matrix(r.payload))
                    place[q.name_hash] = every[q.name_hash]
    chunks, verts, idx = [], [], []
    for r in pc:
        if r.type != vc.MODEL_TYPE:
            continue
        nm = re.search(rb'([A-Za-z0-9_]+)\.model', bytes(r.payload[:4000]))
        if not nm or nm.group(1) not in names:
            continue
        v = _pcm.pc_to_vita(r)
        v = v[0] if isinstance(v, tuple) else v
        try:
            segs = lightbake.segments(v)
        except (KeyError, ValueError, struct.error, IndexError):
            continue
        for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs) in segs:
            pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
            if pe is None or pe[2] not in (4, 5):
                continue

            def pos(i):
                o = base + i * stride + pe[1]
                return struct.unpack_from('<3f', src, o) if pe[2] == 5 else tuple(lightbake._half(src, o + 2 * k) for k in range(3))
            for rows in place.get(r.name_hash) or [lightbake.IDENTITY]:
                vmap, tris = {}, set()
                for a, n in runs:
                    for t in range(first + a, first + a + n - 2, 3):
                        try:
                            ids = tuple(struct.unpack_from('<H', gpu, ioff + 2 * (t + k))[0] + basev for k in range(3))
                        except struct.error:
                            break
                        if max(ids) >= count or ids in tris:
                            continue
                        tris.add(ids)
                        reg = PC_SHADOW_REGION.get(track)
                        if reg is not None:
                            wp = [lightbake.transform(rows, pos(i)) for i in ids]
                            c = [sum(q[k] for q in wp) / 3.0 for k in range(3)]
                            if not all(reg[0][k] <= c[k] <= reg[1][k] for k in range(3)):
                                continue
                        if len(verts) + 3 > 65535:
                            chunks.append((verts, idx))
                            verts, idx, vmap = [], [], {}
                        for i in ids:
                            if i not in vmap:
                                vmap[i] = len(verts)
                                verts.append(lightbake.transform(rows, pos(i)))
                            idx.append(vmap[i])
    if idx:
        chunks.append((verts, idx))
    return chunks


# The PC's glass balls (owner, 2026-12-20, Casino Highway: "The pool balls seem flat too like theyre missing shading and highlights"): the
# lottery balls' PC material lotteryno_*_diff is simpleglassshadow_de (PC ps 01c2a340: ambient x albedo + cube(reflect(-V, N)) x
# max(1 - |N.V|, 1e-4)^gFresnelPower x gReflectionParams.x, the reflection x mix(1, shadow, gReflectionParams.y)); the mobile template of
# that name adds the albedo unlit and has no cube slot. Shipped for the run-time patch (gles_host [glassball]): the PC cube decoded
# (RGBA8, 6 faces, +X -X +Y -Y +Z -Z as the DDS), the balls' colour-texture keys and the material's constants.
# 'GCB2', u32 size, u32 n groups; per group: u32 n keys, f32 fresnel power, reflection strength, shadow mix, ambient, reflection gain,
# u32 keys[n]; then the cube's faces. (A group per PC material: its constants; ambient / gain the owner-approved trims.)
GLASSCUBE_DIR = 'data/hd/saartplus/glasscube/'
GLASS_BALLS = {'classic_a': {'cube': b'classica_envmap_diff', 'groups': [
    # the lottery balls (lotteryno_*_diff): ambient 0.55 / reflection x 2.5 - owner, 2026-12-20, "resolved" (PC 105305 contrast)
    {'keys': (0x0ff09c19, 0x7d2ab64e, 0x812f4f50, 0x814d4ff2), 'fresnel': -0.3, 'refl': 0.1, 'shadow_mix': 0.65, 'ambient': 0.55, 'gain': 2.5},
    # the track's gold (cagesinglecolour, simpleglassshadow_de too - owner, 2026-12-20: "All gold on the track has the same flat issue as temple
    # trouble"; taps 3357 / 3887 / 4725 / 5306 / 5369 / 5494: prog 567, colour key b754012f, flat 0.31 0.22 0): the PC material's constants
    # (ambient 0.75 - owner, same day: "make the gold a little darker so its less bright yellow")
    {'keys': (0xb754012f,), 'fresnel': -0.71, 'refl': 0.21, 'shadow_mix': -0.52, 'ambient': 0.75, 'gain': 1.0}]}}


# The cubes of the PC's metal statues (owner, 2026-12-22, Seasonal Shrines: "the statue in the lake is missing its metallic look"): for gles_host
# patch_statue_fs, the cube its materials reflect: city_ref2_diff, and templereflection_diff for the temple gold. 'SCB1', u32 n; per cube: u32
# size, u32 n keys, u32 colour-texture keys (none: every other statue texture), 6 RGBA8 faces.
STATUECUBE_DIR = 'data/hd/saartplus/statuecube/'
STATUE_CUBES = {'shinobi': ((b'city_ref2_diff.', None), (b'templereflection_diff.', b'templestructure_diff.')),
                'goldenaxe': ((b'city_ref2_diff.', None),)}  # (statues, giants, chains, snake, cave columns)


# The cells of a track its sun / moon never reaches (tools/moonshade.cpp), in shade at any distance (gl_shadows dark_cells): the real-time shadows fade
# in 240 - 320 units from the camera, so a cave was moonlit far away and dimmed as the kart came near (owner, 2026-12-23, Adder's Lair: "Cave might
# need shadow box fix"). From the PC scene's still geometry and the shadow-only hulls; what moves, breaks or comes and goes by lap casts nothing here.
# {track: direction to the light, the runtime's '[brsun] ... to sun'}
# The PC's animated screens (constcolour_advert_dddddd; owner, 2026-12-23, Graveyard Gig's concert TVs: "Theyre just a static image but the should have
# an animation"): six pictures - a turning swirl, passing hearts, three figures growing in and out, the title with its scanlines in alpha - on a 10 s
# loop, all from the screen's UV and the time. The phone's shader has one texture (it kept the swirl): the runtime draws the loop into a texture
# (gles_host advert_frame, the PC's 00000000_vs / 000027e0_ps) and gives it to the screens. 'ADV1', u32 key of the shipped swirl, 40 floats
# (gAdvertLengthTimeAspect .. gAnimParamsScanSplash), then six textures: u32 w, h, mips, DXT 1 / 3 / 5, bytes; data. {track: material}
ADVERTS_DIR = 'data/hd/saartplus/adverts/'
ADVERTS = {'houseofthedead': 0x8e9487de}


def track_advert_file(track):
    if track not in ADVERTS:
        return None
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    m = next(r for r in pc if r.type == vc.MATERIAL_TYPE and r.name_hash == ADVERTS[track])
    if b'constcolour_advert_dddddd.b0' not in bytes(m.payload):
        raise ValueError('advert %s: another shader' % track)
    c = struct.unpack_from('<40f', m.payload, 1616)
    if not (1 < c[0] < 100 and 1 < c[1] < 5 and all(c[i + 1] > c[i] >= 0 for i in (14, 22, 30, 38))):
        raise ValueError('advert %s: constants not where expected: %r' % (track, c))
    tex = {r.name_hash: r for r in pc if r.type == vc.TEXTURE_TYPE}
    out, key = b'', None
    offs = sorted(o for o, i in m.fixups if i >> 4 == vc.TEXTURE_TYPE and struct.unpack_from('<I', m.payload, o)[0] in tex)  # (not gShadowTexture)
    if len(offs) != 6:
        raise ValueError('advert %s: %d textures' % (track, len(offs)))
    for o in offs:
        d = bytes(tex[struct.unpack_from('<I', m.payload, o)[0]].gpu)
        h, w = struct.unpack_from('<2I', d, 12)
        mips, f = max(1, struct.unpack_from('<I', d, 28)[0]), {b'DXT1': 1, b'DXT3': 3, b'DXT5': 5}[d[84:88]]
        bs = 8 if f == 1 else 16
        n = sum(((max(w >> k, 1) + 3) // 4) * ((max(h >> k, 1) + 3) // 4) * bs for k in range(mips))
        if 128 + n > len(d):
            raise ValueError('advert %s: texture data short' % track)
        if key is None:  # (the first, gAlbedoTextureBgSpin, is the one the phone's material kept, as it is)
            key = texture_key(d[128:], w, h, ((w + 3) // 4) * ((h + 3) // 4) * bs)
        out += struct.pack('<5I', w, h, mips, f, n) + d[128:128 + n]
    return b'ADV1' + struct.pack('<I40f', key, *c) + out


DARKCELLS_DIR = 'data/hd/saartplus/darkcells/'
DARK_CELLS = {'goldenaxe': (-0.46, 0.39, -0.80)}
DARK_CELLS_FILL = set()  # (moonshade's fill)
DARK_CELLS_BOX = {}  # {track: the grid's min and max xyz, where scenery far out would make it too large}
DARK_CELLS_ONLY = {}  # {track: only the models whose name matches}
DARK_CELLS_SKIP = re.compile('shadow|sky|collision|particle|water|surface|volcano|glow|wisp|gate|boost|pickup|remove_lap|lap_0|trackdropout|snake|raptor|statue|'
                             'geyser|thief|giant|deathadder|drawbridge|pendulum|saw|flag|minebucket|cauldron|rockfall|lavajump|outerglass|medal|star|tnt|feature'
                             # (Graveyard Gig: the moon's own quad, the far land, what moves or breaks)
                             '|entity_root_moon|se_area_hotd|zombie|zobi|spider|hydra|guitarist|singer|drummer|bouncer|trapdoor|barrel_hazard|entity_main|tankglass|lightning|gravestone|grave_')


SHADOW_COPY = re.compile(rb'(?i)se_entityshadow_')


def track_darkcells_file(track, sun=None, cell=8, casters=False, air=False):
    sun = sun or DARK_CELLS.get(track)
    if not sun:
        return None
    import lightbake, subprocess, tempfile
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    place, tris, cast = lightbake.placements(pc), bytearray(), bytearray()
    # (casters: the PC's own shadow copies block the light, everything else only receives it - Dragon Canyon's cave model hangs over its start, which
    # the PC's empty copy of it leaves in the sun)
    own = casters and any(r.type == vc.MODEL_TYPE and len(r.gpu or b'') and SHADOW_COPY.search(bytes(r.payload[:4000])) for r in pc)
    for r in pc:
        if r.type != vc.MODEL_TYPE or r.name_hash not in place:
            continue
        nm = re.search(rb'([A-Za-z0-9_]+)\.model', bytes(r.payload[:4000]))
        nm = nm.group(1).decode().lower() if nm else ''
        copy = own and SHADOW_COPY.search(nm.encode())
        if copy and ('vegetation' in nm or not len(r.gpu or b'')):
            continue
        if not nm or (not copy and DARK_CELLS_SKIP.search(nm)) or (track in DARK_CELLS_ONLY and not DARK_CELLS_ONLY[track].search(nm)):
            continue
        v = _pcm.pc_to_vita(r)
        # (the track, its area and the bakes are drawn in world space; the placement search finds them stray matrices)
        world = re.search(r'bakeddefinition|_area_|root_track', nm)
        v = v[0] if isinstance(v, tuple) else v
        for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs), isz in zip(lightbake.segments(v), lightbake.index_sizes(v)):
            pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
            if pe is None or pe[2] not in (4, 5):
                continue
            for rows in [lightbake.IDENTITY] if world else place[r.name_hash]:
                pts, seen = {}, set()

                def at(i):
                    if i not in pts:
                        o = base + i * stride + pe[1]
                        q = struct.unpack_from('<3f', src, o) if pe[2] == 5 else tuple(lightbake._half(src, o + 2 * k) for k in range(3))
                        pts[i] = struct.pack('<3f', *lightbake.transform(rows, q))
                    return pts[i]
                for a, n in runs:
                    ix = struct.unpack_from('<%d%s' % (n, 'I' if isz == 4 else 'H'), gpu, ioff + isz * (first + a))
                    for t in zip(ix[0::3], ix[1::3], ix[2::3]):
                        if t not in seen and max(t) + basev < count:
                            seen.add(t)
                            out = cast if copy else tris
                            out += at(t[0] + basev) + at(t[1] + basev) + at(t[2] + basev)
    sc = track_shadowcasters_file(track)
    o = 8
    for _ in range(struct.unpack_from('<I', sc, 4)[0] if sc else 0):
        nv, ni = struct.unpack_from('<2I', sc, o)
        for i in struct.unpack_from('<%dH' % ni, sc, o + 8 + 12 * nv):
            (cast if own else tris).extend(sc[o + 8 + 12 * i:o + 20 + 12 * i])
        o += 8 + 12 * nv + 2 * ni + (2 if ni % 2 else 0)
    with tempfile.TemporaryDirectory() as d:
        exe, ti, to = (os.path.join(d, n) for n in ('moonshade', 'tris.bin', 'cells.bin'))
        subprocess.run(['clang++', '-std=c++17', '-O2', '-o', exe, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'moonshade.cpp')], check=True)
        open(ti, 'wb').write(cast + tris)
        env = dict(os.environ, **({'MOONSHADE_CASTERS': str(len(cast) // 36)} if own else {}), **({'MOONSHADE_AIR': '1'} if air else {}))
        print('dark cells %s:' % track, subprocess.run([exe, ti, to, str(cell)] + [str(x) for x in sun] + (['fill'] if track in DARK_CELLS_FILL else []) + [str(x) for x in DARK_CELLS_BOX.get(track, ())], check=True, env=env, capture_output=True, text=True).stdout.strip())
        return open(to, 'rb').read()


# SHADOWS OFF keeps the sun without its shadow maps: caves and tunnels were lit through the rock (owner, 2026-12-27: "light does spill into the cave
# with shadows off"). The cells the PC's shadow casters keep the sun from AND with a roof (any drawn scenery) over them, only for that setting
# (gl_shadows dark_cells; a track in DARK_CELLS uses those). Open air is tested too: Dragon Canyon's dolphin statues stand in the first tunnel's air, no
# baked surface near them, and kept a patch of sun. {track: directions to the light, the runtime's '[brsun] ... to sun' - dark in all of them}
SUNLESS_DIR = 'data/hd/saartplus/sunless/'
SUNLESS = {'panzerdragoon': ((0.40, 0.84, 0.37),), 'afterburner': ((0.76, 0.53, 0.38),), 'allstarfinale': ((-0.49, 0.87, -0.02),), 'billyhatcher': ((-0.54, 0.74, -0.40),),
           'classic_a': ((-0.29, 0.92, 0.26),), 'classic_b': ((-0.36, 0.83, -0.42),), 'classic_d': ((-0.36, 0.83, -0.42),), 'jetsetradio': ((0.54, 0.62, 0.57),),
           'monkeyball': ((-0.22, 0.93, -0.30),), 'outrun': ((0.49, 0.85, -0.22),), 'samba': ((-0.11, 0.85, 0.51),), 'seasidehill2': ((0.35, 0.76, 0.55),),
           'shinobi': ((-0.81, 0.58, -0.12), (0.63, 0.75, 0.21), (0.72, 0.40, 0.56)), 'skiesofarcadia': ((-0.57, 0.58, -0.58),), 'skysanctuary': ((-0.53, 0.69, 0.49),),
           'starlightcarnival': ((0.10, 0.90, 0.42),)}
# (the build's names: 'samba' is Samba Studios, the game's classic_d)
SUNLESS_ROAD = re.compile(r'root_track|_track$')
# the course's bounds from a recorded drive and its boost pads; a track not here: its road model
SUNLESS_BOX = {'panzerdragoon': (-527, -64, -578, 404, 33, 633), 'afterburner': (-82, -39, -2182, 339, 19, -400), 'allstarfinale': (-168, -446, -1439, 1579, 93, 218),
               'billyhatcher': (-580, -80, -360, 110, 110, 190), 'classic_a': (-146, -220, -488, 389, 70, 148), 'jetsetradio': (-649, -5, -493, 587, 116, 167),
               'outrun': (-396, -41, -1886, 685, 21, -405), 'classic_d': (-109, -15, -154, 723, 12, 536), 'seasidehill2': (-436, -135, -332, 376, 52, 349),
               'shinobi': (-367, -136, -606, 461, 141, 541), 'skysanctuary': (-764, -149, -508, 542, 88, 272), 'starlightcarnival': (-292, -790, -111, 1131, -146, 730),
               'monkeyball': (-74, -99, -392, 734, 581, 712)}


def sunless_grid(track):
    """(min xyz + max xyz, cell): the track's road and 64 units about it, in the smallest cells the runtime's texture takes."""
    import lightbake
    lo, hi = [1e9] * 3, [-1e9] * 3
    if track in SUNLESS_BOX:
        lo, hi = list(SUNLESS_BOX[track][:3]), list(SUNLESS_BOX[track][3:])
    for r in [] if track in SUNLESS_BOX else vc.read_scene(*(vita_pack.read_file(PC, 'levels/%s/%s.%s.spc' % (track, track, p)) for p in ('cpu', 'gpu'))):
        nm = re.search(rb'([A-Za-z0-9_]+)\.model', bytes(r.payload[:4000])) if r.type == vc.MODEL_TYPE and r.gpu else None
        if not nm or b'shadow' in nm.group(1).lower() or not SUNLESS_ROAD.search(nm.group(1).decode().lower()):
            continue
        v = _pcm.pc_to_vita(r)
        for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs) in lightbake.segments(v[0] if isinstance(v, tuple) else v):
            pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
            if pe is None or pe[2] not in (4, 5):
                continue
            for i in range(0, count, 5):
                o = base + i * stride + pe[1]
                q = struct.unpack_from('<3f', src, o) if pe[2] == 5 else [lightbake._half(src, o + 2 * k) for k in range(3)]
                for k in range(3):
                    lo[k], hi[k] = min(lo[k], q[k]), max(hi[k], q[k])
    if lo[0] > hi[0]:
        raise ValueError('sunless %s: no road model' % track)
    box = [int(x - 64) for x in lo] + [int(x + 64) for x in hi]
    for cell in (5, 6, 8, 10, 12, 16, 20, 24):
        nx, ny, nz = ((box[k + 3] - box[k]) // cell + 2 for k in range(3))
        if nx * ny * nz <= 2000000 and nx <= 500 and nz < 1000:
            return box, cell
    raise ValueError('sunless %s: grid too large %r' % (track, box))


def track_sunless_file(track):
    if track not in SUNLESS or track in DARK_CELLS:
        return None
    from concurrent.futures import ThreadPoolExecutor
    box, cell = sunless_grid(track)
    DARK_CELLS_FILL.add(track)
    DARK_CELLS_BOX[track] = box
    try:
        with ThreadPoolExecutor(2) as ex:
            got = list(ex.map(lambda d: track_darkcells_file(track, d[0], cell, d[1], True), [(d, True) for d in SUNLESS[track]] + [((0.02, 1.0, 0.01), False)]))
    finally:
        DARK_CELLS_FILL.discard(track)
        DARK_CELLS_BOX.pop(track)
    assert all(g[:32] == got[0][:32] and len(g) == len(got[0]) for g in got)
    bits = -1
    for g in got:
        bits &= int.from_bytes(g[32:], 'little')
    return got[0][:32] + bits.to_bytes(len(got[0]) - 32, 'little') if bits else None


def track_statuecube_file(track):
    g = STATUE_CUBES.get(track)
    if not g:
        return None
    tex = [r for r in vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
           if r.type == vc.TEXTURE_TYPE and r.gpu and r.gpu[:4] == b'DDS ']
    out = bytearray(b'SCB1' + struct.pack('<I', len(g)))
    for name, user in g:
        d = next(r.gpu for r in tex if name in bytes(r.payload))
        h, w = struct.unpack_from('<2I', d, 12)
        mips, four = max(1, struct.unpack_from('<I', d, 28)[0]), d[84:88]
        assert w == h and struct.unpack_from('<I', d, 112)[0] & 0x200, name
        if four in (b'DXT1', b'DXT5'):
            bs = 8 if four == b'DXT1' else 16
            size = lambda m: ((max(w >> m, 1) + 3) // 4) ** 2 * bs
            face = lambda b: vc.decode_dxt(b, w, h, 0x85 if four == b'DXT1' else 0x87)
        else:
            bits, mr, mg, mb = struct.unpack_from('<4I', d, 88)
            assert bits == 32 and mg == 0xff00, name
            size = lambda m: max(w >> m, 1) ** 2 * 4

            def face(b):
                b = bytearray(b)
                if mr == 0xff0000:
                    b[0::4], b[2::4] = b[2::4], b[0::4]
                return bytes(b)
        step = sum(size(m) for m in range(mips))
        keys = set()
        for r in tex if user else ():
            if user in bytes(r.payload):
                q = r.gpu
                ph, pw = struct.unpack_from('<2I', q, 12)
                pf = DDS_ENGINE[q[84:88]][0]
                keys.add(texture_key(q[128:], pw, ph, _level0(pf, pw, ph)))
        keys.discard(None)
        out += struct.pack('<2I', w, len(keys)) + struct.pack('<%dI' % len(keys), *sorted(keys))
        for f in range(6):
            out += face(d[128 + f * step:128 + f * step + size(0)])
    return bytes(out)


def track_glasscube_file(track):
    g = GLASS_BALLS.get(track)
    if not g:
        return None
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    r = next((x for x in pc if x.type == vc.TEXTURE_TYPE and x.gpu and g['cube'] + b'.' in bytes(x.payload)), None)
    if r is None:
        return None
    d = r.gpu
    h, w = struct.unpack_from('<2I', d, 12)
    mips = max(1, struct.unpack_from('<I', d, 28)[0])
    four = d[84:88]
    if four not in (b'DXT1', b'DXT5') or not (struct.unpack_from('<I', d, 112)[0] & 0x200) or w != h:
        return None
    bs = 8 if four == b'DXT1' else 16
    face_bytes = sum(((max(w >> m, 1) + 3) // 4) * ((max(h >> m, 1) + 3) // 4) * bs for m in range(mips))
    n0 = ((w + 3) // 4) * ((h + 3) // 4) * bs
    out = bytearray(b'GCB2' + struct.pack('<2I', w, len(g['groups'])))
    for gr in g['groups']:
        out += struct.pack('<I5f', len(gr['keys']), gr['fresnel'], gr['refl'], gr['shadow_mix'], gr['ambient'], gr['gain'])
        out += struct.pack('<%dI' % len(gr['keys']), *gr['keys'])
    for f in range(6):
        at = 128 + f * face_bytes
        out += vc.decode_dxt(d[at:at + n0], w, h, 0x85 if four == b'DXT1' else 0x87)
    return bytes(out)


# Galactic Parade's light bridges, the PC's way (owner, 2026-12-20: "Our makeshift bridge building was Vita era. We need to swap it out for the
# proper animation"): the PC lap models' trackshader (starlightroad_ddd, PC vs 021ca8a0 / ps 021cd720) - tiles shown within a box (gClipDistsTiles
# 12 57 45 along tangent x 0.1 / binormal / normal) and the radius of any of 10 racers (gRacerPosRadius, the material's default radius 80, a
# 35-unit dissolve ramp by gDissolveTexture), a x 5 glowing edge band. The mobile build has no such shader (fallback skystars_dddd); the run-time
# draws the lap models' bridge draws with its own program (gles_host bridge_begin). 'BRG1', u32 n models, model hashes, f32 clip[4], params[4],
# radius, then 3 textures (albedo, albedo B, dissolve): u32 w, h, RGBA8.
BRIDGE_DIR = 'data/hd/saartplus/bridge/'
PC_BRIDGES = {'starlightcarnival': {'models': (0x678dfea7, 0x0312b59b, 0x08eaeb11, 0x5a360c75, 0x2b2eacb5, 0x1f49a854, 0x2b8442eb, 0x3dcbe3ff),
                                    'textures': (b'lightroadcolournoise_diff', b'lightroadadd_diff', b'lightroadmononoise_diff'),
                                    'clip': (12.0, 57.0, 45.0, 4.0), 'params': (0.0, 35.0, 0.02, 5.0), 'radius': 80.0,
                                    # (+ the material's own colour multiplier, second texture transform and alpha reference - owner, same day: "the
                                    # texture is a static checker pattern rather than the more subtle look"; 8 racer slots at radius 80)
                                    'colour_mul': (0.25, 0.2, 0.5, 1.0), 'mtx2_u': (1.0, 0.0, 0.0, 0.0), 'mtx2_v': (0.0, 0.02, 0.0, 0.0),
                                    'alpha_ref': 0.03, 'racers': 8}}


def track_bridge_file(track):
    g = PC_BRIDGES.get(track)
    if not g:
        return None
    pc = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (track, track)), vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (track, track)))
    out = bytearray(b'BRG2' + struct.pack('<I', len(g['models'])) + struct.pack('<%dI' % len(g['models']), *g['models']))
    out += struct.pack('<9f', *g['clip'], *g['params'], g['radius'])
    out += struct.pack('<14f', *g['colour_mul'], *g['mtx2_u'], *g['mtx2_v'], g['alpha_ref'], float(g['racers']))
    for name in g['textures']:
        r = next((x for x in pc if x.type == vc.TEXTURE_TYPE and x.gpu and x.gpu[:4] == b'DDS ' and name + b'.' in bytes(x.payload)), None)
        if r is None:
            return None
        d = r.gpu
        h, w = struct.unpack_from('<2I', d, 12)
        four = d[84:88]
        if four not in (b'DXT1', b'DXT5'):
            return None
        n0 = ((w + 3) // 4) * ((h + 3) // 4) * (8 if four == b'DXT1' else 16)
        out += struct.pack('<2I', w, h) + vc.decode_dxt(d[128:128 + n0], w, h, 0x85 if four == b'DXT1' else 0x87)
    return bytes(out)


def tuning_files(track):
    """{zip name: data} of a track's tuning files, from the cache when its key is unchanged."""
    import pickle
    os.makedirs(TUNE_CACHE, exist_ok=True)
    key = _tune_key(track)
    cp = os.path.join(TUNE_CACHE, track + '.pkl')
    try:
        k, files = pickle.load(open(cp, 'rb'))
        if k == key or (ONLY_TRACK and track != ONLY_TRACK):  # (a one-track build: the other tracks' as they are, track_cache_path)
            return files, True
    except (OSError, EOFError, pickle.UnpicklingError, ValueError):
        pass
    # the lightmaps as the Vita has them: a track converted earlier in this process leaves its light-bake patches registered, and its sunlight
    # then came out 1 % off (Sky Sanctuary, --only build of 2026-12-21, against the full build)
    vc.LIGHTMAP_PATCHES.clear()
    folder = (TRACK_REPLACES.get(track, (track,))[0] if track in TRACK_REPLACES else TRACK_RENAMES.get(track, track)).lower()
    files = {}
    if RUNTIME_LIGHT_TRACKS is None or track in RUNTIME_LIGHT_TRACKS:
        ld = track_light_file(track)
        if ld and struct.unpack_from('<I', ld, 4)[0]:
            files[LIGHTS_DIR + folder + '.bin'] = ld
    if TONEMAP_TRACKS is None or track in TONEMAP_TRACKS:
        td = track_tonemap_file(track)
        if td:
            files[TONEMAP_DIR + folder + '.bin'] = td
    for d, fn in ((GRADING_DIR, track_grading_file), (ENVCUBE_DIR, track_envcube_file), (SUNLIT_DIR, track_sunlit_file), (PCWATER_DIR, track_pcwater_file),
                  (NORMALS_DIR, track_normals_file), (DECALS_DIR, track_decals_file), (FOLIAGE_DIR, track_foliage_file),
                  (OVERRIDES_DIR, track_overrides_file), (TONE_DIR, track_tone_file), (SWITCH_DIR, track_switch_file),
                  (FLOORLIGHT_DIR, track_floorlights_file), (SHADOWCASTER_DIR, track_shadowcasters_file),
                  (GLASSCUBE_DIR, track_glasscube_file), (STATUECUBE_DIR, track_statuecube_file), (DARKCELLS_DIR, track_darkcells_file), (SUNLESS_DIR, track_sunless_file), (ADVERTS_DIR, track_advert_file), (BRIDGE_DIR, track_bridge_file), (PCREFL_DIR, track_pcrefl_file)):
        data = fn(track)
        if data:
            files[d + folder + '.bin'] = data
    if track in RUNTIME_LIGHT_DEDUPE:  # deduped run-time lights need the PC lamps to light the surfaces instead
        sd = files.get(SUNLIT_DIR + folder + '.bin', b'')
        if len(sd) < 44 or struct.unpack_from('<I', sd, 4)[0] != 1 or not struct.unpack_from('<I', sd, 40)[0]:
            raise ValueError('RUNTIME_LIGHT_DEDUPE %s: no full-sun PC lamps - its surfaces would lose their run-time lights' % track)
    with open(cp + '.tmp', 'wb') as f:
        pickle.dump((key, files), f)
    os.replace(cp + '.tmp', cp)
    return files, False


def _tuning_worker(track):
    import time
    t0 = time.time()
    return track, tuning_files(track)[1], time.time() - t0


def prepare_tuning(tracks):
    """The tracks' tuning files whose cache entry is out of date, made by forked workers (each writes its entry; tuning_files then reads
    them in order): one after the other they took 150 s after every converter change (2026-12-21)."""
    import multiprocessing
    import pickle

    def current(t):
        try:
            k = pickle.load(open(os.path.join(TUNE_CACHE, t + '.pkl'), 'rb'))[0]
        except (OSError, EOFError, pickle.UnpicklingError, ValueError):
            return False
        return k == _tune_key(t) or bool(ONLY_TRACK and t != ONLY_TRACK)
    missing = [t for t in tracks if not current(t)]
    if len(missing) < 2:
        return
    with multiprocessing.get_context('fork').Pool(min(TRACK_JOBS, len(missing)), maxtasksperchild=4) as pool:
        for track, _hit, dt in pool.imap_unordered(_tuning_worker, missing):
            print('  %s tuning files in %.0f s (worker)' % (track, dt), flush=True)


# Ramp jumps (owner, 2026-11-28: "the issue is the angle. it tilts your kart down and the camera follows"): in the air the game
# turns the kart's nose along its velocity (cars.xml InAir m_bOrientateFwdWithVelocity 1 - the same on mobile and the Vita),
# so past a jump's apex the kart noses down and the chase camera follows. Off: the kart keeps its pitch and the air
# stabiliser levels it to the surface below (m_bOrientateUpWithSurface stays 1). Mobile's own files, that one value changed.
CARS_XML_PATCH = {b'<m_bOrientateFwdWithVelocity>1</m_bOrientateFwdWithVelocity>': b'<m_bOrientateFwdWithVelocity>0</m_bOrientateFwdWithVelocity>'}


def write_gamedata_patches(z_out):
    import layout_learn
    z = layout_learn.obb()
    for name in ('data/common/data/Gamedata/cars.xml', 'data/common/data/Gamedata/cars1.xml'):
        d = z.read(name)
        for a, b in CARS_XML_PATCH.items():
            if d.count(a) != 1:
                raise SystemExit('%s: %r found %d times (expected 1)' % (name, a, d.count(a)))
            d = d.replace(a, b)
        z_out.writestr(name, d)
        print('gamedata patch:', name.split('/')[-1], 'm_bOrientateFwdWithVelocity 0')


# The track's GI volume (SeStarlightGIVolumeInstanceNode, 0x08178833) for the run-time lighting (owner, 2026-12-03: "take extensive
# time to look into the way pc lights the track ... Verify there isnt pieces missing from the pc version"): the PC's track shaders
# take one light (gLight) and gLightAmbient per draw and nothing else - no lamp arrays, no probes, no lightmaps; the room-to-room
# light is this volume, which the scene converter drops (MOBILE_ABSENT_TYPES: no mobile track draws with it; Android's SeGIManager
# has GetShForWorldPosition, uncalled). Burning Rangers' (identical on PC and Vita): 33 x 8 x 33 points every 32 units from
# (-512, -64, -512), 3 x float4 each (the lighting.dat basis: per channel dot((n, 1), row)) - e.g. the corridor 0.10 0.06 0.04,
# the bright room 0.40 0.72 0.82, the dolphin room 0.02 0.04 0.05, where the port lit every room with 0.22 0.36 0.53.
# data/hd/saartplus/gi/<folder>.bin: 'GIV1', min xyz, cell (f32), nx ny nz (u32), then nx x ny x nz samples of 12 f32 in the
# engine's order (index (iy x nz + iz) x nx + ix). gles_host gi_* reads it.
# Tracks whose GI volume has never-baked (zero) points, filled in the open air from the volume's open-air sample (gi_file): the PC shadow-only
# models that roof the indoor parts (+ the scene's closed shadow-only boxes)
GI_FILL_OPEN_AIR = {}  # (Samba's open-air fill undone 2026-12-19 - owner: "undo it all"; was {'samba': [kong, scifi shadow models]})
GI_TRACKS = {'burningrangers', 'panzerdragoon', 'seasidehill2', 'afterburner', 'classic_b'}  # (+ AfterBurner 2026-12-16)


# Samba Studios - the PC environment (owner, 2026-12-17: "Shibuya downtown is now complete. Set Samba Studios as the test track and begin PC
# environment"; analysis/samba_model_survey.txt). The Vita 'samba' files (SAART+ classic_d row; the runtime folder name is classic_d).
# PC sun 6.0 (1 0.906 0.620), its GI volume, tone key 0.4 / range 0.1 - 2.5, a LensFlare_samba. Pre-PC stopgaps retired here: TRACK_TONE's
# 1.6 brightness / 1.1 saturation, SH_FLOOR / SH_UP / SH_CALM, AMBIENT_OPENNESS (the sky by the Vita bake's openness), BAKE_LOCAL_LIGHT.
GI_TRACKS.add('samba')
PC_SUN_COLOUR.add('samba')
PC_SKY_GI.add('samba')
FOLIAGE_PC_KEYS.add('samba')
PC_SPEC_MAP_TRACKS.add('samba')
TONEMAP_PC_KEY.add('samba')
FLARE_TRACKS.add('samba')
PC_PVS_TRACKS.add('samba')
TRACK_TONE['samba'] = (None, None, -2.0, None)  # (the PC's lamps x 2 - owner, 2026-12-18: "Lamps need to be raised across the board"; was x 1, as the other PC environments)
BAKE_LOCAL_LIGHT.pop('samba', None)
SH_FLOOR.pop('samba', None)
SH_UP.pop('samba', None)
SH_CALM.pop('samba', None)
AMBIENT_OPENNESS.pop('samba', None)
# (2026-12-17, first Samba run - owner: "Lots of characters missing, for example, the two wrestlers at the entrance. The monkey animatronics
# are missing heads and some other parts", "textures that were stretched across the entire screen", and the sky dark (tap 1604: the PC's
# se_sky_samba, gColourMul 1, a lit stand-in - 0.03): the animated models (their own skeletons - the PC mesh on the Vita _lod skeleton
# breaks) and the sky kept as the Vita's; the bakes, the static set roots and Ristar stay the PC's)
# (not as the Vita's: owner, "stop reverting to vita as a solution" - the PC rigs below (PC_RIG_SWAP), the PC sky drawn as the PC's
# (track_pc_shine / pc_track_models: its colour multiplier uncapped in display terms, its float texture through the HDR sky path))
# its bakes (track, area, environment, kong, scifi) as the PC's, Ristar and the wrestler, and the full-detail twins of the Vita's _lod copies
# (performers, the pirate / cowboy houses ...; not the item capsules) - 68 models
TRACK_PC_MODELS['samba'] = [  # (filtered below: SAMBA_PC_KEEP_VITA)
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_samba_scenes_samba_track.mb_se_entity_root_track.model', b'se_entity_bakeddefinition_assets_default_levels_samba_scenes_samba_track.mb_se_entity_root_track.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_samba_scenes_samba_area.mb_se_area_samba.model', b'samba_area.mb:se_area_samba.model'),
    (b'environment:se_entity_afterburn_bakeddefinition_environment.model', b'environment:se_entity_bakeddefinition_environment.model'),
    (b'kong:se_entity_afterburn_bakeddefinition_kong.model', b'kong:se_entity_bakeddefinition_kong.model'),
    (b'scifi:se_entity_afterburn_bakeddefinition_scifi.model', b'se_entity_bakeddefinition_scifi.model'),
    b'se_entity_ristarmeshes.model',
    b'se_entity_root_wrestler|se_animator_wrestler|se_entity_wrestlermesh.model',
    (b'se_entity_root_airlock_lod3|se_animator_airlock|se_entity_airlock.model', b'se_entity_root_airlock|se_animator_airlock|se_entity_airlock.model'),
    (b'se_entity_root_alieninvader_lod2|se_animator_alieninvader|se_entity_alieninvader.model', b'se_entity_root_alieninvader|se_animator_alieninvader|se_entity_alieninvader.model'),
    (b'se_entity_root_astronaut_lod1|se_animator_astronaut|se_entity_mesh.model', b'se_entity_root_astronaut|se_animator_astronaut|se_entity_mesh.model'),
    (b'se_entity_root_bandleprechaun_lod2|se_animator_bandleprechaun|se_entity_bandleprechaun.model', b'se_entity_root_bandleprechaun|se_animator_bandleprechaun|se_entity_bandleprechaun.model'),
    (b'se_entity_root_bandstudiobluefatty_lod2|se_animator_bandstudiobluefatty|se_entity_bandstudiobluefatty.model', b'se_entity_root_bandstudiobluefatty|se_animator_bandstudiobluefatty|se_entity_bandstudiobluefatty.model'),
    (b'se_entity_root_bandstudioelvis_lod2|se_animator_bandstudioelvis|se_entity_bandstudioelvis.model', b'se_entity_root_bandstudioelvis|se_animator_bandstudioelvis|se_entity_bandstudioelvis.model'),
    (b'se_entity_root_bandgenie_lod2|se_animator_bandgenie|se_entity_bandgenie.model', b'se_entity_root_bandgenie|se_animator_bandgenie|se_entity_bandgenie.model'),
    (b'se_entity_root_bingo1_lod1|se_animator_bingo|se_entity_bingo.model', b'se_entity_root_bingo1|se_animator_bingo|se_entity_bingo.model'),
    (b'se_entity_root_bluefattypirate_lod2|se_animator_bluefattypirate|se_entity_bandstudiobluefatty.model', b'se_entity_root_bluefattypirate|se_animator_bluefattypirate|se_entity_bandstudiobluefatty.model'),
    (b'se_entity_root_bongo_lod1|se_animator_bongo|se_entity_bongo.model', b'se_entity_root_bongo|se_animator_bongo|se_entity_bongo.model'),
    (b'se_entity_root_cactusman_lod2|se_animator_cactusman|se_entity_catusman.model', b'se_entity_root_cactusman|se_animator_cactusman|se_entity_catusman.model'),
    (b'se_entity_root_cactuswoman_lod2|se_animator_cactuswoman|se_entity_cactuswoman.model', b'se_entity_root_cactuswoman|se_animator_cactuswoman|se_entity_cactuswoman.model'),
    (b'se_entity_root_camera_lod3|se_animator_camera|se_entity_camera.model', b'se_entity_root_camera|se_animator_camera|se_entity_camera.model'),
    (b'se_entity_root_camerarig_lod3|se_animator_camerarig|se_entity_camerarig.model', b'se_entity_root_camerarig|se_animator_camerarig|se_entity_camerarig.model'),
    (b'se_entity_root_chamba_lod2|se_animator_chamba|se_entity_chamba.model', b'se_entity_root_chamba|se_animator_chamba|se_entity_chamba.model'),
    (b'se_entity_root_cosmonaut_cosmonaut_lod1|se_animator_cosmonaut|se_entity_mesh.model', b'se_entity_root_cosmonaut_cosmonaut|se_animator_cosmonaut|se_entity_mesh.model'),
    (b'se_entity_root_cowboyhouse_a_lod3|se_animator_cowboyhouse_a|se_entity_cowboyhouse_a.model', b'se_entity_root_cowboyhouse_a|se_animator_cowboyhouse_a|se_entity_cowboyhouse_a.model'),
    (b'se_entity_root_cowboyhouse_b_lod3|se_animator_cowboyhouse_b|se_entity_cowboyhouse_b.model', b'se_entity_root_cowboyhouse_b|se_animator_cowboyhouse_b|se_entity_cowboyhouse_b.model'),
    (b'se_entity_root_cowboyhouse_c_lod3|se_animator_cowboyhouse_c|se_entity_cowboyhouse_c.model', b'se_entity_root_cowboyhouse_c|se_animator_cowboyhouse_c|se_entity_cowboyhouse_c.model'),
    (b'se_entity_root_cowboyhouse_d_lod4|se_animator_cowboyhouse_d|se_entity_cowboyhouse_d.model', b'se_entity_root_cowboyhouse_d|se_animator_cowboyhouse_d|se_entity_cowboyhouse_d.model'),
    (b'se_entity_root_cowboyhouse_e_lod4|se_animator_cowboyhouse_e|se_entity_cowboyhouse_e.model', b'se_entity_root_cowboyhouse_e|se_animator_cowboyhouse_e|se_entity_cowboyhouse_e.model'),
    (b'se_entity_root_cowboyshouse_f_lod4|se_animator_cowboyshouse_f|se_entity_cowboyshouse_f.model', b'se_entity_root_cowboyshouse_f|se_animator_cowboyshouse_f|se_entity_cowboyshouse_f.model'),
    (b'se_entity_root_cowboyhouse_g_lod4|se_animator_cowboyhouse_g|se_entity_cowboyhouse_g.model', b'se_entity_root_cowboyhouse_g|se_animator_cowboyhouse_g|se_entity_cowboyhouse_g.model'),
    (b'se_entity_root_cowboyhouse_h_lod4|se_animator_cowboyhouse_h|se_entity_cowboyhouse_h.model', b'se_entity_root_cowboyhouse_h|se_animator_cowboyhouse_h|se_entity_cowboyhouse_h.model'),
    (b'se_entity_root_cowboyhouse_variant_a_lod3|se_animator_cowboyhouse_variant_a|cowboyhouse_variant_a_rotate_front|cowboyhouse_variant_a_rotate_back|cowboyhouse_variant_a|se_entity_cowboyhouse_variant_a.model', b'se_entity_root_cowboyhouse_variant_a|se_animator_cowboyhouse_variant_a|cowboyhouse_variant_a_rotate_front|cowboyhouse_variant_a_rotate_back|cowboyhouse_variant_a|se_entity_cowboyhouse_variant_a.model'),
    (b'se_entity_root_cowboyhousevariant_b_lod3|se_animator_cowboyhousevariant_b|cowboyhousevariant_b_scale|se_entity_cowboyhousevariant_b.model', b'se_entity_root_cowboyhousevariant_b|se_animator_cowboyhousevariant_b|cowboyhousevariant_b_scale|se_entity_cowboyhousevariant_b.model'),
    (b'se_entity_root_cowboyhousevariant_c_lod4|se_animator_cowboyhousevariant_c|cowboyhousevariant_c|se_entity_cowboyhousevariant_c.model', b'se_entity_root_cowboyhousevariant_c|se_animator_cowboyhousevariant_c|cowboyhousevariant_c|se_entity_cowboyhousevariant_c.model'),
    (b'se_entity_root_cowboyhousevariant_d_lod4|se_animator_cowboyhousevariant_d|se_entity_cowboyhousevariant_d.model', b'se_entity_root_cowboyhousevariant_d|se_animator_cowboyhousevariant_d|se_entity_cowboyhousevariant_d.model'),
    (b'se_entity_root_cowboyhousevariant_g_lod3|se_animator_cowboyhousevariant_g|cowboyhousevariant_g|se_entity_root_cowboyhousevariant_g.model', b'se_entity_root_cowboyhousevariant_g|se_animator_cowboyhousevariant_g|cowboyhousevariant_g|se_entity_root_cowboyhousevariant_g.model'),
    (b'se_entity_root_cowboyhousevariant_h_lod4|se_animator_cowboyhousevariant_h|se_entity_cowboyhousevariant_h.model', b'se_entity_root_cowboyhousevariant_h|se_animator_cowboyhousevariant_h|se_entity_cowboyhousevariant_h.model'),
    (b'se_entity_root_dino_lod1|se_animator_dino|se_entity_dino.model', b'se_entity_root_dino|se_animator_dino|se_entity_dino.model'),
    (b'se_entity_root_dino_lod1|se_animator_dino|se_entity_dino|se_entity_dino_arm.model', b'se_entity_root_dino|se_animator_dino|se_entity_dino|se_entity_dino_arm.model'),
    (b'se_entity_root_guitarman_lod2|se_animator_guitarman|se_entity_guitarman.model', b'se_entity_root_guitarman|se_animator_guitarman|se_entity_guitarman.model'),
    (b'se_entity_root_jump_lod2.model', b'se_entity_root_jump.model'),
    (b'se_entity_root_kong_a_lod4.model', b'se_entity_root_kong_a.model'),
    (b'se_entity_root_kong_a_lod4|se_animator_kong_a|se_entity_arm.model', b'se_entity_root_kong_a|se_animator_kong_a|se_entity_arm.model'),
    (b'se_entity_root_kong_a_lod4|se_animator_kong_a|se_entity_head.model', b'se_entity_root_kong_a|se_animator_kong_a|se_entity_head.model'),
    (b'se_entity_root_kong_b_lod2.model', b'se_entity_root_kong_b.model'),
    (b'se_entity_root_kong_b_lod2|se_animator_kong_b|se_entity_head.model', b'se_entity_root_kong_b|se_animator_kong_b|se_entity_head.model'),
    (b'se_entity_root_kong_b_lod2|se_animator_kong_b|se_entity_leftarm.model', b'se_entity_root_kong_b|se_animator_kong_b|se_entity_leftarm.model'),
    (b'se_entity_root_kong_b_lod2|se_animator_kong_b|se_entity_rightarm.model', b'se_entity_root_kong_b|se_animator_kong_b|se_entity_rightarm.model'),
    (b'se_entity_root_kong_c_lod2.model', b'se_entity_root_kong_c.model'),
    (b'se_entity_root_kong_c_lod2|se_animator_kong_c|se_entity_arm.model', b'se_entity_root_kong_c|se_animator_kong_c|se_entity_arm.model'),
    (b'se_entity_root_kong_c_lod2|se_animator_kong_c|se_entity_head.model', b'se_entity_root_kong_c|se_animator_kong_c|se_entity_head.model'),
    (b'se_entity_root_lynda_lod2|se_animator_lynda|se_entity_lynda.model', b'se_entity_root_lynda|se_animator_lynda|se_entity_lynda.model'),
    (b'se_entity_root_mecha_lod2|se_animator_mecha|se_entity_mecha.model', b'se_entity_root_mecha|se_animator_mecha|se_entity_mecha.model'),
    (b'se_entity_root_mechabingo_lod2|se_animator_mechabingo|se_entity_mechabingo.model', b'se_entity_root_mechabingo|se_animator_mechabingo|se_entity_mechabingo.model'),
    (b'se_entity_root_mechabongo_lod2|se_animator_mechabongo|se_entity_mechabongo.model', b'se_entity_root_mechabongo|se_animator_mechabongo|se_entity_mechabongo.model'),
    (b'se_entity_root_piratehouse_b_lod4|se_animator_piratehouse_b|se_entity_piratehouse_b.model', b'se_entity_root_piratehouse_b|se_animator_piratehouse_b|se_entity_piratehouse_b.model'),
    (b'se_entity_root_piratehouse_c_lod4|se_animator_piratehouse_c|se_entity_piratehouse_c.model', b'se_entity_root_piratehouse_c|se_animator_piratehouse_c|se_entity_piratehouse_c.model'),
    (b'se_entity_root_piratehouse_d_lod4|se_animator_piratehouse_d|se_entity_piratehouse_d.model', b'se_entity_root_piratehouse_d|se_animator_piratehouse_d|se_entity_piratehouse_d.model'),
    (b'se_entity_root_piratejump_lod3.model', b'se_entity_root_piratejump.model'),
    (b'se_sky_samba_lod2.model', b'se_sky_samba.model'),
    (b'se_entity_root_speaker_c_lod2|se_animator_speaker_c|se_entity_speaker_c.model', b'se_entity_root_speaker_c|se_animator_speaker_c|se_entity_speaker_c.model'),
    (b'se_entity_root_speaker_d_lod2|se_animator_speaker_d|se_entity_speaker_d.model', b'se_entity_root_speaker_d|se_animator_speaker_d|se_entity_speaker_d.model'),
    (b'se_entity_root_sun_lod2|se_animator_sun|se_entity_sun.model', b'se_entity_root_sun|se_animator_sun|se_entity_sun.model'),
    (b'se_entity_root_wamba_lod2|se_animator_wamba|se_entity_wamba.model', b'se_entity_root_wamba|se_animator_wamba|se_entity_wamba.model'),
    (b'se_entity_root_bannerflags_anim_lod1|se_animator_group2|se_entity_rope.model', b'se_entity_root_bannerflags_anim|se_animator_group2|se_entity_rope.model'),
    (b'se_entity_root_bannerflags_anim_lod2|se_animator_group2|se_entity_rope.model', b'se_entity_root_bannerflags_anim|se_animator_group2|se_entity_rope.model'),
    (b'se_entity_root_wrestlerbluehelme_lod2|se_animator_wrestlerbluehelme|se_entity_wrestlerbluehelmet.model', b'se_entity_root_wrestlerbluehelme|se_animator_wrestlerbluehelme|se_entity_wrestlerbluehelmet.model'),
    (b'se_entity_root_wrestlerorangehelmet_lod2|se_animator_wrestlerorangehelmet|se_entity_wrestlerorangehelmet.model', b'se_entity_root_wrestlerorangehelmet|se_animator_wrestlerorangehelmet|se_entity_wrestlerorangehelmet.model'),
]
# (the animated ones with their PC rigs - owner, 2026-12-17: "stop reverting to vita as a solution": pc_rig_swap gives each the PC's skeleton and
# animations under the Vita's hashes, so the PC mesh's bones exist; the model names as both scenes hold them, past the Vita's _lod root)
# The pirate and wild west areas (owner, 2026-12-18: "go ahead with the area swap" - the canal's flashing textures, the ships' low-poly sails):
# the PC draws them as its bakes (se_entity_bakeddefinition_pirate / _wildwest - its ships with swaying sails, deck boards, fences, poles,
# cacti ... as baked instances); the Vita as its own area models plus those props one by one. The bakes in place of the Vita's area models
# (both world space: the pirate area's instance the identity, the wild west an area node); the Vita props the bakes hold are not drawn
# (runtime overrides.cpp kSambaBakedProps - no PC instance of any of them, every texture in the PC's bakes; 22 models)
TRACK_PC_MODELS['samba'] += [(b'pirate_area.mb:se_entity_root_pirate_area_lod2_vita.model', b'pirate:se_entity_bakeddefinition_pirate.model'),
                             (b'wildwest_area.mb:se_area_wildwest_lod2_vita.model', b'S3wildwest:se_entity_bakeddefinition_wildwest.model')]
PC_RIG_SWAP['samba'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in TRACK_PC_MODELS['samba']
                               if b'se_animator' in (n[0] if isinstance(n, tuple) else n)})


# Temple Trouble - the PC environment (owner, 2026-12-19: "Set temple trouble as the test track and begin PC Environment. Make sure to use
# knowledge from all previous pc environment work"; analysis/templetrouble_model_survey.txt). PC sun 5.0 (1 0.918 0.671), its GI volume,
# LensFlare_monkeyball (9 elements; a sunny track), the PC tone key, auto exposure, spec maps, PC PVS + animator groups, lamps x 1.
# Models: its area bakes (track, area, top / bottom pyramid, start-finish statues x 2, colonnade roof, the tunnel) and the environment
# bake as the PC's (the Vita's afterburn_ copies), the crow's nests, and the props the PC has larger (statues and their break-off pieces,
# the toucan, the statue obstacle, the monkey balls, Ristar, the red arrows); not the item capsules, boost pads, gate or sky (as Samba).
# Animated ones keep their own skeletons through PC_RIG_SWAP (as Samba). No Vita-era lighting stopgaps keyed to it (TRACK_TONE /
# BAKE_LOCAL_LIGHT / SH_* none); the PC vegetation bake and its pixel cull (2026-11-30, a visibility fix) stay.
TRACK_PC_MODELS['monkeyball'] = TRACK_PC_MODELS.get('monkeyball', []) + [
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_a.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff1.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff2.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff3.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff4.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff5.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff6.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff7breakoff.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff7breakoff1.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff8.model',
    b'high_poly_split|se_entity_root_largemonkeystatues_a1_largemonkeystatues_abreakoff9.model',
    b'monkeyball_02|se_locator_root_02|se_locator_centre_02|se_entity_ball_02.model',
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_bottompyramid_area.mb_se_area_root_bottompyramid.model_07.35.30.3580.03.11.2011.3135505773_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_bottompyramid_area.mb_se_area_root_bottompyramid.model_07.35.30.3580.03.11.2011.3135505773_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_colonnaderoof_area.mb_se_area_root_colonnaderoof.model_03.07.11.4390.04.11.2011.3963553829_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_colonnaderoof_area.mb_se_area_root_colonnaderoof.model_03.07.11.4390.04.11.2011.3963553829_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_monkeyball_area.mb_se_area_monkeyball.model_15.41.53.2070.19.07.2011.2169102517_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_monkeyball_area.mb_se_area_monkeyball.model_15.41.53.2070.19.07.2011.2169102517_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_monkeyball_track.mb_se_entity_root_track.model_06.12.46.9920.14.11.2011.2962029377_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_monkeyball_track.mb_se_entity_root_track.model_06.12.46.9920.14.11.2011.2962029377_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_startfinishstatues_area.mb_se_area_root_startfinishstatues.model_07.34.24.6080.03.11.2011.2910605156_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_startfinishstatues_area.mb_se_area_root_startfinishstatues.model_07.34.24.6080.03.11.2011.2910605156_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_startfinishstatues_area.mb_se_area_root_startfinishstatues.model_07.42.53.5210.08.12.2011.2353052488_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_startfinishstatues_area.mb_se_area_root_startfinishstatues.model_07.42.53.5210.08.12.2011.2353052488_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_thetunnel_area.mb_se_area_root_thetunnel.model_08.13.25.4410.04.11.2011.2388158274_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_thetunnel_area.mb_se_area_root_thetunnel.model_08.13.25.4410.04.11.2011.2388158274_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_monkeyball_scenes_toppyramid_area.mb_se_area_root_toppyramid.model_03.08.14.6690.04.11.2011.4179828462_.model', b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_toppyramid_area.mb_se_area_root_toppyramid.model_03.08.14.6690.04.11.2011.4179828462_.model'),
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_crowsnest_a_entity.mb_se_entity_root_crowsnest.model_21.09.41.6940.08.02.2012.1337579362_.model',
    b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_crowsnest_a_entity.mb_se_entity_root_crowsnest.model_21.10.43.2460.08.02.2012.1457503702_.model',
    b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_crowsnest_a_entity.mb_se_entity_root_crowsnest.model_21.12.37.3790.08.02.2012.1679874552_.model',
    b'se_entity_bakeddefinition_assets_default_levels_monkeyball_scenes_crowsnest_a_entity.mb_se_entity_root_crowsnest.model_21.34.40.4490.08.02.2012.4257590322_.model',
    b'se_entity_island.model',
    b'se_entity_monkeyball_01|se_animator_monkeyball_01|se_locator_root_01|se_locator_centre_01|se_entity_ball_01.model',
    b'se_entity_monkeyball_01|se_animator_monkeyball_01|se_locator_root_07|se_locator_centre_07|se_entity_ball_07.model',
    b'se_entity_monkeyball_02|se_animator_monkeyball_02_|se_locator_root_02|se_locator_centre_02|se_entity_ball_02.model',
    b'se_entity_monkeyball_02|se_animator_monkeyball_02|se_locator_root_02|se_locator_centre_02|se_entity_ball_02.model',
    b'se_entity_monkeyball_03|se_animator_monkeyball_02|se_locator_root_02|se_locator_centre_02|se_entity_ball_02.model',
    b'se_entity_monkeyball_03|se_animator_monkeyball_03|se_locator_root_03|se_locator_centre_03|se_entity_ball_03.model',
    b'se_entity_monkeyball_04|se_animator_monkeyball_04|se_locator_root_04|se_locator_centre_04|se_entity_ball_04.model',
    b'se_entity_monkeyball_05|se_animator_monkeyball_05|se_locator_root_05|se_locator_centre_05|se_entity_ball_05.model',
    b'se_entity_monkeyball_06|se_animator_monkeyball_06|se_locator_root_06|se_locator_centre_06|se_entity_ball_06.model',
    b'se_entity_monkeyball_08|se_animator_monkeyball_08|se_locator_root_08|se_locator_centre_08|se_entity_ball_08.model',
    b'se_entity_monkeyball_09|se_animator_monkeyball_09|se_locator_root_09|se_locator_centre_09|se_entity_ball_09.model',
    b'se_entity_monkeyball_10|se_animator_monkeyball_10|se_locator_root_10|se_locator_centre_10|se_entity_ball_10.model',
    b'se_entity_monkeyball_11|se_animator_monkeyball_11|se_locator_root_11|se_locator_centre_11|se_entity_ball_11.model',
    b'se_entity_monkeyball_12|se_animator_monkeyball_12|se_locator_root_12|se_locator_centre_12|se_entity_ball_12.model',
    b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
    (b'se_entity_root_monkeyball_02_lod2|se_animator_monkeyball_02|se_entity_monkeyball.model', b'se_entity_root_monkeyball_02|se_animator_monkeyball_02|se_entity_monkeyball.model'),
    b'se_entity_root_redarrowleft.model',
    b'se_entity_root_redarrowright.model',
    (b'se_entity_root_statueobstcle_a_lod2|se_animator_statueobstcle_a|se_entity_brokenstatue01.model', b'se_entity_root_statueobstcle_a|se_animator_statueobstcle_a|se_entity_brokenstatue01.model'),
    (b'se_entity_root_statueobstcle_a_lod2|se_animator_statueobstcle_a|se_entity_brokenstatue02.model', b'se_entity_root_statueobstcle_a|se_animator_statueobstcle_a|se_entity_brokenstatue02.model'),
    (b'se_entity_root_statueobstcle_a_lod2|se_animator_statueobstcle_a|se_entity_stastueappear.model', b'se_entity_root_statueobstcle_a|se_animator_statueobstcle_a|se_entity_stastueappear.model'),
    (b'se_entity_root_toucan_lod2|se_animator_toucan|se_entity_toucan.model', b'se_entity_root_toucan|se_animator_toucan|se_entity_toucan.model'),
]
PC_RIG_SWAP['monkeyball'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in TRACK_PC_MODELS['monkeyball']
                                    if b'se_animator' in (n[0] if isinstance(n, tuple) else n) and b'|' in (n[0] if isinstance(n, tuple) else n)})
GI_TRACKS.add('monkeyball')
PC_SUN_COLOUR.add('monkeyball')
PC_SUN_FROM_INTENSITY.add('monkeyball')
PC_SKY_GI.add('monkeyball')
FOLIAGE_PC_KEYS.add('monkeyball')
PC_SPEC_MAP_TRACKS.add('monkeyball')
TONEMAP_PC_KEY.add('monkeyball')
FLARE_TRACKS.add('monkeyball')
AUTO_EXPOSURE_TRACKS.add('monkeyball')
PC_PVS_TRACKS.add('monkeyball')
PC_PVS_ANIMATOR_GROUPS.add('monkeyball')
TRACK_TONE['monkeyball'] = (None, None, -2.0, None)  # (lamps x 2, as Samba's approved PC base - 2026-12-19, the whirlpool's lamps on the grid at a third of the PC's)


# Casino Highway (Roulette Road, classic_a) - the PC environment, step 1 (owner, 2026-12-19: "Set casino highway as the test track and begin pc
# environment"; analysis/casinohighway_model_survey.txt). A night track: the PC lights it with a blue moon (kind 129, i 2) and 58 orange point
# lights (i 6, r 16-32) - no sun. Step 1: the same-name PC models where the PC's are larger (the environment bake, the slot machine and its
# wheels / cogs, text animation, fireballs and flashing lights, roulette / fortune wheels, lottery balls, chips hazard, flags, spotlights,
# the casino signs, Ristar, the star); not the pickups, boost pads, gate or sky (as Temple Trouble). The track itself stays the Vita's
# baked area for now: the PC's bakeddefinition classic_a_area is a 2.7 KB stub, its track the separate classic_a_track_anim model (step 2).
# PC GI volume (222 KB), sky GI, foliage keys, spec maps, the PC tone key, flare, auto exposure, PC PVS + animator groups.
TRACK_PC_MODELS['classic_a'] = TRACK_PC_MODELS.get('classic_a', []) + [
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
    b'se_entity_root_casinopark|se_animator_casinopark|se_entity_lit.model',
    b'se_entity_root_casinopark|se_animator_casinopark|se_entity_unlit.model',
    (b'se_entity_root_chiphazard_destruction_lod2_vita|se_animator_chiphazard_destruction|se_entity_chiphazard_destruction.model', b'se_entity_root_chiphazard_destruction|se_animator_chiphazard_destruction|se_entity_chiphazard_destruction.model'),
    b'se_entity_root_fireball_anim|se_animator_fireball_anim|se_entity_fireballanimation.model',
    b'se_entity_root_fireball_anim|se_animator_fireball_anim|se_entity_flashinglightlarge_a.model',
    b'se_entity_root_fireball_anim|se_animator_fireball_anim|se_entity_flashinglightlarge_b.model',
    b'se_entity_root_fireball_anim|se_animator_fireball_anim|se_entity_flashinglightsmall_a.model',
    b'se_entity_root_fireball_anim|se_animator_fireball_anim|se_entity_flashinglightsmall_b.model',
    (b'se_entity_root_flags_lod2|se_animator_flags|se_entity_flag_a.model', b'se_entity_root_flags|se_animator_flags|se_entity_flag_a.model'),
    (b'se_entity_root_flags_lod2|se_animator_flags|se_entity_flag_b.model', b'se_entity_root_flags|se_animator_flags|se_entity_flag_b.model'),
    (b'se_entity_root_flags_lod2|se_animator_flags|se_entity_flag_c.model', b'se_entity_root_flags|se_animator_flags|se_entity_flag_c.model'),
    (b'se_entity_root_flags_lod2|se_animator_flags|se_entity_pole_a.model', b'se_entity_root_flags|se_animator_flags|se_entity_pole_a.model'),
    (b'se_entity_root_flags_lod2|se_animator_flags|se_entity_pole_b.model', b'se_entity_root_flags|se_animator_flags|se_entity_pole_b.model'),
    (b'se_entity_root_flags_lod2|se_animator_flags|se_entity_pole_c.model', b'se_entity_root_flags|se_animator_flags|se_entity_pole_c.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_a.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_a.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_b.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_b.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_c.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_c.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_d.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_d.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_e.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_e.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_f.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_f.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_g.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_g.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_h.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_h.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_i.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_i.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_j.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_j.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_k.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_k.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_l.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_l.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_m.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_m.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_n.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_n.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_o.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_o.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_p.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_p.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_q.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_q.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_r.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_r.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_s.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_s.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_t.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_t.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_u.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_u.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_v.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_v.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_w.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_w.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_ball_x.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_ball_x.model'),
    (b'se_entity_root_lotteryballs_lod2_vita|se_animator_lotteryballs|se_entity_rails02.model', b'se_entity_root_lotteryballs|se_animator_lotteryballs|se_entity_rails02.model'),
    (b'se_entity_root_slotmachine_lod1.model', b'se_entity_root_slotmachine.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_a|se_entity_cog.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_a|se_entity_cog.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_a|se_entity_cog_a.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_a|se_entity_cog_a.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_a|se_entity_icons_wheel_ab.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_a|se_entity_icons_wheel_ab.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_b|se_entity_cog_b.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_b|se_entity_cog_b.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_b|se_entity_cog_d.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_b|se_entity_cog_d.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_b|se_entity_icons_wheel_b.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_b|se_entity_icons_wheel_b.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_c|se_entity_cog_c.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_c|se_entity_cog_c.model'),
    (b'se_entity_root_slotmachine_lod1|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_c|se_entity_icons_wheel_outer.model', b'se_entity_root_slotmachine|se_animator_wheel_and_cog|se_entity_wheel_and_cog|icons_wheel_c|se_entity_icons_wheel_outer.model'),
    (b'se_entity_root_spotlights_lod2|se_animator_spotlights|locator1|se_entity_spota.model', b'se_entity_root_spotlights|se_animator_spotlights|locator1|se_entity_spota.model'),
    (b'se_entity_root_spotlights_lod2|se_animator_spotlights|locator2|se_entity_spotb.model', b'se_entity_root_spotlights|se_animator_spotlights|locator2|se_entity_spotb.model'),
    b'se_entity_root_star|se_animator_star|se_entity_star.model',
    (b'se_entity_root_textanimation_lod2|se_animator_textanimation|se_entity_textanimation.model', b'se_entity_root_textanimation|se_animator_textanimation|se_entity_textanimation.model'),
    (b'se_entity_root_wheeloffortune_lod2_vita|se_animator_wheeloffortune|se_entity_wheeloffortune.model', b'se_entity_root_wheeloffortune|se_animator_wheeloffortune|se_entity_wheeloffortune.model'),
]
# (step 2, same day - owner: "Continue with full track": the PC draws its track from the unbaked original of the Vita's baked track model,
# classic_a_track.mb se_entity_root_classic_a_track_anim (5.1 MB), placed the same (scale 0.8). The roulette table back to the Vita's - owner:
# "the roulette table is completely broken and just goes crazy the whole time" with the PC's rig (its only change))
TRACK_PC_MODELS['classic_a'].append((b'se_entity_afterburn_bakeddefinition_assets_default_levels_classic_a_scenes_classic_a_track.mb_se_entity_root_classic_a_track_anim.model_14.33.44.1280.22.06.2012.4095712134_.model',
                                     b'se_entity_root_classic_a_track_anim.model'))
# (TEST, 2026-12-20 - owner: "do the test, pc model with vita rig": the roulette table's PC models back, its rig left the Vita's - with the PC rig
# too it "goes crazy"; whether the fault is the PC rig's conversion or the model)
TRACK_PC_MODELS['classic_a'] += [
    (b'se_entity_root_roulettewheel_lod2|se_animator_roulettewheel|se_entity_animationball.model', b'se_entity_root_roulettewheel|se_animator_roulettewheel|se_entity_animationball.model'),
    (b'se_entity_root_roulettewheel_lod2|se_animator_roulettewheel|se_entity_animationwheel.model', b'se_entity_root_roulettewheel|se_animator_roulettewheel|se_entity_animationwheel.model'),
    (b'se_entity_root_roulettewheel_lod2|se_animator_roulettewheel|se_entity_group1.model', b'se_entity_root_roulettewheel|se_animator_roulettewheel|se_entity_group1.model')]
PC_RIG_SWAP['classic_a'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in TRACK_PC_MODELS['classic_a']
                                   if b'se_animator' in (n[0] if isinstance(n, tuple) else n) and b'|' in (n[0] if isinstance(n, tuple) else n)
                                   and b'roulettewheel' not in (n[0] if isinstance(n, tuple) else n)})  # (the test: the Vita's roulette rig)
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, AUTO_EXPOSURE_TRACKS, PC_PVS_TRACKS,
           PC_PVS_ANIMATOR_GROUPS):
    _s.add('classic_a')
TRACK_TONE['classic_a'] = (None, None, -2.0, None)  # (the Vita-era brightness 0.8 out; lamps x 2 as the PC base - Samba / Temple Trouble)


# Galactic Parade (starlightcarnival) - the PC environment, step 1 (owner, 2026-12-20: "Set Galactic Parade as the test rack and begin pc
# environment"; analysis/galacticparade_model_survey.txt). A space track: the PC's "Sun" is blue (kind 129, i 3, 0.15 0.14 0.63), an ambient
# light 0.34 0.55 1 (i 0.1), 125 point lights, 2 spots; PC GI volume 530 KB. Step 1: the 69 same-name PC models where the PC's are larger (the
# track area, the float-ship interiors, stompers, traffic ships, wallpaper, ramps, gates, laps, asteroids, satellites, the environment bake);
# not the pickups, boost pads, gate or sky. The Vita-era tweaks (LIGHT_DESAT, SUN_TO_AMBIENT, LAMP_BYPASS ...) left for step 2.
TRACK_PC_MODELS['starlightcarnival'] = TRACK_PC_MODELS.get('starlightcarnival', []) + [
    (b'se_area_starlightcarnival_lod2.model', b'se_area_starlightcarnival.model'),
    (b'se_area_starlightcarnival_lod2|se_animator_starlightcarnival_glitterball|se_entity_disco.model', b'se_area_starlightcarnival|se_animator_starlightcarnival_glitterball|se_entity_disco.model'),
    (b'se_area_starlightcarnival_lod2|se_entity_plasmafield.model', b'se_area_starlightcarnival|se_entity_plasmafield.model'),
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    (b'se_entity_asteroid_small_lod2|se_animator_asteroid_small|se_entity_asteroid_small1.model', b'se_entity_asteroid_small|se_animator_asteroid_small|se_entity_asteroid_small1.model'),
    b'se_entity_chevron_level1|se_animator_chevron_level1|se_entity_chevrons_scale.model',
    b'se_entity_hotcoal|se_animator_hotcoal|se_entity__hotcoalmesh.model',
    b'se_entity_mineguydie|se_animator_mineguydie|se_entity_mineguychunk01.model',
    b'se_entity_mineguydie|se_animator_mineguydie|se_entity_mineguychunk02.model',
    b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
    (b'se_entity_root_asteroid_a_lod2|se_animator_asteroid_a|se_entity_asteroid_a.model', b'se_entity_root_asteroid_a|se_animator_asteroid_a|se_entity_asteroid_a.model'),
    (b'se_entity_root_asteroid_b_lod2_vita|se_animator_asteroid_b|se_entity_asteroid_b.model', b'se_entity_root_asteroid_b|se_animator_asteroid_b|se_entity_asteroid_b.model'),
    (b'se_entity_root_asteroid_c_lod2|se_animator_asteroid_c|se_entity_asteroid_c.model', b'se_entity_root_asteroid_c|se_animator_asteroid_c|se_entity_asteroid_c.model'),
    (b'se_entity_root_asteroid_surround_lod1|se_animator_asteroid_surround|se_entity_asteroid_surround.model', b'se_entity_root_asteroid_surround|se_animator_asteroid_surround|se_entity_asteroid_surround.model'),
    (b'se_entity_root_beacon_lod3|se_animator_beacon|se_entity_flasher.model', b'se_entity_root_beacon|se_animator_beacon|se_entity_flasher.model'),
    (b'se_entity_root_beacon_lod3|se_entity_beacon.model', b'se_entity_root_beacon|se_entity_beacon.model'),
    b'se_entity_root_chevronb|se_animator_chevronb|se_entity_chevronb.model',
    (b'se_entity_root_cubebedtemp_a_lod2.model', b'se_entity_root_cubebedtemp_a.model'),
    (b'se_entity_root_cubebedtemp_b_lod2.model', b'se_entity_root_cubebedtemp_b.model'),
    b'se_entity_root_discoglitter.model',
    (b'se_entity_root_earth_lod2|se_entity_earth.model', b'se_entity_root_earth|se_entity_earth.model'),
    (b'se_entity_root_eggchaser_lod2|se_animator_eggchaser|se_entity_eggchaser|se_entity_leftgun.model', b'se_entity_root_eggchaser|se_animator_eggchaser|se_entity_eggchaser|se_entity_leftgun.model'),
    (b'se_entity_root_eggchaser_lod2|se_animator_eggchaser|se_entity_eggchaser|se_entity_rightgun.model', b'se_entity_root_eggchaser|se_animator_eggchaser|se_entity_eggchaser|se_entity_rightgun.model'),
    b'se_entity_root_flightwisps.model',
    (b'se_entity_root_floatshipinterior_lod3|se_animator_floatshipinterior_c|se_entity_floatshipinterior_c_anim.model', b'se_entity_root_floatshipinterior|se_animator_floatshipinterior_c|se_entity_floatshipinterior_c_anim.model'),
    (b'se_entity_root_floatshipinterior_lod3|se_entity_floatshipinterior.model', b'se_entity_root_floatshipinterior|se_entity_floatshipinterior.model'),
    (b'se_entity_root_floatshipinterior_lod3|se_entity_floatshipinterior_c.model', b'se_entity_root_floatshipinterior|se_entity_floatshipinterior_c.model'),
    (b'se_entity_root_floatshipinterior_lod3|se_entity_floatshipinterior_c|se_entity_plasmafield.model', b'se_entity_root_floatshipinterior|se_entity_floatshipinterior_c|se_entity_plasmafield.model'),
    (b'se_entity_root_gate_a_lod2|se_animator_gate_a|se_entity_gate_a.model', b'se_entity_root_gate_a|se_animator_gate_a|se_entity_gate_a.model'),
    b'se_entity_root_halo.model',
    (b'se_entity_root_lap_a_lod2|se_entity_after_leo_02.model', b'se_entity_root_lap_a|se_entity_after_leo_02.model'),
    (b'se_entity_root_lap_a_lod2|se_entity_return_to_start_04.model', b'se_entity_root_lap_a|se_entity_return_to_start_04.model'),
    (b'se_entity_root_lap_a_lod2|se_entity_slope_to_leo_01.model', b'se_entity_root_lap_a|se_entity_slope_to_leo_01.model'),
    (b'se_entity_root_lap_a_lod2|se_entity_vertical_curve_03.model', b'se_entity_root_lap_a|se_entity_vertical_curve_03.model'),
    (b'se_entity_root_lap_b_lod2|se_entity_after_leo_02.model', b'se_entity_root_lap_b|se_entity_after_leo_02.model'),
    (b'se_entity_root_lap_b_lod2|se_entity_return_to_start_03.model', b'se_entity_root_lap_b|se_entity_return_to_start_03.model'),
    (b'se_entity_root_lap_c_lod2|se_entity_after_leo_02.model', b'se_entity_root_lap_c|se_entity_after_leo_02.model'),
    (b'se_entity_root_lap_c_lod2|se_entity_slope_to_leo_01.model', b'se_entity_root_lap_c|se_entity_slope_to_leo_01.model'),
    (b'se_entity_root_meteorstream_lod2|se_animator_meteorstream|se_entity_meteorstream.model', b'se_entity_root_meteorstream|se_animator_meteorstream|se_entity_meteorstream.model'),
    (b'se_entity_root_milkyway_lod2|se_entity_milkyway.model', b'se_entity_root_milkyway|se_entity_milkyway.model'),
    (b'se_entity_root_motlightball_a_lod2|se_animator_motlightball_a|se_entity_body.model', b'se_entity_root_motlightball_a|se_animator_motlightball_a|se_entity_body.model'),
    (b'se_entity_root_nearship_c_lod3.model', b'se_entity_root_nearship_c.model'),
    (b'se_entity_root_nearship_c_lod3|se_animator_nearship_c|se_entity_nearship_c.model', b'se_entity_root_nearship_c|se_animator_nearship_c|se_entity_nearship_c.model'),
    b'se_entity_root_plasmabeams.model',
    (b'se_entity_root_ramp_lod2|se_animator_ramp|se_entity_ramp.model', b'se_entity_root_ramp|se_animator_ramp|se_entity_ramp.model'),
    (b'se_entity_root_reflector_a_lod3|se_animator_reflector_a|se_entity_reflector_a.model', b'se_entity_root_reflector_a|se_animator_reflector_a|se_entity_reflector_a.model'),
    (b'se_entity_root_satellite_a_lod2|se_animator_satellite_a|se_entity_satellite_a.model', b'se_entity_root_satellite_a|se_animator_satellite_a|se_entity_satellite_a.model'),
    (b'se_entity_root_satellite_a_lod3|se_animator_satellite_a|se_entity_satellite_a.model', b'se_entity_root_satellite_a|se_animator_satellite_a|se_entity_satellite_a.model'),
    (b'se_entity_root_satellite_b_lod2|se_animator_satellite_b|se_entity_mainbody.model', b'se_entity_root_satellite_b|se_animator_satellite_b|se_entity_mainbody.model'),
    (b'se_entity_root_satellite_b_lod3|se_animator_satellite_b|se_entity_mainbody.model', b'se_entity_root_satellite_b|se_animator_satellite_b|se_entity_mainbody.model'),
    (b'se_entity_root_shiplargehollow_lod2|se_animator_shiplargehollow|se_entity_shiplargehollow.model', b'se_entity_root_shiplargehollow|se_animator_shiplargehollow|se_entity_shiplargehollow.model'),
    b'se_entity_root_shipwallpaper|se_animator_shipwallpaper|se_entity_bottomshipwallpaper.model',
    (b'se_entity_root_stargate_b_lod2|se_animator_stargate_b|se_entity_stargate_b.model', b'se_entity_root_stargate_b|se_animator_stargate_b|se_entity_stargate_b.model'),
    (b'se_entity_root_startshiphollow_lod2|se_animator_startshiphollow|se_entity_startshiphollow.model', b'se_entity_root_startshiphollow|se_animator_startshiphollow|se_entity_startshiphollow.model'),
    (b'se_entity_root_startshiphollow_lod2|se_animator_startshiphollow|se_entity_startshiphollow_a.model', b'se_entity_root_startshiphollow|se_animator_startshiphollow|se_entity_startshiphollow_a.model'),
    (b'se_entity_root_stompers_lod4|se_animator_stompers|se_entity_stompers.model', b'se_entity_root_stompers|se_animator_stompers|se_entity_stompers.model'),
    b'se_entity_root_townlights.model',
    (b'se_entity_root_trackend_lod2.model', b'se_entity_root_trackend.model'),
    (b'se_entity_root_trackend_lod2|se_animator_trackend|se_entity_light_a.model', b'se_entity_root_trackend|se_animator_trackend|se_entity_light_a.model'),
    (b'se_entity_root_trackend_lod2|se_animator_trackend|se_entity_light_b.model', b'se_entity_root_trackend|se_animator_trackend|se_entity_light_b.model'),
    (b'se_entity_root_trackend_lod2|se_animator_trackend|se_entity_wheel_a.model', b'se_entity_root_trackend|se_animator_trackend|se_entity_wheel_a.model'),
    (b'se_entity_root_trackend_lod2|se_animator_trackend|se_entity_wheel_b.model', b'se_entity_root_trackend|se_animator_trackend|se_entity_wheel_b.model'),
    (b'se_entity_root_trafficships_lod2|se_animator_trafficships|se_entity_trafficships.model', b'se_entity_root_trafficships|se_animator_trafficships|se_entity_trafficships.model'),
    b'se_entity_routegatea|se_animator_routegatea|se_entity_alltargetscale.model',
    b'se_entity_testcube|se_entity_pcube1.model',
    b'se_entity_testcube|se_entity_pcube2.model',
    b'se_entity_testcube|se_entity_pcube3.model',
    b'se_entity_testcube|se_entity_pcube4.model',
    b'se_entity_testcube|se_entity_pcube5.model',
]
# (+ the Leo float ship's hollow structure - owner, 2026-12-20: "need to swap out the building bridge also": the Vita's only baked copy without a
# same-name PC model, deenvironment ... floatshipleohollow; the PC draws the unbaked original se_entity_root_floatshipleohollow (PC-only, 695 KB),
# placed the same (identity))
TRACK_PC_MODELS['starlightcarnival'].append((b'se_entity_afterburn_bakeddefinition_assets_default_levels_starlightcarnival_scenes_floatshipleohollow_entity.mb_se_entity_root_floatshipleohollow.model_14.21.14.7090.12.07.2012.1218519690_.model',
                                             b'se_entity_root_floatshipleohollow.model'))
PC_RIG_SWAP['starlightcarnival'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in TRACK_PC_MODELS['starlightcarnival']
                                           if b'se_animator' in (n[0] if isinstance(n, tuple) else n) and b'|' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, PC_PVS_TRACKS,
           PC_PVS_ANIMATOR_GROUPS):
    _s.add('starlightcarnival')
# (no auto exposure on Galactic Parade - owner, 2026-12-20: "we can disable auto exposure on this track"; the meter swung 0.05 - 3.7 over the
# black space, the exposure 0.12 - 3, the map overexposed: the game's fixed exposure, as the tracks without it)
PC_TRACK_CUTOUT_OPAQUE['starlightcarnival'] = ('floattaurusstar_3ds_diff_mat', 'star_3ds', 'shpbridgebody_diff_mat')  # (tools/survey/pc_cutouts.py: all 3)


# Skies of Arcadia / Rogue's Landing (skiesofarcadia) - the PC environment, step 1 (owner, 2026-12-21: "Set test track to skies of Arcadia and
# begin PC environment"; analysis/skiesofarcadia_model_survey.txt, Vita models 141 / PC 123). A sunset track: the PC sun kind 129, intensity 5,
# colour 0.48 0.14 0.04 (orange); ambient 0.07 (0.33 0.50 0.72); 86 point lights; PC GI volume 530 KB. Step 1: the 75 same-name PC models where
# the PC's are larger (the environment bake, the islands, drawbridges, the sky mill, the ships, harbour pieces, windmills, the mine, Ristar ...);
# not the pickups, boost pads, gate or sky; the vegetation was the PC's already (PC_VEGETATION). The Vita-era tweaks left for step 2.
TRACK_PC_MODELS['skiesofarcadia'] = TRACK_PC_MODELS.get('skiesofarcadia', []) + [
    (b'se_entity_root_belesaship_lod3|se_animator_ship|se_entity_idling.model', b'se_entity_root_belesaship|se_animator_ship|se_entity_idling.model'),
    (b'se_entity_root_belesaship_lod3|se_animator_ship|se_entity_idling|se_entity_props_l.model', b'se_entity_root_belesaship|se_animator_ship|se_entity_idling|se_entity_props_l.model'),
    (b'se_entity_root_belesaship_lod3|se_animator_ship|se_entity_idling|se_entity_props_r.model', b'se_entity_root_belesaship|se_animator_ship|se_entity_idling|se_entity_props_r.model'),
    (b'se_entity_chevron_level2|se_animator_chevron_level2|se_entity_chevrons_scale2.model', b'se_entity_chevron_level2|se_animator_chevron_level2|se_entity_chevrons_scale2.model'),
    (b'se_entity_root_cloud_a.model', b'se_entity_root_cloud_a.model'),
    (b'se_entity_root_crate_a_lod1|se_animator_crate_a|se_entity_crate_a.model', b'se_entity_root_crate_a|se_animator_crate_a|se_entity_crate_a.model'),
    (b'se_entity_root_crate_a_lod1|se_animator_crate_a|se_entity_debris.model', b'se_entity_root_crate_a|se_animator_crate_a|se_entity_debris.model'),
    (b'se_entity_root_delphinus_lod2|se_animator_delphinus|se_entity_delphinus.model', b'se_entity_root_delphinus|se_animator_delphinus|se_entity_delphinus.model'),
    (b'se_entity_root_delphinus_lod2|se_animator_delphinus|se_entity_delphinus|se_entity_prop_a.model', b'se_entity_root_delphinus|se_animator_delphinus|se_entity_delphinus|se_entity_prop_a.model'),
    (b'se_entity_root_delphinus_lod2|se_animator_delphinus|se_entity_delphinus|se_entity_prop_b.model', b'se_entity_root_delphinus|se_animator_delphinus|se_entity_delphinus|se_entity_prop_b.model'),
    (b'se_entity_root_delphinus_lod2|se_animator_delphinus|se_entity_delphinus|se_entity_prop_c.model', b'se_entity_root_delphinus|se_animator_delphinus|se_entity_delphinus|se_entity_prop_c.model'),
    (b'se_entity_root_delphinus_lod2|se_animator_delphinus|se_entity_delphinus|se_entity_prop_d.model', b'se_entity_root_delphinus|se_animator_delphinus|se_entity_delphinus|se_entity_prop_d.model'),
    (b'se_entity_root_drawbridge_lod3.model', b'se_entity_root_drawbridge.model'),
    (b'se_entity_root_drawbridge_lod3|se_animator_broken_bridge|se_entity_broken_bridge.model', b'se_entity_root_drawbridge|se_animator_broken_bridge|se_entity_broken_bridge.model'),
    (b'se_entity_root_drawbridge_lod3|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship.model', b'se_entity_root_drawbridge|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship.model'),
    (b'se_entity_root_drawbridge_lod3|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl1|se_entity_propl1.model', b'se_entity_root_drawbridge|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl1|se_entity_propl1.model'),
    (b'se_entity_root_drawbridge_lod3|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl2|se_entity_propl2.model', b'se_entity_root_drawbridge|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl2|se_entity_propl2.model'),
    (b'se_entity_root_drawbridge_lod3|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr1|se_entity_propr1.model', b'se_entity_root_drawbridge|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr1|se_entity_propr1.model'),
    (b'se_entity_root_drawbridge_lod3|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr2|se_entity_propr2.model', b'se_entity_root_drawbridge|se_animator_broken_bridge|se_entity_broken_bridge|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr2|se_entity_propr2.model'),
    (b'se_entity_root_drawbridgestart_lod3|se_animator_drawbridgestart|se_entity_drawbridgestart.model', b'se_entity_root_drawbridgestart|se_animator_drawbridgestart|se_entity_drawbridgestart.model'),
    (b'se_entity_root_drawbridgestart_lod3|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship.model', b'se_entity_root_drawbridgestart|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship.model'),
    (b'se_entity_root_drawbridgestart_lod3|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl1|se_entity_propl1.model', b'se_entity_root_drawbridgestart|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl1|se_entity_propl1.model'),
    (b'se_entity_root_drawbridgestart_lod3|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl2|se_entity_propl2.model', b'se_entity_root_drawbridgestart|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propl2|se_entity_propl2.model'),
    (b'se_entity_root_drawbridgestart_lod3|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr1|se_entity_propr1.model', b'se_entity_root_drawbridgestart|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr1|se_entity_propr1.model'),
    (b'se_entity_root_drawbridgestart_lod3|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr2|se_entity_propr2.model', b'se_entity_root_drawbridgestart|se_animator_drawbridgestart|se_entity_drawbridgestart|se_locator_ironcladship|se_entity_ironcladship|se_locator_propr2|se_entity_propr2.model'),
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    (b'se_entity_root_flightwisp_b_lod2|se_animator_wisp_a|se_entity_wisp_a.model', b'se_entity_root_flightwisp_b|se_animator_wisp_a|se_entity_wisp_a.model'),
    (b'se_entity_root_flightwisp_c_lod2|se_animator_wisp_a|se_entity_wisp_a.model', b'se_entity_root_flightwisp_c|se_animator_wisp_a|se_entity_wisp_a.model'),
    (b'se_entity_root_flightwisp_d_lod2|se_animator_wisp_a|se_entity_wisp_a.model', b'se_entity_root_flightwisp_d|se_animator_wisp_a|se_entity_wisp_a.model'),
    (b'se_entity_root_gunboat_lod3|se_animator_gunboat|se_entity_gunboat.model', b'se_entity_root_gunboat|se_animator_gunboat|se_entity_gunboat.model'),
    (b'se_entity_root_gunboat_lod3|se_animator_gunboat|se_entity_gunboat|se_entity_prop_01.model', b'se_entity_root_gunboat|se_animator_gunboat|se_entity_gunboat|se_entity_prop_01.model'),
    (b'se_entity_root_gunboat_lod3|se_animator_gunboat|se_entity_gunboat|se_entity_prop_02.model', b'se_entity_root_gunboat|se_animator_gunboat|se_entity_gunboat|se_entity_prop_02.model'),
    (b'se_entity_root_gunboat_lod3|se_animator_gunboat|se_entity_gunboat|se_entity_prop_03.model', b'se_entity_root_gunboat|se_animator_gunboat|se_entity_gunboat|se_entity_prop_03.model'),
    (b'se_entity_root_harbouredge_b_lod2.model', b'se_entity_root_harbouredge_b.model'),
    (b'se_entity_root_harbourend_anim_lod3.model', b'se_entity_root_harbourend_anim.model'),
    (b'se_entity_root_harbourend_anim_lod3|se_animator_damaged_section|se_entity_damage.model', b'se_entity_root_harbourend_anim|se_animator_damaged_section|se_entity_damage.model'),
    (b'se_entity_root_harbourhole_b_lod2.model', b'se_entity_root_harbourhole_b.model'),
    (b'se_entity_root_harbourpier_b_lod3.model', b'se_entity_root_harbourpier_b.model'),
    (b'se_entity_root_housebox_a_lod2.model', b'se_entity_root_housebox_a.model'),
    (b'se_entity_root_housebox_b_lod2.model', b'se_entity_root_housebox_b.model'),
    (b'se_entity_root_ironcladship_lod3|se_animator_ironcladship|se_entity_ironcladship.model', b'se_entity_root_ironcladship|se_animator_ironcladship|se_entity_ironcladship.model'),
    (b'se_entity_root_ironcladship_lod3|se_animator_ironcladship|se_entity_ironcladship|se_locator_propl1|se_entity_propl1.model', b'se_entity_root_ironcladship|se_animator_ironcladship|se_entity_ironcladship|se_locator_propl1|se_entity_propl1.model'),
    (b'se_entity_root_ironcladship_lod3|se_animator_ironcladship|se_entity_ironcladship|se_locator_propl2|se_entity_propl2.model', b'se_entity_root_ironcladship|se_animator_ironcladship|se_entity_ironcladship|se_locator_propl2|se_entity_propl2.model'),
    (b'se_entity_root_ironcladship_lod3|se_animator_ironcladship|se_entity_ironcladship|se_locator_propr1|se_entity_propr1.model', b'se_entity_root_ironcladship|se_animator_ironcladship|se_entity_ironcladship|se_locator_propr1|se_entity_propr1.model'),
    (b'se_entity_root_ironcladship_lod3|se_animator_ironcladship|se_entity_ironcladship|se_locator_propr2|se_entity_propr2.model', b'se_entity_root_ironcladship|se_animator_ironcladship|se_entity_ironcladship|se_locator_propr2|se_entity_propr2.model'),
    (b'se_entity_root_lakebridge_anim_lod3_vita.model', b'se_entity_root_lakebridge_anim.model'),
    (b'se_entity_root_lakebridge_anim_lod3_vita|se_animator_broken_bridge|se_entity_broken_bridge.model', b'se_entity_root_lakebridge_anim|se_animator_broken_bridge|se_entity_broken_bridge.model'),
    (b'se_entity_root_mine_lod2|se_animator_mine|se_entity_mine.model', b'se_entity_root_mine|se_animator_mine|se_entity_mine.model'),
    (b'se_entity_root_moon.model', b'se_entity_root_moon.model'),
    (b'se_entity_root_pirateship_a_lod2|se_animator_pirateship_a|se_entity_pirateship_a.model', b'se_entity_root_pirateship_a|se_animator_pirateship_a|se_entity_pirateship_a.model'),
    (b'se_entity_root_pirateship_a_lod2|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_lb.model', b'se_entity_root_pirateship_a|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_lb.model'),
    (b'se_entity_root_pirateship_a_lod2|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_lf.model', b'se_entity_root_pirateship_a|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_lf.model'),
    (b'se_entity_root_pirateship_a_lod2|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_rb.model', b'se_entity_root_pirateship_a|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_rb.model'),
    (b'se_entity_root_pirateship_a_lod2|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_rf.model', b'se_entity_root_pirateship_a|se_animator_pirateship_a|se_entity_pirateship_a|se_entity_wing_rf.model'),
    (b'se_entity_root_pirateship_b_lod2|se_animator_pirateship_b|se_entity_pirateship_b.model', b'se_entity_root_pirateship_b|se_animator_pirateship_b|se_entity_pirateship_b.model'),
    (b'se_entity_root_pirateship_b_lod2|se_animator_pirateship_b|se_entity_pirateship_b|se_entity_wing_l.model', b'se_entity_root_pirateship_b|se_animator_pirateship_b|se_entity_pirateship_b|se_entity_wing_l.model'),
    (b'se_entity_root_pirateship_b_lod2|se_animator_pirateship_b|se_entity_pirateship_b|se_entity_wing_r.model', b'se_entity_root_pirateship_b|se_animator_pirateship_b|se_entity_pirateship_b|se_entity_wing_r.model'),
    (b'se_entity_root_pirateship_d_lod2|se_animator_pirateship_d|se_entity_pirateship_d.model', b'se_entity_root_pirateship_d|se_animator_pirateship_d|se_entity_pirateship_d.model'),
    (b'se_entity_root_pirateship_d_lod2|se_animator_pirateship_d|se_entity_pirateship_d|pirateship_d|se_entity_wing_l.model', b'se_entity_root_pirateship_d|se_animator_pirateship_d|se_entity_pirateship_d|pirateship_d|se_entity_wing_l.model'),
    (b'se_entity_root_pirateship_d_lod2|se_animator_pirateship_d|se_entity_pirateship_d|pirateship_d|se_entity_wing_r.model', b'se_entity_root_pirateship_d|se_animator_pirateship_d|se_entity_pirateship_d|pirateship_d|se_entity_wing_r.model'),
    (b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model', b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_skiesofarcadia_scenes_skiesofarcadia_area.mb_se_area_skiesofarcadia.model_17.19.23.9000.02.11.2011.1889547413_.model', b'se_entity_bakeddefinition_assets_default_levels_skiesofarcadia_scenes_skiesofarcadia_area.mb_se_area_skiesofarcadia.model_17.19.23.9000.02.11.2011.1889547413_.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_skiesofarcadia_scenes_skiesofarcadia_track.mb_se_entity_root_skiesofarcadia_track.model_10.05.21.8500.16.01.2012.3248072951_.model', b'se_entity_bakeddefinition_assets_default_levels_skiesofarcadia_scenes_skiesofarcadia_track.mb_se_entity_root_skiesofarcadia_track.model_10.05.21.8500.16.01.2012.3248072951_.model'),
    (b'se_entity_root_small_island_lod3|se_animator_small_island|se_entity_small_island.model', b'se_entity_root_small_island|se_animator_small_island|se_entity_small_island.model'),
    (b'se_entity_root_startisland_anim_lod3.model', b'se_entity_root_startisland_anim.model'),
    (b'se_entity_root_startisland_anim_lod3|se_animator_destructable_island|se_entity_segments.model', b'se_entity_root_startisland_anim|se_animator_destructable_island|se_entity_segments.model'),
    (b'se_entity_root_tree_a_lod2.model', b'se_entity_root_tree_a.model'),
    (b'se_entity_root_valuanship_a_lod3|se_animator_valuanship_a|se_entity_valuanship_a.model', b'se_entity_root_valuanship_a|se_animator_valuanship_a|se_entity_valuanship_a.model'),
    (b'se_entity_root_valuanship_a_lod3|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop1.model', b'se_entity_root_valuanship_a|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop1.model'),
    (b'se_entity_root_valuanship_a_lod3|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop2.model', b'se_entity_root_valuanship_a|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop2.model'),
    (b'se_entity_root_valuanship_a_lod3|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop3.model', b'se_entity_root_valuanship_a|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop3.model'),
    (b'se_entity_root_valuanship_a_lod3|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop4.model', b'se_entity_root_valuanship_a|se_animator_valuanship_a|se_entity_valuanship_a|se_entity_prop4.model'),
    (b'se_entity_root_windmill_b_lod3.model', b'se_entity_root_windmill_b.model'),
    (b'se_entity_root_windmill_lod3.model', b'se_entity_root_windmill.model'),
    (b'se_entity_root_windmill_lod3|se_animator_windmillsails|se_entity_windmill_sails.model', b'se_entity_root_windmill|se_animator_windmillsails|se_entity_windmill_sails.model'),
]
# (the PC models holding a sway-shader mesh without UV set 1 - ship sails, washing line, start flags, trees: the mobile sway shader takes the
# vertex position from a_texcoord1, which they lacked (guard '[gl] draw with an attribute without data (5, ...)', capture 5032: prog 550 with
# a_texcoord1 constant 1 1 1 1); owner, 2026-12-21, recording 01-01-09: ribbed cloth slabs across the screen for single frames)
_SOA_SWAY = (b'se_entity_bakeddefinition_environment.model', b'|se_entity_pirateship_a.model', b'|se_entity_pirateship_b.model',
             b'|se_entity_pirateship_d.model', b'se_entity_root_tree_a.model')
TRACK_PC_MODELS['skiesofarcadia'] = [n[:2] + ({'pos_as_uv1': 'sway'},) if isinstance(n, tuple) and len(n) == 2 and n[1].endswith(_SOA_SWAY) else n
                                     for n in TRACK_PC_MODELS['skiesofarcadia']]
PC_RIG_SWAP['skiesofarcadia'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in TRACK_PC_MODELS['skiesofarcadia']
                                        if b'se_animator' in (n[0] if isinstance(n, tuple) else n) and b'|' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS):
    _s.add('skiesofarcadia')
# Step 2 (2026-12-21): the Vita bake's local light out (as on the other PC tracks - the PC lamps and GI light the world), the sun's colour the
# PC's in display terms (SUNLIT_PC_SUN gave the linear one: too red), its luminance kept. Same fog on both builds; the PC's tone curve differs
# (B 0.25 C 0.08 D 0.3) but every approved PC track keeps the Vita's (TONEMAP_PC_ALL)
BAKE_LOCAL_LIGHT.pop('skiesofarcadia', None)
PC_SUN_COLOUR.add('skiesofarcadia')
PC_TRACK_CUTOUT_OPAQUE['skiesofarcadia'] = ('cloud_a_diff_mat', 'washingline_diff_mat', 'windmillcloth_a_diff_mat', 'woodplanks_a_diff_mat')  # (tools/survey/pc_cutouts.py: all 4)


# Sky Sanctuary / Sanctuary Falls (skysanctuary) - the PC environment, step 1 (owner, 2026-12-21: "Set test track to sky sanctuary and begin pc
# environment"; analysis/skysanctuary_model_survey.txt, Vita models 84 / PC 43). PC sun kind 129, intensity 5, colour 1 0.945 0.757; the fog the
# same on both builds; PC GI volume 1.06 MB. The PC's track, environment, vegetation (out 2026-11-29: it floated on the Vita's structures and
# followed the PC's sectors - both the PC's now), collapsing bridge, tower, turntables, Death Egg, robots; the PC-only buildings baked
# (PC_STATIC_MODELS). Not the pickups, boost pads, gate, sky or clouds.
_SS_RIGS = [(b'collapsingbridge', b'skysanctuary_track_lod3|se_animator_track_collapse|se_entity_wall_collapse.model', b'skysanctuary_track|se_animator_track_collapse|se_entity_wall_collapse.model'),
            (b'tower', b'flighttalltower_lod2|se_animator_tower|se_entity_elements.model', b'flighttalltower|se_animator_tower|se_entity_elements.model'),
            (b'eggrobo', b'se_entity_eggrobo_lod2|se_animator_eggrobo|se_entity_meshes.model', b'se_entity_eggrobo|se_animator_eggrobo|se_entity_meshes.model')]
TRACK_PC_MODELS['skysanctuary'] = TRACK_PC_MODELS.get('skysanctuary', []) + [
    PC_VEGETATION,
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    (b'se_entity_afterburn_bakeddefinition_assets_default_levels_skysanctuary_scenes_skysanctuary_track.mb_se_entity_root_skysanctuary_track.model_10.10.11.4340.10.09.2012.1737510322_.model',
     b'se_entity_bakeddefinition_assets_default_levels_skysanctuary_scenes_skysanctuary_track.mb_se_entity_root_skysanctuary_track.model_10.10.11.4340.10.09.2012.1737510322_.model'),
    (b'se_entity_root_deathegg_lod4|se_animator_death_egg|se_entity_death_egg.model', b'se_entity_root_deathegg|se_animator_death_egg|se_entity_death_egg.model'),
    (b'se_entity_root_flightturntable_lod2_vita|se_animator_turntable|se_entity_pole.model', b'se_entity_root_flightturntable|se_animator_turntable|se_entity_pole.model'),
    (b'se_entity_root_flightturntable_b_lod2_vita|se_animator_turntable_b|se_entity_threequarter.model', b'se_entity_root_flightturntable_b|se_animator_turntable_b|se_entity_threequarter.model'),
    (b'se_entity_root_flightturntable_c_lod2_vita|se_animator_turntable_c|se_entity_fullcircle.model', b'se_entity_root_flightturntable_c|se_animator_turntable_c|se_entity_fullcircle.model'),
    b'se_entity_root_roboegg_destruction|se_animator_eggrobo_destruction|se_entity_eggrobo_destruction.model',
    b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
    b'se_entity_root_vines_f_combined.model', b'se_entity_root_floatarchmaincombined.model',
    (b'se_entity_root_flightwisp_a_lod2|se_animator_wisp_a|se_entity_wisp_a.model', b'se_entity_root_flightwisp_a|se_animator_wisp_a|se_entity_wisp_a.model'),
    (b'se_entity_root_flightwisp_b_lod2|se_animator_wisp_a|se_entity_wisp_a.model', b'se_entity_root_flightwisp_b|se_animator_wisp_a|se_entity_wisp_a.model'),
] + [r[1:] for r in _SS_RIGS] + [(PC_STATIC_NAME % si, n) for si, n in PC_STATIC_MODELS['skysanctuary']]
# (the three whose skeletons differ - bridge 100 bones / the Vita's 48, 22 shared; tower 44 / 33; robot 2 names - with the PC's skeleton and
# animations: past the pose's end is what flashed on Skies of Arcadia's lake bridge)
PC_RIG_SWAP['skysanctuary'] = [r[1].split(b'|', 1)[1] for r in _SS_RIGS]
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR):
    _s.add('skysanctuary')
BAKE_LOCAL_LIGHT.pop('skysanctuary', None)
# (tools/survey/pc_cutouts.py, 18 _cat_ materials: these 11 have 1-bit alpha. Left blended: blueglass, trackblueglass, trackplainglass, largeneonglass,
# rollingfloor03 / 04 - 83 - 100 % of their texels half transparent, the see-through road - and rockmoss, a soft-edged overlay)
PC_TRACK_CUTOUT_OPAQUE['skysanctuary'] = ('agave_b_diff_mat', 'bluecrystal_a_diff_mat', 'distantarches_diff_mat', 'distantbuildings_a_diff_mat',
                                          'distanttrees_diff_mat', 'farplants_diff_mat', 'olive_diff_mat', 'rockfarwall_diff_mat',
                                          'skysanctuary_vines_f_3ds_diff_mat', 'tree_b_diff_mat', 'vines_diff_mat')


# Seasonal Shrines (shinobi) - the PC environment and its seasons (owner, 2026-12-21: "set shinobi as test track. begin pc environment ... shinobis
# seasonal changes ... finally complete that task"; analysis/shinobi_model_survey.txt, Vita models 109 / PC 68). The spring set takes the Vita's
# place, summer and autumn come as PC-only models (PC_STATIC_MODELS). Not the pickups, boost pads, chevrons, gates, falling leaves, water, sky,
# nor the second monk (the Vita's is the finer one).
_SH = b'se_entity_%sbakeddefinition_assets_default_levels_shinobi_scenes_shinobi_%s.model'
TRACK_PC_MODELS['shinobi'] = TRACK_PC_MODELS.get('shinobi', []) + [
    (b'se_entity_afterburn_bakeddefinition_%s.model' % n, b'se_entity_bakeddefinition_%s.model' % n, {'pos_as_uv1': 'sway'})
    for n in (b'environment', b'vegetation', b'springmodels')] + [
    (_SH % (b'afterburn_', n), _SH % (b'', n), {'pos_as_uv1': 'sway'}) for n in (
        b'track.mb_se_entity_root_track.model_08.21.52.1760.12.07.2011.1261247037_', b'area.mb_se_area_shinobi.model_15.28.21.7680.01.07.2011.3628874976_',
        b'plane_area.mb_se_area_shinobi.model_13.37.58.1230.18.05.2012.2354387190_')] + [
    b'se_entity_bakeddefinition_%s_trunks.model' % n for n in (b'pinetreetwisted', b'pinetree')] + [
    b'se_entity_bakeddefinition_cherrytreetrunks.model', b'se_entity_decals_def_spring_decals.model',
    b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
    b'se_entity_root_gardendoors|se_animator_gardendoors|se_entity_gardendoors.model',
    b'se_entity_root_flagsmall_a|se_animator_flagsmall_a|se_entity_flagsmall_a.model',
    b'se_entity_root_flagsmall_b|se_animator_flagsmall_b|se_entity_flagsmall_b.model',
] + [(b'se_entity_root_%s_%s|se_animator_%s|%s.model' % (e, l, e, m), b'se_entity_root_%s|se_animator_%s|%s.model' % (e, e, m)) for e, l, m in (
    (b'targetdummy', b'lod2', b'se_entity_targetdummy'), (b'kite_a', b'lod2', b'se_entity_kite'), (b'kite_a', b'lod2', b'se_entity_root1'),
    (b'ninja', b'lod2', b'se_entity_ninja'),
    (b'ninja', b'lod2', b'se_locator_root|pelvis|waist|chest|rightcollar|rightshoulder|rightelbow|righthand|locator4|se_entity_swordmesh'),
    (b'monk3', b'lod2', b'se_entity_monk3'), (b'monk1', b'lod2', b'se_entity_monk1'), (b'waterlilly_a', b'lod2', b'se_entity_waterlilly'),
    (b'crane_a', b'lod2', b'se_entity_crane'), (b'lantern', b'lod1', b'se_entity_lantern'),
    (b'koi_a', b'lod1', b'se_entity_root'), (b'koi_b', b'lod1', b'se_entity_root'), (b'koi_a', b'lod1', b'se_entity_koi_a'),
    (b'koi_b', b'lod1', b'se_entity_koi_b'))] + [
    (PC_STATIC_NAME % s_[0], s_[1], {'pos_as_uv1': 'sway'}) for s_ in PC_STATIC_MODELS['shinobi']]
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR):
    _s.add('shinobi')
AUTO_EXPOSURE_TRACKS.add('shinobi')  # (owner, 2026-12-22: "add the sun bounce to seasonal shrines"; units: gles_host set_track, kk / kc)
RUNTIME_LIGHT_DEDUPE.add('shinobi')  # (the Vita's run-time lights standing at a PC lamp: lit twice)
BAKE_LOCAL_LIGHT.pop('shinobi', None)
# (tools/survey/pc_cutouts.py: all 7, every one with 1-bit alpha)
PC_TRACK_CUTOUT_OPAQUE['shinobi'] = ('branch_diff_mat', 'crane_a_diff_mat', 'flagsmini_diff_mat', 'ninja_diff_mat', 'ornaterailing_diff_mat',
                                     'pagodafence_diff_mat', 'strawhat_diff_mat')


# Graffiti City (jetsetradio) - the PC environment, step 1 (owner, 2026-12-23: "set graffiti city as test track. begin pc environment";
# analysis/graffiticity_model_survey.txt, Vita models 120 / PC 87). A sunset city: PC sun kind 129, intensity 1.2, colour 0.39 0.13 0.07 (weak,
# red), ambient 0.02 / 0.10, 389 lamps, PC GI volume 500 KB. The PC's environment bake (4.8 -> 13.0 MB), race buildings, construction site,
# bridge, traffic, trains, helicopters, pipe hazards, steamrollers, police, signs; the objects the Vita lacks (PC_OBJECTS). Not the
# pickups, boost pads, chevrons, gate or sky. By file name: two helicopters and three advert fans share their entity's name.
_GC = lambda f, v, p, tail=b'': (b'%s.mb:se_entity_%s%s.model' % (f, v, tail), b'%s.mb:se_entity_%s%s.model' % (f, p, tail))
_GC_ANIM = [_GC(f + b'_entity' if e else f, r + l, r, b'|se_animator_%s|%s' % (a, m)) for f, e, r, l, a, m in (
    (b'bridgedestruction', 1, b'bridgedestruction', b'_lod1', b'bridgedestruction', b'se_entity_roadbreak'),
    (b'helicopter_a', 1, b'root_helicopter_a', b'_lod2', b'helicopter_a', b'se_entity_helicopter_a'),
    (b'helicopterevent', 1, b'root_helicopter_a', b'_lod2_vita', b'helicopter_a', b'se_entity_helicopter_a'),
    (b'steamroller_anim', 0, b'root_steamroller', b'_lod2', b'steamroller', b'se_entity_bodyloc'),
    (b'pipehazard_a_anim', 0, b'root_pipehazard_a', b'_lod2', b'pipehazard_a', b'se_entity_animbits'),
    (b'pipehazard_b_anim', 0, b'root_pipehazard_b', b'_lod2', b'pipehazard_b', b'se_entity_animbits'),
    (b'pipehazard', 1, b'root_pipehazard', b'_lod2', b'pipehazard', b'se_entity_animbits'),
    (b'racebuildings_g', 1, b'root_racebuildings_g', b'_lod3', b'fans', b'se_entity_fans'),
    (b'aeroplane_a', 1, b'root_aeroplane_a', b'_lod3', b'aeroplane_a', b'se_entity_aeroplane_a'),
    (b'floatingadvert_a', 1, b'root_advert_yellow', b'_lod2', b'fan', b'se_entity_fan'),
    (b'floatingadvert_b', 1, b'root_advert_bn', b'_lod2', b'fan', b'se_entity_fan'),
    (b'floatingadvert_c', 1, b'root_advert_bn', b'_lod2', b'fan', b'se_entity_fan'),
    (b'gangmember_01_rhyth', 0, b'root_gangmember_01_rhyth', b'_lod2', b'gangmember_01_rhyth', b'se_entity_rhyth'),
    (b'gangmember_01_rhyth', 0, b'root_gangmember_01_rhyth', b'_lod2', b'gangmember_01_rhyth', b'se_locator_root|se_entity_beat_aerosol'),
    (b'gangmember_03_yoyo', 0, b'root_gangmember_03_yoyo', b'_lod2', b'gangmember_03_yoyo', b'se_entity_yoyo'),
    (b'profk', 0, b'root_profk', b'_lod2', b'profk', b'se_entity_profk'),
    (b'police_heavy', 0, b'root_policeman_heavy', b'_lod2', b'policeman_heavy', b'se_entity_riot_body'),
    (b'policeman', 0, b'root_policeman', b'_lod1', b'policeman', b'se_entity_police'),
    (b'policecar', 1, b'root_policecar', b'_lod2_vita', b'policecar_toplight', b'se_entity_policecar_toplight'),
    (b'constructionbuilding_x', 1, b'root_constructionbuilding_x', b'_lod2', b'tickerboard', b'se_entity_ticker_board1'),
    (b'constructionbuilding_e', 1, b'root_constructionbuilding_e', b'_lod3', b'constructionbuilding_e', b'se_entity_constructionbuilding_e'),
    (b'advert_ai', 1, b'root_advert_ai', b'', b'advert_ai', b'se_entity_advert_ai'),
    (b'blimp_a_anim', 0, b'root_blimp_a', b'_lod2', b'blimp_a', b'se_entity_locator_blimp_a'),
    (b'flightwisp_a', 1, b'root_flightwisp_a', b'_lod2', b'wisp_a', b'se_entity_wisp_a'),
    (b'trafficcone_c', 1, b'root_trafficcone_c', b'_lod1', b'trafficcone_c', b'se_entity_trafficcone_c'),
    (b'trafficcone_a', 1, b'root_trafficcone_a', b'_lod1', b'trafficconea', b'se_entity_trafficcone_a'),
    (b'trafficcone_a', 1, b'root_trafficcone_a', b'_lod1', b'trafficconea', b'se_entity_trafficcone_a1'),
    (b'trafficcone_a', 1, b'root_trafficcone_a', b'_lod1', b'trafficconea', b'se_entity_trafficcone_a2'),
    (b'trafficcone_a', 1, b'root_trafficcone_a', b'_lod1', b'trafficconea', b'se_entity_trafficcone_a3'),
)] + [_GC(b'bullettrain_a_anim', b'root_bullettrain_a_lod2', b'root_bullettrain_a', b'|se_animator_bullettrain_%s|se_entity_bullettrain_%s_anim' % (c_, c_))
      for c_ in (b'a', b'b', b'd', b'f', b'j')] + [
    (b'vehicle_paths_vita_entity.mb:se_entity_root_vehicle_paths_vita|se_animator_vehicle_paths|se_entity_vehicle_paths.model',
     b'vehicle_paths_entity.mb:se_entity_root_vehicle_paths|se_animator_vehicle_paths|se_entity_vehicle_paths.model')]
_GC_SITE = b'se_entity_%sbakeddefinition_assets_default_levels_jetsetradio_scenes_constructionsiteprop_a_entity.mb_se_entity_root_constructionsiteprop_a.model_09.40.29.4260.02.12.2011.4179649389_.model'
TRACK_PC_MODELS['jetsetradio'] = TRACK_PC_MODELS.get('jetsetradio', []) + _GC_ANIM + [
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    _GC_SITE % b'afterburn_',
    b'Rdecals:se_entity_decals_def_instances.model', b'fogplane.mb:se_entity_root_fogplane.model', b'jsr_missile.mb:se_entity_jsr_missile.model',
    b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
] + [_GC(f + b'_entity', r + l, r) for f, r, l in (
    (b'racebuildings_g', b'root_racebuildings_g', b'_lod3'), (b'racebuildings_j', b'root_racebuildings_j', b'_lod2'),
    (b'racebuildings_k', b'root_racebuildings_k', b'_lod2'), (b'policecar', b'root_policecar', b'_lod2_vita'), (b'advert_a', b'root_advert_a', b'_lod2'),
    (b'constructionbuilding_a', b'root_constructionbuilding_a', b'_lod2'), (b'constructionbuilding_ac', b'root_constructionbuilding_ac', b'_lod2_vita'),
    (b'constructionbuilding_e', b'root_constructionbuilding_e', b'_lod3'), (b'constructionbuilding_m', b'root_constructionbuilding_m', b'_lod2'),
    (b'constructionbuilding_tc', b'root_constructionbuilding_tc', b'_lod2_vita'), (b'constructionbuilding_x', b'root_constructionbuilding_x', b'_lod2'),
    (b'constructionbuilding_p', b'root_constructionbuilding_p_3ds', b''), (b'constructionsitefloor_b', b'root_concrete_sitefloor_b_lod1', b''),
    (b'constructionsitefloor_c', b'root_construction_sitefloor_c', b'_lod1'),
    (b'backgroundbuildinggroup_c', b'root_backgroundbuildinggroup_c', b'_lod2_vita'))] + [
    _pc_model_name(r_) for r_ in pc_objects('jetsetradio')[0] if r_.type == vc.MODEL_TYPE]
PC_RIG_SWAP['jetsetradio'] = list(_GC_ANIM)  # (every animated one with the PC's skeleton and animations, as Skies of Arcadia)
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR):
    _s.add('jetsetradio')
RUNTIME_LIGHT_DEDUPE.add('jetsetradio')  # (540 Vita lamps, 389 PC ones, most at the same places)
BAKE_LOCAL_LIGHT.pop('jetsetradio', None)  # (no Vita lightmap on the PC's models)
TRACK_TONE['jetsetradio'] = (None, None, -2.0, None)  # (the lamps x 2, as the other PC night tracks; the fixed x 4 was for the Vita's bake)
# (tools/survey/pc_cutouts.py: every one alpha-tested on the PC)
PC_TRACK_CUTOUT_OPAQUE['jetsetradio'] = ('constructionlift_diff_mat', 'crane_a_diff_mat', 'fence_a_diff_mat', 'fence_b_diff_mat', 'fencealpha_a_diff_mat',
                                         'genwheel_diff_mat', 'mallprops_b_diff_mat', 'metalfence_d_diff_mat', 'metalfloor_a_diff_mat',
                                         'metalstructurealpha_a_diff_mat', 'metaltile_b_diff_mat', 'metaltile_e_diff_mat', 'railfence_a_diff_mat',
                                         'roadmarker_b_diff_mat', 'roadmarker_c_diff_mat', 'roadmarker_d_diff_mat', 'tarmaccracks_a_diff_mat',
                                         'trafficcone_a_diff_mat')


# Chilly Castle (billyhatcher) - the PC environment, step 1 (owner, 2026-12-23: "Commit and begin billy hatcher"; analysis/chillycastle_model_survey.txt,
# Vita models 107 / PC 57). A snow village at night: PC moon kind 129, colour 0.11 0.231 0.882, 356 lamps, PC GI volume 288 KB. The weather goes by
# the lap on the PC (blizzard, moon 1; from lap 2's cave clear moonlight, moon 4; the cave its own fog) and the Vita keeps one: step 2. Not the
# pickups, boost pads, chevrons, gate, skies or moon.
_BH = lambda f, v, p, tail=b'': (b'%s.mb:se_%s%s.model' % (f, v, tail), b'%s.mb:se_%s%s.model' % (f, p, tail))
_BH_ANIM = [_BH(f, b'entity_' + e + l, b'entity_' + e + pl, b'|se_animator_%s|se_entity_%s' % (a_, m)) for f, e, l, pl, a_, m in (
    (b'icestalagmite_c_entity', b'root_icestalagmite_c', b'_lod2', b'', b'icestalagmite_c', b'icestalagmite_c'),
    (b'icestalagmite_c_entity', b'root_icestalagmite_c', b'_lod2', b'', b'icestalagmite_c', b'pillarchunkroof'),
    (b'icestalagmite_c_entity', b'root_icestalagmite_c', b'_lod2', b'', b'icestalagmite_c', b'pillarbreakup'),
    (b'icicle_a_entity', b'root_icicle_a', b'_lod2_vita', b'_lod2', b'icicle_a', b'icicle_a'),
    (b'snowman_a_exploding_a_entity', b'root_snowman_a_exploding', b'_lod2', b'', b'snowman_a_exploding', b'snowman_a_exploding'),
    (b'crystal_break_c_entity', b'crystals_break_c', b'_lod2', b'', b'crystals_break_c', b'crystals_break_c'),
    (b'icecarsmash_entity', b'root_icecarsmash', b'_lod1', b'', b'icecarsmash', b'icecarsmash_01'),
    (b'chickenvillager01', b'root_chickenvillager01', b'_lod2', b'', b'chickenvillager01', b'bantemmesh'),
    (b'chickenvillager02', b'root_chickenvillager02', b'_lod2', b'', b'chickenvillager02', b'rollymesh'),
    (b'chickenvillager03', b'root_chickenvillager03', b'_lod2', b'', b'chickenvillager03', b'chickmesh'),
    (b'chickvillager01', b'root_chickvillager01', b'_lod2', b'', b'chickvillager01', b'chickvillager01'),
    (b'chickvillager02', b'root_chickvillager02', b'_lod2', b'', b'chickvillager02', b'chickvillager02'),
    (b'chickvillager03', b'chickvillager03', b'_lod2', b'', b'chickvillager03', b'meshes'),
    (b'crow_cat', b'root_crowmesh', b'_lod2', b'', b'crowmesh', b'crowmesh'), (b'walrus', b'root_walrus', b'_lod2', b'', b'walrus', b'walrusmesh'),
    (b'flag_a_entity', b'root_flag_a', b'_lod2', b'', b'flag_a', b'flag'), (b'flag_b_entity', b'root_flag_b', b'_lod2', b'', b'flag_b', b'flag'),
    (b'flag_c_entity', b'root_flag_c', b'_lod2', b'', b'flag_c', b'flagmesh'), (b'flag_d_entity', b'root_flag_d', b'_lod2', b'', b'flag_a', b'group1'),
    (b'icecrystal_entity', b'root_icecrystal', b'_lod2', b'', b'icecrystal', b'icecrystal'),
    (b'icemachine_entity', b'root_icemachine', b'_lod3', b'', b'roter', b'mainrotor'))] + [
    (b'castletower_f_entity.mb:se_animator_castletower_f_wing_anim_lod2|se_entity_wing.model', b'castletower_f_entity.mb:se_animator_castletower_f_wing_anim|se_entity_wing.model')]
_BH_AREA = b'se_entity_%sbakeddefinition_assets_default_levels_billyhatcher_scenes_billyhatcher_area.mb_se_area_billyhatcher.model_10.37.37.5550.03.08.2011.3411509571_.model'
TRACK_PC_MODELS['billyhatcher'] = TRACK_PC_MODELS.get('billyhatcher', []) + _BH_ANIM + [
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    (_BH_AREA % b'afterburn_', _BH_AREA % b''),
    b'trees_vita_entity.mb:se_entity_root_trees_vita.model', b'se_entity_root_iceblock|se_animator_iceblock|se_entity_iceblock.model',
    b'whitesphere.mb:se_entity_root_whitesphere.model', b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
    _BH(b'snowman_a_entity', b'entity_root_snowman_a_lod2', b'entity_root_snowman_a_lod1'),
    _BH(b'castletower_f_entity', b'entity_root_castletower_f_lod3', b'entity_root_castletower_f'),
    _BH(b'icemachine_entity', b'entity_root_icemachine_lod3', b'entity_root_icemachine'),
    _BH(b'flag_d_entity', b'entity_root_flag_d_lod2', b'entity_root_flag_d')] + [
    _pc_model_name(r_) for r_ in pc_objects('billyhatcher')[0] if r_.type == vc.MODEL_TYPE]
PC_RIG_SWAP['billyhatcher'] = list(_BH_ANIM)
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR):  # (a night track: no lens flare)
    _s.add('billyhatcher')
AUTO_EXPOSURE_TRACKS.add('billyhatcher')  # (2026-12-23: the PC's, its key and range by place - gles_host bh_cave_frame)
RUNTIME_LIGHT_DEDUPE.add('billyhatcher')  # (357 Vita lamps, 356 PC ones)
BAKE_LOCAL_LIGHT.pop('billyhatcher', None)
TRACK_TONE['billyhatcher'] = (None, None, -2.0, None)  # (the lamps x 2, as the other PC night tracks; the fixed x 4 was for the Vita's bake)
# (tools/survey/pc_cutouts.py + the single models' _cat_ materials: every one 1-bit alpha, DXT1)
PC_TRACK_CUTOUT_OPAQUE['billyhatcher'] = ('bh_snow_man_diff_mat', 'castletowerflag_a_diff_mat', 'crowwing_diff_mat', 'mountainbackdrop_a_diff_mat',
                                          'mountainbackdrop_diff_mat', 'tree_b_diff_mat', 'tree_diff_mat', 'treebdrop_diff_mat', 'walrus_body_diff_mat',
                                          'walrus_eye_diff_mat')
SH_BOXES.pop('billyhatcher', None)  # (the cave's hand-set icy fill, 2026-11-28: the PC's GI volume lights it now)


# Adder's Lair (goldenaxe) - the PC environment, step 1 (owner, 2026-12-23: "Commit and begin Adders Lair"; analysis/adderslair_model_survey.txt, Vita
# models 94 / PC 52). A night storm: PC moon kind 129, colour 0.129 0.345 0.341, intensity 1.6, ambient 0.03 white, 233 lamps, PC GI volume 588 KB. The
# Vita draws the road as one piece (root_track, mobile's copy since 2026-11-26) with dropouts; the PC as thronemine_track plus one road per lap
# (PC_OBJECTS / PC_OBJECT_TAKE). The lava stays as the owner accepted it (MOBILE_LAVA_MODELS, 2026-11-03). Not the pickups, boost pads, gate or sky.
_GA = lambda f, v, p, tail=b'': (b'%s.mb:se_entity_%s%s.model' % (f, v, tail), b'%s.mb:se_entity_%s%s.model' % (f, p, tail))
_GA_ANIM = [_GA(f, r + l, r + pl, b'|se_animator_%s|%s' % (a_, m)) for f, r, l, pl, a_, m in (
    (b'drawbridge_entity', b'root_drawbridge', b'_lod2_vita', b'', b'drawbridge', b'se_entity_drawbridge|se_entity_drawbridge_l'),
    (b'drawbridge_entity', b'root_drawbridge', b'_lod2_vita', b'', b'drawbridge', b'se_entity_drawbridge|se_entity_drawbridge_r'),
    (b'lavamechanic_entity', b'root_lavamechanic', b'_lod3', b'', b'lavamechanic', b'se_entity_lavamechanic'),
    (b'rockfall_anim', b'root_rockfall', b'_lod2_vita', b'', b'rockfall', b'se_entity_rockfall'),
    (b'pendulum_entity', b'pendulum', b'_lod2_vita', b'', b'pendulum', b'se_locator_pivot|se_entity_pendulum'),
    (b'broken_track_section_for_lap_3', b'root_track_destruction', b'', b'', b'_track_destruction', b'se_entity__track_destruction'),
    (b'cauldronanim_entity', b'root_cauldron_a', b'_lod2', b'', b'cauldron_a', b'se_entity_cauldron_a'),
    (b'ga_raptor', b'ga_raptor', b'_lod2', b'', b'raptor', b'se_entity_ga_raptor_mesh'),
    (b'ah_thiefterrainref', b'littlethief', b'_lod2', b'', b'littlethief', b'se_entity_littlethief'),
    (b'minebucket_entity', b'root_minebucket', b'_lod2', b'_lod1', b'minebucket', b'se_entity_minebucket'),
    (b'thronefacade_c_entity', b'root_thronefacade_c', b'_lod1', b'', b'thronefacade_c', b'se_entity_thronefacade_c'),
    (b'volcano_rock_a', b'root_volcano_rock_a', b'', b'', b'volcano_rock_a', b'se_entity_volcano_rock_a'),
    (b'flightwisps_entity', b'root_flightwisps', b'_lod2', b'', b'wisps', b'se_entity_wisps'))]
_GA_BAKE = b'se_entity_%sbakeddefinition_assets_default_levels_goldenaxe_scenes_goldenaxe_%s_.model'
_GA_AREA = b'area.mb_se_area_goldenaxe.model_10.44.27.0710.29.07.2011.74214263'
TRACK_PC_MODELS['goldenaxe'] = TRACK_PC_MODELS.get('goldenaxe', []) + _GA_ANIM + [
    (b'se_entity_afterburn_bakeddefinition_environment.model', b'se_entity_bakeddefinition_environment.model'),
    (b'se_entity_afterburn_bakeddefinition_vegetation.model', b'se_entity_bakeddefinition_vegetation.model'),
    (_GA_BAKE % (b'afterburn_', _GA_AREA), _GA_BAKE % (b'', _GA_AREA)),
    (_GA_BAKE % (b'afterburn_', b'track.mb_se_entity_root_track.model_17.59.33.4670.17.10.2011.1327125463'),
     _GA_BAKE % (b'', b'track.mb_se_entity_root_track_se_entity_thronemine_track.model_12.25.46.2860.11.10.2012.1237003342')),
    b'towerwood_vita_entity.mb:se_entity_root_towerwood_vita.model', b'rock_a_entity.mb:se_entity_root_rock_a.model',
    b'decals:se_entity_decals_def_instances.model', b'se_entity_ristar|se_animator_ristar|se_locator_locator1|se_entity_hoverboard.model',
    _GA(b'lavamechanic_entity', b'root_lavamechanic_lod3', b'root_lavamechanic'), _GA(b'lavajump_entity', b'root_lavajump_lod2', b'root_lavajump'),
    _GA(b'throneinterior_f_entity', b'root_throneinterior_f_lod2', b'root_throneinterior_f')] + [
    _pc_model_name(r_) for r_ in pc_objects('goldenaxe')[0] if r_.type == vc.MODEL_TYPE]
PC_RIG_SWAP['goldenaxe'] = list(_GA_ANIM)
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR):  # (night: no lens flare)
    _s.add('goldenaxe')
AUTO_EXPOSURE_TRACKS.add('goldenaxe')  # (its sky is lit by the exposure alone: the picture's teal 0.08, up to x 3.5)
TONEMAP_PC_CURVE.add('goldenaxe')
PC_SKY_HDR['goldenaxe'] = {0x779dd45a: (0x779dd45a, 2.2, 1.0)}  # (the PC's float sky, linear light as Graveyard Gig's; the Vita's copy is 8-bit, 23 levels of teal)
RUNTIME_LIGHT_DEDUPE.add('goldenaxe')  # (234 Vita lamps, 233 PC ones)
BAKE_LOCAL_LIGHT.pop('goldenaxe', None)
TRACK_TONE['goldenaxe'] = (None, None, -2.0, None)  # (the lamps x 2, as the other PC night tracks)
# (tools/survey/pc_cutouts.py; + the mine buckets' chain)
PC_TRACK_CUTOUT_OPAQUE['goldenaxe'] = ('barrier_b_diff_mat', 'chaintiles_diff_mat', 'chaintile_mat', 'volcanomatte_diff_mat')
MOBILE_MODEL_SWAPS.pop('goldenaxe', None)  # (the PC's road now)
TEXTURE_RETARGET.pop('goldenaxe', None)  # (the Vita's cave materials, no longer drawn)


# Sunshine Tour (Vita / PC 'classic_d', runtime folder 'samba') - the PC environment, step 1 (owner, 2026-12-23: "commit adders lair and begin sunshine
# tour"; analysis/sunshinetour_model_survey.txt, Vita models 213 / PC 190). A street, a TV studio and a wrestling studio by day: PC sun 6.0 (1 0.835
# 0.522), PC GI volume 147 KB. The models by name in tools/sunshinetour_pc_models.py, 154 pairs, 136 animated (PC rigs). The three track pieces
# (classic_d_b / d / f) sit at the same 0.8 instance in both builds. Not the pickups, boost pads or the four skies.
import sunshinetour_pc_models
TRACK_PC_MODELS['classic_d'] = TRACK_PC_MODELS.get('classic_d', []) + sunshinetour_pc_models.MODELS
PC_RIG_SWAP['classic_d'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in TRACK_PC_MODELS['classic_d']
                                   if b'|' in (n[0] if isinstance(n, tuple) else n) and b'se_animator' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR,
           AUTO_EXPOSURE_TRACKS):
    _s.add('classic_d')
RUNTIME_LIGHT_DEDUPE.add('classic_d')
BAKE_LOCAL_LIGHT.pop('classic_d', None)
TRACK_TONE['classic_d'] = (None, None, -2.0, None)  # (the lamps x 2, as Samba Studios)
# (tools/survey/pc_cutouts.py: 1-bit alpha; the fountain's water and the wrestling side lights are blended)
PC_TRACK_CUTOUT_OPAQUE['classic_d'] = ('balloon_a_diff_mat', 'bongomouth_diff_mat', 'boothboard_diff_mat', 'boothboardpunch_diff_mat',
                                       'cactusfemalea_diff_mat', 'cactusmalea_diff_mat', 'cutehouse_diff_mat', 'estagealpha_diff_mat',
                                       'estageflag_diff_mat', 'exit_diff_mat', 'glasses_diff_mat', 'largeboard_d_diff_mat', 'signboard_diff_mat',
                                       'stagegrass_diff_mat', 'startingpoint_diff_mat1', 'triflags_diff_mat', 'tunneltiangmetal_d_diff_mat',
                                       'tunneltiangmetallow_diff_mat', 'tvbroad_diff_mat')
# (its studios' roof: the PC's se_entityshadow_shadowcaster is two closed boxes over them, x 579..1062 / z -345..91 and x 213..589 / z 404..802; the Vita's
# copy is one, over x -448..-25 / z 737..1186 where there is no track - race st1, 2026-12-23: the studios' floors sunlit in strips, dark on the PC, clip
# 1:49:15-1:49:45. The PC's in its place; its under-floor faces cannot shade the road)
# (at the PC's own placement, x 0.8 (_pc_shadow_chunks): over 100 % / 99 % of the wrestling / TV studio models and none of the streets - out/tmp/ring/cover.py. Shipped
# at x 1 first, races st2 - st5: the sun on half the studios' floors)
PC_SHADOW_MODELS['classic_d'] = {b'se_entityshadow_shadowcaster'}
VITA_SHADOWCASTER_OFF.add('classic_d')


# OutRun Bay (outrun) - the PC environment, step 1 (owner, 2026-12-24: "begin outrun bay"; analysis/outrun_model_survey.txt, Vita models 118 / PC 81). A seaside
# town and bay by day: PC sun 6.5 (0.984 0.839 0.553), no ambient light, PC GI volume 34 x 4 x 34. The sunny tracks' path, as Sky Sanctuary. The models by name
# in tools/outrun_pc_models.py, 55 pairs, 52 animated (PC rigs; the full-size PC boats, not their _lod2), + the PC's vegetation. Not the pickups, boost pads,
# chevrons, gate, clouds or the sky (its float sky approved 2026-11-18).
import outrun_pc_models
TRACK_PC_MODELS['outrun'] = TRACK_PC_MODELS.get('outrun', []) + outrun_pc_models.MODELS
PC_RIG_SWAP['outrun'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in outrun_pc_models.MODELS
                                if b'se_animator' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, FLARE_TRACKS, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR):
    _s.add('outrun')
BAKE_LOCAL_LIGHT.pop('outrun', None)
PC_SUN_FROM_INTENSITY.add('outrun')  # (the Vita-era 0.5 gave 0.065 a unit of the PC's intensity; Dragon Canyon, Shibuya and Temple Trouble, approved, 0.14)
PC_TRACK_CUTOUT_OPAQUE['outrun'] = tuple(n_ + '_diff_mat' for n_ in (  # (tools/survey/pc_cutouts.py; buildrail_a is soft, 47 % between, and stays blended)
    'buildrail_e', 'girlhair_e', 'gliderrider_a', 'malehair_a', 'malehair_b', 'microlights_a', 'palmtree_alpha', 'startgate_rope', 'trackblend_b',
    'yachtrailing_a', 'yachtrailing_b', 'yachtrope_a', 'yachtrope_b'))  # (their texture keys: gles_host kOrCutoutOpaqueKeys)
# (the sun and the sky light in the shaders' display values, so that level ground has the PC's linear light both in the sun and out of it: the PC GI volume's
# open-air level x 0.22 = 0.266 0.411 0.540, + the PC's sun 6.5 x 0.984 0.839 0.553 x 0.846 (its height), each / 5.97, ^(1 / 2.2). Before - the sun by its
# intensity, 0.989 0.920 0.761, the ambient 0.289 0.352 0.398 - the two added in display values gave the sand 7.2 6.0 3.1 for the PC's 5.4 3.8 1.7: pale)
SUNLIT_FLAT['outrun'] = ((0.243, 0.296, 0.335), (0.868, 0.743, 0.541))
# (the sky and the clouds: the front clouds' PC multiplier 5 5 6 over the Vita material's 3)
for _n, _own, _pc in (('assets/default/levels/outrun/scenes/outrun_blue_sky.mb:skyblue_diff_mat.material', (8.0, 8.0, 12.0), (8.0, 8.0, 12.0)),
                      ('materials/outrun/sega_clouds.dae:sega_clouds.material', (5.0, 5.0, 7.0), (5.0, 5.0, 7.0)),
                      ('materials/outrun/skyclouds_vita_static.dae:skyclouds_vita_static.material', (3.0, 3.0, 3.0), (5.0, 5.0, 6.0))):
    # (the sky draws through the runtime's glow path, saart_eml, which takes the PC's linear multiplier to display values itself: converted here too it came out at
    # 2.28 for 8 - owner, 2026-12-24, "sky and water still too dark". The clouds' constcolour shader does not: converted here (/ 1.3, the brightness setting) -
    # left linear they were flat white, tap 3874, "clouds lost detail")
    vc.MaterialContext.COLOUR_SCALE[_n] = tuple((p_ if 'skyblue' in _n else (p_ / 1.3) ** (1.0 / 2.2)) / o_ for p_, o_ in zip(_pc, _own))
TONEMAP_PC_ONLY.add('outrun')  # (key 0.5, range 0.08 - 0.2: the runtime's set_track)
AUTO_EXPOSURE_TRACKS.add('outrun')
# (the PC yachts' hulls: blinn_caustic_waterline_dns has no mobile counterpart and the nearest name was a flashing sign's, blinnunlit_animtickerpulse_dnse - the
# hull swung between its red 0.6 0.2 0.2 and white 1.2 1.2 2 every 1.7 s; owner, 2026-12-24: "some boats seem to pulse different colors". The same lit material
# without the PC's water light along the waterline, y -35.5 to -35)
PC_TRACK_SHADER_MAP['outrun'] = {'blinn_caustic_waterline_dns': 'blinn_dns'}
# (the boats only the PC has, on its own definitions: boat_a 1, yacht_f 1, yacht_h 2, yachtanim 2. No '|' in these keys: that would put the PC's
# in place of six Vita nodes)
PC_OBJECTS['outrun'] = (b'boat_a_entity.mb:se_entity_root_boat_a', b'yacht_f_entity.mb:se_entity_root_yacht_f', b'yacht_h_entity.mb:se_entity_root_yacht_h',
                        b'yachtanim_a_entity.mb:se_entity_root_yachtanim')
TRACK_PC_MODELS['outrun'] += [b'boat_a_entity.mb:se_entity_root_boat_a|se_animator_boat_a|se_entity_boat_a.model',
                              b'yacht_f_entity.mb:se_entity_root_yacht_f|se_animator_yacht_f|se_entity_yacht_f.model',
                              b'yacht_h_entity.mb:se_entity_root_yacht_h|se_animator_yacht_h|se_entity_yacht_h.model',
                              b'yacht_h_entity.mb:se_entity_root_yacht_h_lod2|se_animator_yacht_h|se_entity_yacht_h.model']


# Graveyard Gig (houseofthedead) - the PC environment, step 1 (owner, 2026-12-23: "sunshine tour complete. Set test track to graveyard gig and begin";
# analysis/graveyardgig_model_survey.txt, Vita models 129 / PC 102, every pair at the same place). A haunted mansion by night: PC moon 5.0 (0.114 0.231
# 0.882), ambient 0.03 (0.306 0 0.769), PC GI volume, exposure key 0.09 and range 0.1 - 10. The models by name in tools/graveyardgig_pc_models.py.
# Not the pickups, boost pads, gates, moon or sky model. Only on the PC: its pew zombies and pew, the eyes, the crowd's second row (PC_OBJECTS), the
# decals it hides on the 3DS (PC_STATIC_MODELS).
import graveyardgig_pc_models
PC_OBJECTS['houseofthedead'] = (b'root_pewzombie_a', b'root_pewzombie_b', b'pew_entity.mb:se_entity_root_pew', b'eye_entity.mb:se_entity_root_eye',
                                b'backrowzombief02', b'backrowzombiem02')
PC_STATIC_MODELS['houseofthedead'] = [(b'pc3dsdecals', b'decals:se_entity_bakeddefinition_hidden_for_3ds.model', 'world')]
TRACK_PC_MODELS['houseofthedead'] = TRACK_PC_MODELS.get('houseofthedead', []) + graveyardgig_pc_models.MODELS + [
    _pc_model_name(r_) for r_ in pc_objects('houseofthedead')[0] if r_.type == vc.MODEL_TYPE] + [(PC_STATIC_NAME % s_[0], s_[1]) for s_ in PC_STATIC_MODELS['houseofthedead']]
for _t, _m in PC_STATIC_MODELS.items():  # (each added model needs its PC pair: without it the Vita's whole environment, its template, ships over the PC's - Graveyard Gig,
    for _s in _m:                        # 2026-12-23: black walls flickering through)
        assert any(isinstance(n, tuple) and n[0] == PC_STATIC_NAME % _s[0] for n in TRACK_PC_MODELS.get(_t, [])), (_t, _s[0])
PC_RIG_SWAP['houseofthedead'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in graveyardgig_pc_models.MODELS
                                        if b'se_animator' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, TONEMAP_PC_CURVE, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR,
           AUTO_EXPOSURE_TRACKS, RUNTIME_LIGHT_DEDUPE, PC_UNLIT_LINEAR):  # (night: no lens flare)
    _s.add('houseofthedead')
PC_SKY_HDR['houseofthedead'] = {0x1615f964: (0xc927f946, 2.2, 1.0)}  # (the PC's float sky as it is; x 0.83 matched the Vita's copy)
# (the Vita-era settings, all set by eye against its bake: the hand-set night ambient and moon, their desaturation, brightness 1.6 / lamps x 32, half its bake)
SUNLIT_FLAT.pop('houseofthedead', None)
LIGHT_DESAT.pop('houseofthedead', None)
SUNLIT_PC_SUN['houseofthedead'] = 0.625  # (lamps = the PC's colour x intensity x 0.625 / 5 = 0.125, the runtime's pc_linear_lamps)
BAKE_LOCAL_LIGHT.pop('houseofthedead', None)
TRACK_TONE['houseofthedead'] = (None, None, -2.0, None)  # (the lamps x 2, as the other PC night tracks)
# (every _cat_ material with 1-bit alpha, and the chains; the window glass is blended)
PC_TRACK_CUTOUT_OPAQUE['houseofthedead'] = ('candle_diff_mat', 'chain_diff_mat', 'courtyardhedge_diff_mat', 'curtain_a_diff_mat', 'guitarstrings_diff_mat',
                                            'hod_sppoky_leaves_diff_mat', 'hotd_logo_diff_mat', 'metalfence_diff_mat', 'trackgrate_diff_mat', 'wings_mat',
                                            'zombiebob_diff_mat', 'zombiepete_diff_mat')
# (the indoor cells its moon never reaches. Direction: the PC light's third row, negated - the same rule gives Adder's Lair's known value)
DARK_CELLS['houseofthedead'] = (-0.71, 0.66, 0.23)
DARK_CELLS_FILL.add('houseofthedead')


# Dream Valley (nights) - the PC environment, step 1 (owner, 2026-12-23: "Set Nights to test and begin"; analysis/dreamvalley_model_survey.txt, Vita models
# 113 / PC 91). A valley by day and, through its doors, one dream zone a lap far below it: Gilwing's flowers, Puffy's rooms, Wizeman's ruins. PC sun 0.8
# (1 0.925 0.671), Wizeman's 0.35 (1 0.537 0.341), none in the other two; ambient, fog and sun by zone: the runtime's dv_zone_frame. The PC GI volume is
# 0 in all three zones (the lamps carry them). Exposure key 0.5, range 0.2 - 2.8. Models by name in tools/dreamvalley_pc_models.py (the five doors are
# five bakes on the Vita, one model on the PC, the same matrices). Not the pickups, rings, boost pads, gates, water, waterfalls, wisps or sky model.
# Only on the PC: the sun plants, the ruins' debris (PC_OBJECTS), eight plant bakes, a rock island, the decals (PC_STATIC_MODELS).
import dreamvalley_pc_models
PC_OBJECTS['nights'] = (b'root_gilsunplant', b'root_nightmarezone_pc')
PC_STATIC_MODELS['nights'] = [(b'gilplant_%02d' % i_, b'events:se_entity_bakeddefinition_gilplant_b_%s.model' % n_, 'world') for i_, n_ in enumerate(
    (b'3ds_hide01', b'3ds_hide02', b'3ds_hide03', b'3ds_hide05', b'3ds_hide06', b'3ds_hide07', b'3ds_hide08', b'hide_from_3ds'))] + [
    (b'gilrockisle', b'gilwing:se_entity_bakeddefinition_gilrockisland.model', 'world'), (b'pcdecalsdef', b'decals:se_entity_decals_def_instances.model', 'world')]
PC_STATIC_MODELS['nights'] = [(n_[0].ljust(11, b'x'),) + n_[1:] for n_ in PC_STATIC_MODELS['nights']]  # (11 letters, as 'environment')
TRACK_PC_MODELS['nights'] = TRACK_PC_MODELS.get('nights', []) + dreamvalley_pc_models.MODELS + [
    _pc_model_name(r_) for r_ in pc_objects('nights')[0] if r_.type == vc.MODEL_TYPE] + [(PC_STATIC_NAME % s_[0], s_[1]) for s_ in PC_STATIC_MODELS['nights']]
PC_RIG_SWAP['nights'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in dreamvalley_pc_models.MODELS
                                if b'se_animator' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, TONEMAP_PC_CURVE, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR,
           AUTO_EXPOSURE_TRACKS, RUNTIME_LIGHT_DEDUPE, PC_UNLIT_LINEAR):  # (no lens flare: none in the clip, 6156 - 6470 s)
    _s.add('nights')
# (the Vita-era settings, set by eye against its bake: the flat ambient / sun, brightness 1.0 / lamps x 8, no lamp shoulder, the water's depth 1/150)
# (the flat pair now only reaches what is not lit in linear light. From the PC's data, in the shaders' display units (x 2): its volume over the road, 0.26 0.47
# 0.20, and that with the sun)
SUNLIT_FLAT['nights'] = ((0.271, 0.355, 0.241), (0.199, 0.154, 0.160))
PC_LAMP_K['nights'] = 0.125  # (the runtime's pc_linear_lamps)
LAMP_BYPASS.discard('nights')
PCWATER_DEPTH_SCALE.pop('nights', None)
TRACK_TONE['nights'] = (None, None, -2.0, None)  # (the lamps x 2, as the other linear-light tracks)
# (the glowing plants and Wizeman, blinnunlit_dnse, as on Sky Sanctuary: the fallback blinn_dns has no emission; the ground plants, swayingblinn_dns: the
# fallback was the camera-facing one)
PC_TRACK_SHADER_MAP['nights'] = {'blinnunlit_dnse': 'blinnunlit_animticker_dnse', 'swayingblinn_dns': 'swayingblinnsinglesided_dns',
                                 'snow_ddns': 'detailblinn_ddnns'}
# (the plants and Wizeman do not move on the PC: blinnunlit_dnse has no gAnimParams; the stand-in's template stepped their textures 5 times a second - owner,
# 2026-12-27: "textures on objects in Nights are animated for some reason")
PC_TRACK_STILL_TICKERS['nights'] = ('blinnunlit_dnse',)
# (the snow, snow_ddns: a blue-grey second texture over it at 0.6 - half the light, bluer - that the fallback blinn_dns has no slot for: white; its noise map, which
# bends the normal on the PC too, as the detail normal. The PC's glitter is left out)
PC_TRACK_SLOT_ALIASES['nights'] = {'gReflectionLitSphereTexture': ('gReflectionTexture',), 'gDetailNormalTexture': ('gNoiseTexture',)}
# (the far sky, the Vita's copy of the PC's c086afdb: 2.7 8 12, linear, as track_pc_shine's nights_sky_*.)
vc.MaterialContext.COLOUR_SCALE['nights_sky_a_diff_mat.material'] = tuple((x_ / NIGHTS_SKY_UNITS) ** (1.0 / 2.2) / x_ for x_ in (2.7, 8.0, 12.0))
# (the Vita's skycentre, the sky at 2.7 8 12 about the valley, is not in the PC's scene, which has its middle part in the valley's bake: the same 72 vertices, so
# the same depth, white over it. Its material made invisible by its blend, race nt6, left it white: its triangles are taken out. {model: (index bytes at, indices)})
MODELS_WITHOUT_TRIANGLES['nights'] = {0xd3025247: (2592, 396)}
# (tools/survey/pc_cutouts.py: all three 1-bit alpha)
PC_TRACK_CUTOUT_OPAQUE['nights'] = ('gillanemone_a_diff_mat', 'treeleaves_a_diff_mat', 'treeleaves_c_diff_mat')
# (the ground under the valley's overhanging land: no sun. The real-time shadows stay off - owner, 2026-11-27: "disable real time shadows on Nights". The PC's
# casters: its environment. The three zones are left out: two have no sun, Wizeman's comes from another side)
DARK_CELLS['nights'] = (-0.364, 0.834, -0.416)
DARK_CELLS_ONLY['nights'] = re.compile('bakeddefinition_environment')
# Egg Hangar (classic_c; Death Egg) - the PC environment, step 1 (owner, 2026-12-24: "after that nights is complete. begin death egg";
# analysis/egghangar_model_survey.txt, Vita models 204 / PC 161, the pairs at the same places). A dark space station: PC moon 1.2 (0.18 0.518 0.878), ambient
# 0.045 (0 0.294 0.769), 287 coloured lamps, PC GI volume 500 KB, exposure key 0.15 and range 0.1 - 9. The models by name in tools/egghangar_pc_models.py.
# Not the pickups, boost pads, chevrons, lasers, electric arcs, planet or sky (the same meshes on both). Only on the PC: four of the small ships and an
# engine jet (step 2; owner: "do the ships too in one build"), hung on the Vita's ship rig, root_spaceship_lod2, which has the PC's skeleton and animation; the jet's
# entity is on the Vita too, without its model.
import egghangar_pc_models
PC_OBJECTS['classic_c'] = (b'|ship_follow|', b'|ship_follow1|', b'|ship_follow4|', b'|ship_follow6|')
PC_OBJECT_ALIAS['classic_c'] = {0x8ff4d7f2: 0x2e429f22, 0xd7d0cabf: 0x6bb596ef}  # (its entity, its skeleton)
PC_OBJECT_MODELS['classic_c'] = {0x52c58163: 0xa9db49d3}  # (eggdestroyerjet16)
TRACK_PC_MODELS['classic_c'] = TRACK_PC_MODELS.get('classic_c', []) + egghangar_pc_models.MODELS + [
    _pc_model_name(r_) for r_ in pc_objects('classic_c')[0] if r_.type == vc.MODEL_TYPE]
PC_RIG_SWAP['classic_c'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in egghangar_pc_models.MODELS
                                   if b'se_animator' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, TONEMAP_PC_CURVE, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR,
           AUTO_EXPOSURE_TRACKS, RUNTIME_LIGHT_DEDUPE, PC_UNLIT_LINEAR):  # (in space: no lens flare)
    _s.add('classic_c')
SUNLIT_PC_SUN['classic_c'] = 0.625
PC_LAMP_K['classic_c'] = 0.125  # (the runtime's pc_linear_lamps; not from the moon: 1.2 in the live folder, 2.0 in the dropped copy)
BAKE_LOCAL_LIGHT.pop('classic_c', None)
TRACK_TONE['classic_c'] = (None, None, -2.0, None)  # (the lamps x 2, as the other PC night tracks)
# (tools/survey/pc_cutouts.py: the two with 1-bit alpha; the glows, the lightning and the energy ball are blended)
PC_TRACK_CUTOUT_OPAQUE['classic_c'] = ('doomeggneedlemgrill_diff_mat', 'ffeasymetalroad_a_diff_mat')
DARK_CELLS_BOX['classic_c'] = (-510, -240, -840, 640, 90, 270)  # (its road and 45 units about it)
DARK_CELLS_ONLY['classic_c'] = re.compile('bakeddefinition_environment|classic_c_track|secondroutejump')  # (not the ships, thousands of units out)
DARK_CELLS['classic_c'] = (-0.152, 0.553, 0.819)  # (the cells its moon never reaches; the PC light's third row, negated)
# Race of Ages (allstarfinale) - the PC environment, step 1 (owner, 2026-12-24: "begin work on Race of Ages"; analysis/raceofages_model_survey.txt, Vita models 104 /
# PC 67). A neon city at night: PC sun 2.0 (0.91 0.251 0.243), ambient 0.1 (0.627 0.812 1), 3 lamps, PC GI volume 35 x 18 x 35, exposure key and range the PC's.
# PC clip 9992 - 10336 s. The models by name in tools/raceofages_pc_models.py. Not the pickups, pads, chevrons, transform gates, map or sky.
# Only on the PC, added on the nodes both have: the road's start / end and water road (one piece on the Vita, blanked), the arches with their light bars (the Vita's
# gantries blanked: they hold the collision), the blimps, two more Segatas.
import raceofages_pc_models
PC_OBJECTS['allstarfinale'] = (b'|se_entity_road_startend.model', b'|se_entity_waterroad.model', b'|se_entity_roadgantryarch.model', b'root_blimp_c|', b'sagata_a_pc.model',
                               b'sagata_b_pc.model') + tuple(b'se_entity_root_%s_pc.model' % c_ for c_ in (b'ggg', b'rgg', b'ggr', b'grg', b'grr', b'rgr', b'rrg'))
MODELS_BLANKED['allstarfinale'] = {0xcd17e1bf, 0xce99db8b}  # (se_entity_allstarfinale, roadgantry_a_lod3)
TRACK_PC_MODELS['allstarfinale'] = TRACK_PC_MODELS.get('allstarfinale', []) + raceofages_pc_models.MODELS + [
    _pc_model_name(r_) for r_ in pc_objects('allstarfinale')[0] if r_.type == vc.MODEL_TYPE]
PC_RIG_SWAP['allstarfinale'] = sorted({(n[0] if isinstance(n, tuple) else n).split(b'|', 1)[1] for n in raceofages_pc_models.MODELS
                                       if b'se_animator' in (n[0] if isinstance(n, tuple) else n)})
for _s in (GI_TRACKS, PC_SKY_GI, FOLIAGE_PC_KEYS, PC_SPEC_MAP_TRACKS, TONEMAP_PC_KEY, TONEMAP_PC_CURVE, PC_PVS_TRACKS, PC_PVS_ANIMATOR_GROUPS, PC_SUN_COLOUR,
           AUTO_EXPOSURE_TRACKS, RUNTIME_LIGHT_DEDUPE, PC_UNLIT_LINEAR):  # (night: no lens flare)
    _s.add('allstarfinale')
TONEMAP_PC_BLOOM.add('allstarfinale')  # (the PC's 200 / 0.5 for the Vita's 160 / 0.8)
TONEMAP_PC_BRIGHT.add('allstarfinale')  # (the PC's 1.0; the Vita's 0.9)
SUNLIT_PC_SUN['allstarfinale'] = 0.625
PC_LAMP_K['allstarfinale'] = 0.125  # (the runtime's pc_linear_lamps)
BAKE_LOCAL_LIGHT.pop('allstarfinale', None)
TRACK_TONE['allstarfinale'] = (None, None, -2.0, None)  # (the lamps x 2, as the other PC night tracks)
# (no DARK_CELLS: its red sun does light the road. The PC's shadow-only model, se_entityshadow_bakeddefinition_environment, is over none of 300 road points;
# the environment's painted sky, skypixels_a, is over all of them and made every cell dark - out/tmp/ra/rays.py)
for _t, _m in PC_STATIC_MODELS.items():
    for _s in _m:
        assert len(_s[0]) == len(b'environment') and any(isinstance(n, tuple) and n[0] == PC_STATIC_NAME % _s[0] for n in TRACK_PC_MODELS.get(_t, [])), (_t, _s[0])
#  # (+ Ocean View again 2026-12-16: its racers' GI)
#  # (Ocean View / AfterBurner out 2026-12-16: their 2026-12-09 state)
#  # (the PC's room light on the PC-environment tracks - analysis/pc_gi.md, 2026-12-13)


def gi_file(track):
    import sh_grid
    r = next((r for r in vita_sources(track) if r.type == 0x08178833), None)
    if r is None:
        return None
    g = sh_grid.GiVolume(bytes(r.payload))
    samples = [list(q) for q in g.samples]
    roofs = GI_FILL_OPEN_AIR.get(track)
    if roofs:
        # the never-baked points (exactly zero: the north half of Samba Studios' volume) in the open air filled with the volume's open-air
        # sample (its flat-term 75th percentile, as the sky hue); points with a PC shadow-only roof straight above kept (owner, 2026-12-19:
        # the intro's exposure "was fine before we implemented GI" - the empty points darkened the open start area too, its shade near black,
        # the exposure up; the studios / moon set, under the kong roofs and the moon box, dark as approved)
        lumq = lambda q: 0.3 * q[3] + 0.59 * q[7] + 0.11 * q[11]
        lit = sorted((lumq(q), q) for q in samples if lumq(q) > 0.01)
        open_air = list(lit[len(lit) * 3 // 4][1])
        saved = dict(PC_SHADOW_MODELS)
        PC_SHADOW_MODELS[track] = set(roofs)
        try:
            tris = []
            for verts, idx in _pc_shadow_chunks(track):
                for t in range(0, len(idx), 3):
                    tris.append((verts[idx[t]], verts[idx[t + 1]], verts[idx[t + 2]]))
        finally:
            PC_SHADOW_MODELS.clear(); PC_SHADOW_MODELS.update(saved)
        boxes = []
        sc = track_shadowcasters_file(track)
        if sc and sc[:4] == b'SHC1':
            n_, o_ = struct.unpack_from('<I', sc, 4)[0], 8
            for _ in range(n_):
                nv, ni = struct.unpack_from('<2I', sc, o_); o_ += 8
                P = [struct.unpack_from('<3f', sc, o_ + 12 * i) for i in range(nv)]
                o_ += 12 * nv + 2 * ni + (2 if ni % 2 else 0)
                if nv == 8:
                    boxes.append([min(p[a] for p in P) for a in range(3)] + [max(p[a] for p in P) for a in range(3)])

        def roofed(x, y, z):
            if any(b[0] <= x <= b[3] and b[1] <= y <= b[4] and b[2] <= z <= b[5] for b in boxes):
                return True
            for a, b, c in tris:
                if max(a[1], b[1], c[1]) <= y:
                    continue
                d = (b[2] - c[2]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[2] - c[2])
                if abs(d) < 1e-9:
                    continue
                l1 = ((b[2] - c[2]) * (x - c[0]) + (c[0] - b[0]) * (z - c[2])) / d
                l2 = ((c[2] - a[2]) * (x - c[0]) + (a[0] - c[0]) * (z - c[2])) / d
                if l1 >= 0 and l2 >= 0 and l1 + l2 <= 1 and l1 * a[1] + l2 * b[1] + (1 - l1 - l2) * c[1] > y:
                    return True
            return False
        filled = kept = 0
        for iy in range(g.ny):
            for iz in range(g.nz):
                for ix in range(g.nx):
                    q = samples[(iy * g.nz + iz) * g.nx + ix]
                    if any(v != 0.0 for v in q):
                        continue
                    if roofed(g.min[0] + ix * g.cell, g.min[1] + iy * g.cell, g.min[2] + iz * g.cell):
                        kept += 1
                    else:
                        samples[(iy * g.nz + iz) * g.nx + ix] = list(open_air)
                        filled += 1
        print('GI volume %s: %d never-baked points in the open air filled with the open-air sample, %d under a roof kept' % (track, filled, kept))
    out = bytearray(b'GIV1') + struct.pack('<4f3I', g.min[0], g.min[1], g.min[2], float(g.cell), g.nx, g.ny, g.nz)
    for smp in samples:
        out += struct.pack('<12f', *smp)
    # 'MDL1' + count + the scene's model hashes (analysis/pc_gi.md: the runtime lights the track's own models - world, props - from the
    # volume, never the racers / karts, which come from other scenes)
    hs = {r.name_hash for r in vita_sources(track) if r.type == vc.MODEL_TYPE}
    if track in PC_EXTRA_MODELS:  # (+ the PC-only models added through stand-ins - add_pc_extra_models)
        old_, pairs_ = PC_EXTRA_MODELS[track]
        hs |= {vc.fnv1('assets/default/levels/%s/scenes/%s.model' % (track, si.decode())) for si, _ in pairs_}
    hs |= pc_static_hashes(track)
    # (+ the PC's own objects, add_pc_objects - owner, 2026-12-23, Adder's Lair: "ground still teal", "light is missing from that road altogether": the
    # road by the skeleton is the PC's se_entity_lap_02, not in the Vita scene, so it took the game's raw ambient - no moon, shadows or lamps)
    if track in ('goldenaxe', 'houseofthedead', 'nights', 'classic_c', 'allstarfinale', 'outrun'):
        hs |= {PC_OBJECT_MODELS.get(track, {}).get(r.name_hash, r.name_hash) for r in pc_objects(track)[0] if r.type == vc.MODEL_TYPE}
    hs = sorted(hs)
    out += b'MDL1' + struct.pack('<I%dI' % len(hs), len(hs), *hs)
    return bytes(out)


# The PC racers' normal maps (owner, 2026-12-08: Sonic's car - the bumper "very sharp on ours while on pc it looks like a soft mesh", the
# headlight outline "painted on"): the PC cars are normal-mapped (sonicvehiclesb_norm ...), pc_model.upgrade_scene drops them (the mobile
# kart shaders have no slot). data/hd/saartplus/normals/_racers.bin, NRM3 as the tracks': each PC racer material's _diff textures (keyed
# as shipped: pc_model.pc_texture's level 0) paired with its _norm; the runtime merges it into every track's pairs (gles_host parse_nrm)
# and bends the kart shaders' normal (patch_kart_nm_fs).
def racer_normals_file():
    import pc_model
    texs, tindex, pairs = [], {}, {}

    def norm_index(r):
        d = r.gpu
        if r.name_hash in tindex:
            return tindex[r.name_hash]
        tindex[r.name_hash] = -1
        if d[:4] != b'DDS ' or d[84:88] != b'DXT5':
            return -1
        hh, w = struct.unpack_from('<2I', d, 12)
        mips = max(1, struct.unpack_from('<I', d, 28)[0])
        n = sum(((max(w >> m, 1) + 3) // 4) * ((max(hh >> m, 1) + 3) // 4) * 16 for m in range(mips))
        if 128 + n > len(d):
            return -1
        texs.append(struct.pack('<5I', w, hh, mips, 1, n) + d[128:128 + n])
        tindex[r.name_hash] = len(texs) - 1
        return tindex[r.name_hash]
    for racer, folder in [(r_, f_) for r_ in sorted(PC_RACERS) for f_ in ('localcharacters', 'characters')]:  # (the player's scene too)
        try:
            pc = vc.read_scene(vita_pack.read_file(PC, '%s/%s/%s.cpu.spc' % (folder, racer, racer)), vita_pack.read_file(PC, '%s/%s/%s.gpu.spc' % (folder, racer, racer)))
        except (OSError, KeyError, ValueError, TypeError):
            continue
        ptex = {r.name_hash: r for r in pc if r.type == vc.TEXTURE_TYPE}
        nm = lambda h: (re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(ptex[h].payload)).group(1).decode()
                        if h in ptex and re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(ptex[h].payload)) else '')
        for m in pc:
            if m.type != vc.MATERIAL_TYPE:
                continue
            hs = [struct.unpack_from('<I', m.payload, o)[0] for o, i in sorted(m.fixups) if i >> 4 == vc.TEXTURE_TYPE]
            norms = [h for h in hs if nm(h).endswith('_norm') and 'blanknormal' not in nm(h)]
            diffs = [h for h in hs if nm(h).endswith('_diff')]
            if not norms or not diffs:
                continue
            a = norm_index(ptex[norms[0]])
            if a < 0:
                continue
            for h in diffs:
                try:
                    t = pc_model.pc_texture(ptex[h])
                except (ValueError, KeyError, struct.error):
                    continue
                w0 = struct.unpack_from('<16I', t.payload)
                k = texture_key(t.gpu, w0[3], w0[4], _level0(w0[6], w0[3], w0[4]))
                if k is not None and k not in pairs:
                    pairs[k] = a
    if not pairs:
        return None
    print('racer normal maps: %d textures, %d colour pairs' % (len(texs), len(pairs)))
    xf = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    return (b'NRM3' + struct.pack('<I', len(texs)) + b''.join(texs) + struct.pack('<I', len(pairs)) +
            b''.join(struct.pack('<I3i8f', k, a, -1, -1, *xf) for k, a in sorted(pairs.items())))


WAKE_FILE = 'data/hd/saartplus/wake.bin'


def write_wake(tz):
    """The boats' wake picture for the PC water (runtime/gl_pcwater.cpp, 2026-12-26): the PC's GenericBoatTrail textures in one RGBA8
    picture - R, G the ripple normal (watertrail_b_norm alpha, green, as the PC's TrailNormal reads it), B the foam's opacity
    (watertrail_b_diff alpha). 'WAK1', u32 size, the pixels."""
    if not os.path.isdir(PC):
        return
    pc = vc.read_scene(vita_pack.read_file(PC, 'genericfx/genericfx.cpu.spc'), vita_pack.read_file(PC, 'genericfx/genericfx.gpu.spc'))
    im = {}
    for k in ('diff', 'norm'):
        name = b'watertrail_b_%s.tga.texture' % k.encode()
        im[k] = _dds_rgba(next(r.gpu for r in pc if r.type == vc.TEXTURE_TYPE and name in r.payload), 'the wake picture')
    (w, h, _, norm), (w2, h2, _, diff) = im['norm'], im['diff']
    if w != h or (w, h) != (w2, h2):
        raise SystemExit('the wake pictures are %d x %d and %d x %d' % (w, h, w2, h2))
    px = bytearray(b'\xff' * (w * h * 4))
    px[0::4], px[1::4], px[2::4] = norm[3::4], norm[1::4], diff[3::4]
    tz.writestr(zipfile.ZipInfo(WAKE_FILE), b'WAK1' + struct.pack('<I', w) + bytes(px), compress_type=zipfile.ZIP_STORED)
    print('wake picture: %d x %d' % (w, h))


def write_tuning(tz, tracks):
    write_wake(tz)
    rn = racer_normals_file()
    if rn:
        tz.writestr(zipfile.ZipInfo(NORMALS_DIR + '_racers.bin'), rn, compress_type=zipfile.ZIP_STORED)
    for t in tracks:
        if t in GI_TRACKS:
            d = gi_file(t)
            if d:
                # (under the runtime folder name, as tuning_files - 2026-12-18: Samba Studios' was written as gi/samba.bin, the runtime reads
                # gi/classic_d.bin: never loaded, its GI-world ambient without the volume; 'samba' is Sunshine Tour's folder)
                folder = (TRACK_REPLACES.get(t, (t,))[0] if t in TRACK_REPLACES else TRACK_RENAMES.get(t, t)).lower()
                tz.writestr(zipfile.ZipInfo('data/hd/saartplus/gi/%s.bin' % folder), d, compress_type=zipfile.ZIP_STORED)
                print('GI volume:', t, '->', folder, len(d), 'bytes')
    hits, kinds = 0, {}
    prepare_tuning(tracks)
    for t in tracks:
        files, hit = tuning_files(t)
        hits += hit
        for name, data in files.items():
            tz.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_STORED)
            kinds[name.split('/')[3]] = kinds.get(name.split('/')[3], 0) + 1
            if '/sunlit/' in name:
                mode, = struct.unpack_from('<I', data, 4)
                vals = struct.unpack_from('<8f', data, 8)
                print('run-time sun:', name.split('/')[-1][:-4], 'full' if mode == 1 else 'hybrid',
                      ('ambient %.2f %.2f %.2f sun %.2f %.2f %.2f, %d PC lights' % (vals[:6] + struct.unpack_from('<I', data, 40))) if mode == 1
                      else 'share %.2f' % vals[7])
    print('tuning files: %s; %d of %d tracks from the cache' % (', '.join('%s %d' % kv for kv in sorted(kinds.items())), hits, len(tracks)))


def write_tune_stamp(tz):
    import subprocess
    import time
    try:
        rev = subprocess.run(['git', '-C', ROOT, 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True).stdout.strip()
    except OSError:
        rev = '?'
    tz.writestr(zipfile.ZipInfo(TUNE_STAMP), ('built %s from %s' % (time.strftime('%Y-%m-%d %H:%M'), rev)).encode(),
                compress_type=zipfile.ZIP_STORED)


# the scene build's run-time tables that the full build writes into the tuning zip (track_files: flare/, layers/) - carried over by a
# --tune rebuild (2026-12-16: every --tune since 16:22 dropped them - '[addon] not found: data/hd/saartplus/flare/afterburner.bin', the
# lens flare gone on every track)
TUNE_CARRY = ('data/hd/saartplus/flare/', 'data/hd/saartplus/layers/')


def write_tune_zip(tracks):
    carry = {}
    if os.path.exists(TUNE_ZIP):
        with zipfile.ZipFile(TUNE_ZIP) as old:
            carry = {n: old.read(n) for n in old.namelist() if n.startswith(TUNE_CARRY)}
    with zipfile.ZipFile(TUNE_ZIP, 'w', zipfile.ZIP_STORED) as tz:
        for n, d in carry.items():
            tz.writestr(n, d)
        print('tuning zip: %d scene-build tables carried over (flare / layers)' % len(carry))
        write_tuning(tz, tracks)
        write_tune_stamp(tz)
    print('wrote', TUNE_ZIP, os.path.getsize(TUNE_ZIP), 'bytes')


def main(argv):
    args = argv[1:]
    tracks = [a.split('=', 1)[1] for a in args if a.startswith('--tracks=')]
    tracks = tracks[0].split(',') if tracks else NEW_TRACKS
    racers = [a for a in args if not a.startswith('--')] or RACERS
    global ONLY_TRACK
    only = [a.split('=', 1)[1] for a in args if a.startswith('--only=')]
    if only:
        ONLY_TRACK = only[-1]
        print('test-track build: %s converted, the other tracks from their newest cache entries' % ONLY_TRACK, flush=True)
    if '--tune' in args:  # the tuning files only (seconds): out/SAARTplus_tune.zip - before the scene converter's set-up
        mark('start')
        write_tune_zip(tracks)
        mark('tuning zip')
        return 0
    conv = vc.SceneConverter()
    force_capsule_glass(conv)
    os.makedirs(os.path.join(ROOT, 'out'), exist_ok=True)
    out = os.path.join(ROOT, 'out', 'SAARTplus.zip')
    single = '--single' in args
    tz = None if single else zipfile.ZipFile(TUNE_ZIP, 'w', zipfile.ZIP_STORED)
    if single and os.path.exists(TUNE_ZIP):
        os.remove(TUNE_ZIP)  # one zip: a stale tuning zip must not shadow it on the phone (copy step below)
    progression = {}  # GP / World Tour tables written (character unlock routes and star total for add_economy)
    import zipcache
    mark('start')
    _track_code_key(), _racer_code_key()  # both keys before any conversion fills the module caches
    mark('cache keys')
    with zipcache.CachedZip(out, 'w', zipfile.ZIP_DEFLATED, os.path.join(ROOT, 'out', 'cache', 'zip_entries')) as z:
        write_gamedata_patches(z)  # (in the add-on: the game reads its own files from there only. Until 2026-12-28 in the tuning zip, without effect)
        hits = 0
        for r in racers:
            for folder in ('characters', 'localcharacters'):  # localcharacters: the player's racer (see the stock racers below)
                kind = 'local' if folder == 'localcharacters' and r in PC_RACERS else 'race'
                cpu, gpu, hit = cached_scene_files(conv, 'racers/%s/%s.mux.svt' % (r, r), r, kind)
                hits += hit
                z.writestr('data/hd/data/%s/%s/%s.etc.cpu.sao' % (folder, r, r), cpu)
                z.writestr('data/hd/data/%s/%s/%s.etc.gpu.sao' % (folder, r, r), gpu)
            cpu, gpu, hit = cached_scene_files(conv, 'fecharacters/%s_fe/%s_fe.mux.svt' % (r, r), r, 'fe')
            hits += hit
            z.writestr('data/hd/data/fecharacters/%s_fe/%s_fe.etc.cpu.sao' % (r, r), cpu)
            z.writestr('data/hd/data/fecharacters/%s_fe/%s_fe.etc.gpu.sao' % (r, r), gpu)
        print('new racers: %d scenes, %d from the cache' % (2 * len(racers), hits))
        mark('new racers')
        hits = 0
        for r in STOCK_RACERS_FROM_VITA:
            paths = stock_racer_paths(r)
            for kind, vpath in (('race', 'racers/%s/%s.mux.svt' % (r, r)), ('fe', 'fecharacters/%s_fe/%s_fe.mux.svt' % (r, r))):
                if not paths[kind]:
                    raise SystemExit('%s: no mobile %s files' % (r, kind))
                # GameDataLoader::LoadCharacterFromOneFile: with one local player the human's racer comes from localcharacters\,
                # the others from characters\ (all of them from localcharacters\ when every racer is AI)
                variants = [(kind, paths[kind])]
                if kind == 'race' and r in PC_RACERS:
                    variants = [('race', [n for n in paths[kind] if '/localcharacters/' not in n.lower()]),
                                ('local', [n for n in paths[kind] if '/localcharacters/' in n.lower()])]
                for variant, names in variants:
                    cpu, gpu, hit = cached_scene_files(conv, vpath, r, variant)
                    hits += hit
                    for n in names:
                        z.writestr(n, cpu)
                        z.writestr(n.replace('.etc.cpu.sao', '.etc.gpu.sao'), gpu)
        print('stock racers from the Vita: %d scenes, %d from the cache' % (2 * len(STOCK_RACERS_FROM_VITA), hits))
        mark('stock racers (Vita models)')
        for name, data in ryo_pc_scenes(conv).items():
            z.writestr(name, data)
        mark('Ryo (PC models over mobile)')
        jobs = [int(a.split('=', 1)[1]) for a in args if a.startswith('--jobs=')]
        prepare_tracks(conv, tracks, jobs[0] if jobs else TRACK_JOBS)
        mark('track conversion')
        for t in tracks:
            files, cached = cached_track_files(conv, t)
            for name, data in files.items():
                # (the scene build's run-time tables - layers/<folder>.bin - in the tuning zip, which goes to the phone every time: owner's
                # session 2026-12-08 ran with an older SAARTplus.zip, '[addon] not found: data/hd/saartplus/layers/afterburner.bin')
                (tz if tz is not None and not single and name.startswith('data/hd/saartplus/') else z).writestr(name, data)
            print(t, 'track', 'from cache' if cached else 'converted')
        write_tuning(z if single else tz, tracks)
        mark('tracks written + run-time lights')
        for name, data in vita_capsules(conv).items():  # the Vita's 3D item capsules
            z.writestr(name, data)
        for name, data in pc_weapons(conv).items():  # the PC's items
            z.writestr(name, data)
        mark('capsules, items')
        if tracks:
            # card / difficulty-screen pictures for the tracks whose mobile rows have none (tools/ui_tracks.py)
            import layout_learn
            cards, card_rows = ui_tracks.build(layout_learn.obb(), [t for t in ui_tracks.TRACKS if t in tracks],
                                               gp_alt_pictures())
            for name, data in cards.items():
                write_ui(z, name, data)
            print('track pictures:', sorted(card_rows), len(cards), 'language files')
            tracks_dat = set_column(TRACKS_DAT, [TRACK_RENAMES.get(t, t) for t in tracks if t not in TRACK_REPLACES],
                                    'AvailableInFrontEnd', 1, merge_rows(card_rows, swapped_pictures(tracks)))
            z.writestr(TRACKS_DAT, tracks_dat)
            for name, data in console_gp_cups(tracks_dat).items():  # the console Grand Prix cups (console_gp_cups)
                z.writestr(name, data)
                if name.startswith(GP_DAT.split('%')[0]) and data:
                    progression[name] = data
            loc = lambda t: TRACK_REPLACES[t][0] if t in TRACK_REPLACES else TRACK_RENAMES.get(t, t)
            tests = [(ev, {'Location': loc(t), 'EventUnlocked': 1, START_VEHICLE: track_start_vehicle(loc(t))})
                     for ev, t in WT_TRACK_TESTS if t in tracks]
            if WT_TEST_UNLOCK_ALL:  # every event unlocked (the test events' own values kept)
                import ssrt as _ssrt
                named = {n for n, v in tests}
                all_rows = [r.name.decode() for r in _ssrt.parse_all(layout_learn.obb().read(WORLDTOUR_DAT))[1][0][0].rows]
                tests = tests + [(n, {'EventUnlocked': 1}) for n in all_rows if n not in named]
            if WT_CONSOLE:  # the console chapters on the pamphlets (console_world_tour); the old test slots are gone
                wt = console_world_tour()
                for name, data in wt_mode_files(conv).items():
                    z.writestr(name, data)
                if WT_TEST_UNLOCK_ALL:
                    wt = wt_unlock_all(wt)
                wt, tuning = event_tuning(wt)
                wt = wt_payouts(wt)
                wt, tuning = mobile_tour(wt, tuning)
                tuning = shorter_limits(tuning)
                for name, data in tuning.items():
                    z.writestr(name, data)
                z.writestr(WORLDTOUR_DAT, wt)
                progression[WORLDTOUR_DAT] = wt
            else:
                z.writestr(WORLDTOUR_DAT, set_wt_events(tests, WT_OPEN_CHAPTERS))
            print('World Tour test events:', [(ev, v['Location'], v[START_VEHICLE]) for ev, v in tests if 'Location' in v],
                  '+ %d unlocked' % sum('Location' not in v for ev, v in tests))
        mark('track tables / World Tour / GP')
        import layout_learn
        z.writestr(RACERS_DAT, set_grid_order(enable_racers(racers)))
        z.writestr(AI_PROFILES_DAT, console_ai_profiles())
        fe3d = fe3d_original_menu()  # menu background: the original BlueSky set and rolling clouds (owner's iOS copy)
        if fe3d:
            z.writestr(FE3D_CPU, fe3d[0])
            z.writestr(FE3D_CPU.replace('.cpu.', '.gpu.'), fe3d[1])
        import layout_learn
        # character-select tiles: every character's from the owner's HD renders (tools/render_art.py; owner 2026-10-24)
        mark('racers table / menu scene')
        tiles, images = ui_tiles.build_tiles(layout_learn.obb(), racers, CHARACTER_ORDER if RENDER_ART else None)
        for name, data in tiles.items():
            write_ui(z, name, data)
        economy, econ_report, hint_texts = add_economy(racers, images, progression if WORLDTOUR_DAT in progression else None)
        z.writestr(ECONOMY_DAT, economy)
        mark('character tiles / economy')
        if RENDER_ART:
            print('results pictures:', write_results_art(z))
        mark('results pictures')
        hint_texts = {**hint_texts, **racer_unlock_texts()}
        print('unlock hint texts added:', [t.decode() for t in hint_texts.values()], 'in',
              write_common_strings(z, {**hint_texts, **mobile_tour_locked_texts(), **gp_mirror_texts()[1], **gp_mirror_texts()[2]}))
        for row in econ_report:
            print('  character %-13s %-22s %s' % row)
        print('character-select tiles:', len(tiles), 'language files')
        print('racers enabled on mobile:', racers)
        upscale_remaining_ui(z)
        print('title logo: replaced in %d language files' % len(_TITLE_LOGO_DONE))
        mark('UI upscale + title logo')
        hide_ui_files(z)
        clean_startup_files(z)
        write_audio(z)
        mark('UI hides / audio')
    for k, v in sorted(conv.report.items()):
        print('  %-40s %d' % (k, v))
    for k, v in conv.ctx.fallbacks.items():
        print('  shader fallback: %s -> %s' % (k, v))
    if tz is not None:
        write_tune_stamp(tz)
        tz.close()
        print('wrote', TUNE_ZIP, os.path.getsize(TUNE_ZIP), 'bytes (tuning files: copy with the add-on)')
    mark('zip closed')
    for k, v in sorted(z.stats.items()):
        print('  zip: %-28s %s' % (k, ('%.0f' % v) if isinstance(v, float) else v))
    n, mb = z.prune()
    print('  zip cache: %d unused entries removed (%.0f MB); stz cache: %d' % (n, mb, ui_tiles.stz_prune()))
    total = sum(dt for _, _, dt in _MARKS)
    print('[time] total %.0f s; slowest: %s' % (total, ', '.join('%s %.0f s' % (l, dt) for l, _, dt in
                                                                 sorted(_MARKS, key=lambda m: -m[2])[:4])))
    size = os.path.getsize(out)
    obb = layout_learn_obb_size()
    print('wrote', out, size, 'bytes; with the OBB %.2f GiB (limit 4 GiB, 32-bit zip offsets)' % ((size + obb) / 2 ** 30))
    if size + obb >= 1 << 32:
        print('*** add-on + OBB reach 4 GiB: the merged view cannot address it')
        return 1
    return 0


def layout_learn_obb_size():
    d = os.path.join(ROOT, 'original', 'obb')
    return sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d) if f.endswith('.obb'))


def write_material_fallbacks():
    """analysis/material_fallbacks.tsv: vita_convert.MATERIAL_ISSUES, one line per material and issue."""
    rows = [('-',) + r for r in sorted(set(vc.MATERIAL_ISSUES))]
    import glob
    for fn in sorted(glob.glob(os.path.join(TRACK_CACHE, 'material_issues_*.tsv'))):
        rows += [tuple(l.rstrip('\n').split('\t')) for l in open(fn) if l.strip()]
    if rows:
        with open(os.path.join(ROOT, 'analysis', 'material_fallbacks.tsv'), 'w') as f:
            f.write('track\tmaterial\tvita shader\tandroid shader\tissue\tdetail\n')
            f.writelines('\t'.join(r) + '\n' for r in rows)
        print('material fallbacks: %d (analysis/material_fallbacks.tsv)' % len(rows))


if __name__ == '__main__':
    rc = main(sys.argv)
    write_material_fallbacks()
    sys.exit(rc)
