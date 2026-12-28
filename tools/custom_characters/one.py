"""One custom character's scenes and head picture: CH=<code> -> out/tmp/cc/<code>/scenes.pkl"""
import sys,os,re,struct,pickle; sys.path[:0]=['tools','out/tmp/cc']
import who,xf,rotor,kart,rename
BARE=who.C.get('stock') or who.C.get('driver')     # only the vehicle is ours
if not BARE: import fit,inject,portrait
import saartplus_build as SB,vita_convert as vc,pc_model
STOCK=who.C.get('stock'); BODY=who.C.get('bones'); PART='kart' if BODY else 'both'     # with another racer's skeleton: vehicles (on Amy's models) and driver (in that racer's scene) are made apart, then put together
if not BARE:
    g=fit.fit(); inject._g=g[3]; pickle.dump(g[3],open(who.O+'fit.pkl','wb')); fit.atlas().save(who.O+'atlas.png')
    if 'pic' in sys.argv or not os.path.exists(who.O+'head.png'): portrait.make()
    if 'only' in sys.argv: sys.exit()
HAIR=[] if BARE else g[3]['chains']
def flames(R):
    r,n,par,rest=xf.skel(R,who.CH+'_plane.mb'); p=bytearray(r.payload); k=0
    for i,x in enumerate(n):
        m=re.fullmatch(r'SE_LOCATOR_(Engine|Jet)_0([12])',x)
        if m: q=struct.unpack_from('<3f',p,rest+48*i+16); struct.pack_into('<3f',p,rest+48*i+16,.869 if q[0]>0 else -.869,.054,-.93); k+=1
    assert k==4; R[R.index(r)]=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu); return R
# (the converter passes its result through out/tmp/c and out/tmp/g: a pair of its own for each build, they run side by side)
own=lambda p:who.O+'conv_'+os.path.basename(p) if os.path.basename(p) in('c','g') else p
_ws=vc.write_scene; vc.write_scene=lambda r,a,b:_ws(r,own(a),own(b)); SB.open=lambda p,*a,**k:open(own(p),*a,**k)
real=pc_model.upgrade_scene
def up(res,pc,conv,names,report,*a,**k): PART=='kart' or BARE or inject.inject(pc); PART=='body' or kart.build(pc); PART=='kart' or BARE or inject.skull(res,pc); return real(res,pc,conv,names,report,*a,**k)
pc_model.upgrade_scene=up; conv=vc.SceneConverter(); out={}; c0=who.CH; PATHS=SB.stock_racer_paths(who.C['stock']) if STOCK else {}
for kind,v,names in(('local','racers/amy/amy.mux.svt',['localcharacters/%s/%s'%(c0,c0),'characters/%s/%s'%(c0,c0)]),('fe','fecharacters/amy_fe/amy_fe.mux.svt',['fecharacters/%s_fe/%s_fe'%(c0,c0)])):
    if STOCK: v,names=v.replace('amy',STOCK),PATHS['race' if kind=='local' else 'fe']
    c,g=SB.scene_files(conv,v,STOCK or 'amy',kind); R=vc.read_scene(c,g); rename.NEW=who.CH=who.C.get('parts',c0); R=R if STOCK else rename.rename(R); R=rotor.nodes(flames(R)) if kind=='local' else R; R=__import__('cheese').fly(R,c0,who.C['cheese']) if 'cheese' in who.C else R; R=__import__('wind').blow(R,c0,c0,HAIR) if HAIR and not BODY else R; kc,who.CH=who.CH,c0; t=who.O+'sc_'; R=__import__('grid').gestures(R,who.C['grid']) if 'grid' in who.C and kind=='local' and not BODY else R; vc.write_scene(R,t+'c',t+'g')
    if who.C.get('driver'):     # the vehicles, renamed, in the other racer's finished scene
        import mix,zipfile; d=who.C['driver']; names=SB.stock_racer_paths(d)['race' if kind=='local' else 'fe']; z=zipfile.ZipFile('out/SAARTplus.zip'); n=names[-1]; X=mix.Scene(vc.read_scene(z.read(n),z.read(n.replace('.cpu.','.gpu.'))),d); b0=mix.check(X.R)
        R=mix.seat(mix.vehicles(X,mix.Scene(R,c0)),d,who.C['seat']); b1=mix.check(R); new=set(b1[1])-set(b0[1]); assert not new and set(b1[0])<=set(b0[0]),(new,b1[0]); vc.write_scene(R,t+'c',t+'g')
    if BODY:     # (the hair before the seat: it is worked out in the mesh's own rest place, and seating moves the skeleton's: Silver's spikes hung 0.3 too low)
        import mix,arms; PART='body'; c,g=SB.scene_files(conv,v.replace('amy',BODY),BODY,kind); PART='kart'; rename.OLD,rename.NEW=BODY,who.C['called']; X=rename.rename(vc.read_scene(c,g)); rename.OLD='amy'
        X=mix.Scene(X,who.C['called']); b0=mix.check(X.R); R0=R; R=mix.vehicles(X,mix.Scene(R,kc)); R=__import__('wind').blow(R,c0,X.c,HAIR) if HAIR else R; R=arms.tuck(R,X.c,who.C['shoulder']) if who.C.get('shoulder') else R; R=arms.hold(R,X.c,arms.grips(R0,kc),who.C['seat'],who.C.get('small',1.)) if who.C.get('grip') else R; R=mix.seat(R,X.c,who.C['seat'],who.C.get('small',1.)); R=__import__('grid').gestures(R,who.C['grid']) if 'grid' in who.C and kind=='local' else R; b1=mix.check(R); fresh=set(b1[1])-set(b0[1]); assert not fresh and set(b1[0])<=set(b0[0]),(fresh,b1[0]); vc.write_scene(R,t+'c',t+'g')
    if STOCK or who.C.get('driver'):
        for n in names: out[n]=open(t+'c','rb').read(); out[n.replace('.etc.cpu.sao','.etc.gpu.sao')]=open(t+'g','rb').read()
        continue
    for n in names: out['data/hd/data/%s.etc.cpu.sao'%n]=open(t+'c','rb').read(); out['data/hd/data/%s.etc.gpu.sao'%n]=open(t+'g','rb').read()
pickle.dump(out,open(who.O+'scenes.pkl','wb')); print('SCENES READY',c0,{k:len(v) for k,v in out.items()})
