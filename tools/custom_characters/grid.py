"""Gestures on the starting grid (owner 2026-12-26: "at race start these characters dont seem to have an animation like the others, they just sit there").
What a driver does on the grid is a reaction: every 3 s the game throws (first 50 %, less after each one, more after each miss) for one of driveidle_fidget01..04 (RacerReactionService::
MonitorReactionTriggers; traced on the Mac). Most of these are a small turn of the head in Amy's, Shadow's and Ralph's sets, so nothing seemed to happen. The weak ones get the movement of a clear
gesture of the same skeleton. (startlineidle_01.._03 and Amy's startline look made for this, but the mobile game never asks for the state that plays them.)"""
import struct; import vita_convert as vc,mix
from xf import nm
def moved(r,s):
    """record r (its name, its id) with the movement of s"""
    o=struct.unpack_from('<I',s.payload,12)[0]; assert o==struct.unpack_from('<I',r.payload,12)[0]==0x20; z,_=mix.path(s); a,b=mix.path(r); h=bytearray(r.payload[:o]); struct.pack_into('<I',h,8,z)
    q=vc.Resource(r.type,r.version,r.header,bytes(h)+bytes(s.payload[o:z])+r.payload[a:b]+b'\0',r.fixups,b''); q.fixup_size=0; return q
def gestures(R,moves):
    """moves: {number of the fidget: the animation whose movement it gets}"""
    D={}; out=[]; k=0
    for r in R:
        if r.type==mix.STREAM and mix.stream(r) and (mix.file(r) or '').endswith('_anims'): D[(mix.file(r),)+mix.stream(r)]=r
    for r in R:
        if r.type==mix.STREAM and mix.stream(r):
            f,(w,a)=mix.file(r) or '',mix.stream(r); m=moves.get(int(a[-2:])) if a.startswith('driveidle_fidget') and not w.endswith(('car','boat','plane','camera')) else None
            if m and (f,w,m) in D: r=moved(r,D[(f,w,m)]); k+=1
        out.append(r)
    print('  gestures on the grid:',moves,k,'replaced'); assert k==3*len(moves); return out
