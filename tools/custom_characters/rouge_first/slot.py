"""Rouge as a racer of her own beside Amy: a test add-on for the Mac (her files come from the owner's Downloads; nothing here is committed)."""
import sys,re,struct,os,zipfile,subprocess,copy,time; sys.path[:0]=['tools','out/tmp/rouge']
import ssrt,ui_tiles,ui_text,ui_upscale,layout_learn; from sumo_hash import sumo_hash as H; from PIL import Image,ImageFilter
SRC='out/SAARTplus.zip'; Z='out/tmp/rouge/addon_slot.zip'; zs=zipfile.ZipFile(SRC); LIST=set(zs.namelist()); obb=layout_learn.obb(); G='data/common/data/Gamedata/'
rd=lambda n:(zs if n in LIST else obb).read(n)
PIC={k:H('saartplus_rouge_'+k) for k in('tile','reward','thumb','small','map','results')}; TXT={k:H('SAARTPLUS_ROUGE_'+k.upper()) for k in('lower','title','popup','item','desc','ready')}
C=H
def rowcopy(t,pool,old,new,strings):
    r=next(x for x in t.rows if x.name.decode()==old); q=copy.deepcopy(r); q.name=new.encode(); q.hash=H(new); pool=bytearray(pool)
    for f in q.fields:
        if isinstance(f[2],tuple):
            s=ssrt.pool_string(bytes(pool),f[2][1]).decode('latin1'); n=strings(f[0],s)
            if n!=s: f[2]=('pool',len(pool)); pool+=n.encode()+b'\0'
        elif f[2]==H(old): f[2]=H(new)
    return q,bytes(pool)
def put(r,col,v): assert r.set(C(col),v),col
def tables():
    out={}
    # Racers.dat
    h,T=ssrt.parse_all(rd(G+'Racers.dat')); t,p=T[0]; base=next(r for r in t.rows if r.name==b'DefaultRacer')
    chant=base.get(C('AudienceChant')); chant=ssrt.pool_string(p,chant[1]).decode()
    def s(c,v):
        if c==C('CharacterName') or c==C('Parameter'): return 'rou'
        if c==C('DisplayName'): return 'ROUGE'
        if c==C('UpgradeProject'): return 'empty'
        if c==C('AudienceChant'): return chant
        if c in(C('WeaponFxDef_AllStar'),C('WeaponFxDef_RCVehicle'),C('MarkerTextureAircraft')): return v
        return re.sub('(?i)amy',lambda m:'Rou' if m.group()[0]=='A' else 'rou',v)
    q,p=rowcopy(t,p,'amy','rou',s)
    for c,v in(('NetworkId',24),('HashNameLower',TXT['lower']),('HashNameTitle',TXT['title']),('UnlockPopupDesc',TXT['popup']),('MiniMapIcon',PIC['map']),('CharRaceResultThumbnailHash',PIC['thumb']),
                ('CharProgressionRewardHash',PIC['small']),('AccordionRewardEarned',PIC['reward']),('ImageUnlockHash',PIC['results']),('LeaderboardImageHash',PIC['tile']),('CharacterColourR',214),('CharacterColourG',60),('CharacterColourB',190),('AllStarBaseWeaponType',H('none'))): put(q,c,v)     # her all-star: flight and speed only, no attack (owner 2026-12-25)
    g=C('GridOrder'); at=q.get(g)+1
    for r in t.rows:
        if at<=r.get(g)<100: r.set(g,r.get(g)+1)
    q.set(g,at); t.rows.append(q); T[0]=(t,p); out[G+'Racers.dat']=ssrt.pack_all(h,T)
    # Economy.dat: Amy's 22 rows as hers; bought with stars (owner 2026-12-25: 24, the first custom character)
    h,T=ssrt.parse_all(rd(G+'Economy.dat')); t,p=T[0]; rows,p=ssrt.clone_family(t,p,'amy','rou',H); e=rows[0]
    for c,v in(('Purchased',0),('Locked',0),('ShowPrice',1),('BaseRingCost',-1),('BaseStarCost',24),('ItemStringHash',TXT['item']),('ItemDescHash',TXT['desc']),('ItemImageHash',PIC['tile'])): put(e,c,v)
    assert e.set(0x09fc76c1,TXT['ready']); i=next(k for k,r in enumerate(t.rows) if r.name==b'amy'); t.rows[i+1:i+1]=[e]; t.rows+=rows[1:]; T[0]=(t,p); out[G+'Economy.dat']=ssrt.pack_all(h,T); print('  shop rows',len(rows))
    # AI handling, sounds
    for f,cond in(('AIProfiles.dat',('HandlingProfile',)),('AudioDat.dat',('VehicleAudio','AllStarWeaponAudio','RacerVO'))):
        h,T=ssrt.parse_all(rd(G+f)); n=0
        for k,(t,p) in enumerate(T):
            if t.name.decode() in cond:
                vo=t.name==b'RacerVO'; q,p=rowcopy(t,p,'amy','rou',lambda c,v:{'amy':'rou','CHVO_Amy':'CHVO_Rouge','Cvo_Amy':'Cvo_Rouge'}.get(v,v if not(vo and v=='Amy') else 'Rouge')); t.rows.append(q); T[k]=(t,p); n+=1
                if t.name==b'VehicleAudio': son=next(x for x in t.rows if x.name==b'sonic'); assert q.set(C('AllStarMusic'),son.get(C('AllStarMusic')))     # Sonic's all-star song (owner)
        assert n==len(cond); out[G+f]=ssrt.pack_all(h,T)
    for f in('cars.xml','cars1.xml','boats.xml','planes.xml','HoverPlane.xml','RacerParams.xml','WeaponManager.xml','cameras.xml'):
        b=rd(G+f); c=re.sub(rb'([ \t]*)<amy>.*?</amy>\r?\n',lambda m:m.group()+m.group().replace(b'<amy>',b'<rou>').replace(b'</amy>',b'</rou>'),b,flags=re.S); c=re.sub(rb'[ \t]*<amy_weight>.*?</amy_weight>\r?\n',lambda m:m.group()+m.group().replace(b'amy_weight',b'rou_weight'),c); assert c.count(b'<rou>')==b.count(b'<amy>')>0,f
        if f=='RacerParams.xml': c,k=re.subn(rb'(<rou>\s*<TopSpeedMul>)1(</TopSpeedMul>)',rb'\g<1>1.08\2',c); assert k==1     # Sonic's all-star speed
        out[G+f]=c
    return out
def page(cells,size=1024):
    """[(id, RGBA picture, x, y)] -> an atlas page for ui_tiles.add_pages"""
    W=Image.new('RGBA',(size,size)); rec=[]
    for h,im,x,y in cells: W.paste(im,(x,y)); rec.append((h,x/size,y/size,(x+im.width)/size,(y+im.height)/size))
    m=W.getchannel('A'); return (ui_upscale.etc1_encode(W.convert('RGB').tobytes(),size,size),ui_upscale.etc1_encode(Image.merge('RGB',(m,m,m)).tobytes(),size,size),size,rec)
def pictures():
    import render_art,portrait
    portrait.make(); face=Image.open('out/tmp/rouge/face.png'); full=Image.open(os.path.expanduser('~/SAART/renders/rouge.webp')).convert('RGBA'); head=Image.open('out/tmp/rouge/head.png'); out={}
    f=lambda n:next(x for x in sorted(LIST|set(obb.namelist())) if x.endswith('/%s_EN.stz'%n))
    shop=obb.read(f('iOSShopCharacters')); s=ui_tiles.stz_sections(shop); tex,_,imgs=ui_tiles.ptex_images(s[3]); bg=ui_tiles.tile_background(s,imgs,tex)
    B=Image.new('RGBA',(340,340)); [B.paste(tuple(bg[y//2])+(255,),(0,y,340,y+1)) for y in range(340)]
    def fill(im,back): a=im.getchannel('A'); q=back.resize(im.size).copy(); q.alpha_composite(im); q.putalpha(a); return q     # the edge colour is the tile's own background
    top,chin,cx=.069,.345,.46; W0,H0=full.size; s0=(chin-top)*H0/(render_art.TILE_CUT+render_art.TILE_CHIN)*1.2     # her render, framed by the other racers' rule (render_art FACES), a little wider for the ears
    def crop(w,h,k=1.,up=0.):
        a=s0*k; x,y=cx*W0-a/2,chin*H0-(render_art.TILE_CHIN+up)*a; pad=Image.new('RGBA',(round(a),round(a*h/w))); pad.paste(full,(-round(x),-round(y))); m=pad.convert('RGBa').resize((w,h),Image.LANCZOS); return m.convert('RGBA')
    t=fill(crop(340,340),B); dark=Image.new('RGBA',(340,340),(0,0,0,255)); d=fill(Image.merge('RGBA',(*[Image.new('L',(340,340))]*3,t.getchannel('A'))),dark)
    c=B.copy(); c.alpha_composite(crop(340,340,1.12,.04)); m=Image.new('L',(1360,1360)); from PIL import ImageDraw; r=1360*.488; ImageDraw.Draw(m).ellipse((680-r,680-r,680+r,680+r),fill=255); c.putalpha(m.resize((340,340),Image.LANCZOS))
    th=fill(crop(214,214),B); sm=fill(crop(100,70,1.,-.10),B)
    bb=head.getchannel('A').getbbox(); hd=head.crop(bb); hd.thumbnail((140,140),Image.LANCZOS); mp=Image.new('RGBA',(168,168),(48,16,44,0)); a=Image.new('L',(168,168)); x,y=(168-hd.width)//2,(168-hd.height)//2; a.paste(hd.getchannel('A'),(x,y)); o=a.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(.8)); q=Image.new('RGBA',(168,168),(48,16,44,255)); q.paste(hd,(x,y),hd); q.putalpha(o); mp=q
    big=lambda im,k:im
    for n,cells,size in(('iOSShopCharacters',[(PIC['tile'],t,0,0),(render_art.locked_tile_hash(PIC['tile']),d,344,0),(PIC['reward'],c,0,344)],1024),('iOSMainFE',[(PIC['reward'],c,0,0),(PIC['tile'],t,344,0)],1024),
                        ('iOSResultsStandard',[(PIC['thumb'],th,0,0),(PIC['small'],sm,220,0)],512),('iOSCommonProjects',[(PIC['small'],sm,0,0)],256),('iOSHUD_Elements',[(PIC['map'],mp,0,0)],256)):
        out[f(n)]=ui_tiles.add_pages(rd(f(n)),[page(cells,size)])
    # results picture: Vyse's file with hers in it
    v=obb.read(f('iOSRaceResultsVyse')); s=ui_tiles.stz_sections(v); tex,_,imgs=ui_tiles.ptex_images(s[3]); aw=tex[0][1]; uv=imgs[0][1]; W,Hh=int(round(uv[2]*aw))*4,int(round(uv[5]*aw))*4; P=Image.new('RGBA',(aw*4,)*2)
    im=full.crop(full.getchannel('A').getbbox()); k=min(W*.96/im.width,Hh*.96/im.height); im=im.resize((int(im.width*k),int(im.height*k)),Image.LANCZOS); P.paste(im,((W-im.width)//2,Hh-im.height)); m=P.getchannel('A')
    n=render_art.replace_results_textures(v,ui_upscale.etc1_encode(P.convert('RGB').tobytes(),aw*4,aw*4),ui_upscale.etc1_encode(Image.merge('RGB',(m,m,m)).tobytes(),aw*4,aw*4),aw*4)
    s=[bytearray(x) for x in ui_tiles.stz_sections(n)]; c0=s[3].count(struct.pack('<I',imgs[0][0])); s[3]=bytearray(bytes(s[3]).replace(struct.pack('<I',imgs[0][0]),struct.pack('<I',PIC['results']))); g0,g1=[struct.pack('<I',C(x)) for x in('CHAR_VYSE','CHAR_ROU')]; assert bytes(s[3]).count(g0)==1; s[3]=bytearray(bytes(s[3]).replace(g0,g1)); print('  results picture',W,Hh,'id places',c0); out['data/common/data/ui/felores/iOSRaceResults/iOSRaceResultsRou_EN.stz']=ui_tiles.stz_pack(s)
    # texts
    A=lambda n,x:out.__setitem__(f(n),ui_text.set_texts(out.get(f(n)) or rd(f(n)),x))
    pop={TXT['popup']:b'Rouge is now available in the Garage!'}; A('iOSCommonStrings',{TXT['lower']:b'Rouge',TXT['title']:b'ROUGE',**pop}); A('iOSPopups',pop); A('iOSMainFE',{TXT['item']:b'ROUGE',TXT['desc']:b'Unlock Rouge.',TXT['ready']:b'ROUGE IS NOW READY TO RACE!'})
    p=Image.new('RGB',(1300,700),(70,90,120)); x=0
    for i in(t,d,c,th,sm,mp): p.paste(i,(x%1200,0 if x<1200 else 350),i); x+=i.width+10
    im.thumbnail((400,340)); p.paste(im,(800,350),im); p.save('out/tmp/rouge/pictures.png'); return out
def flames(R):
    """Her plane's flames at the back of her flight units: the skeleton's own rest place of the four locators (no animation moves them)"""
    import xf,vita_convert as vc
    r,n,par,rest=xf.skel(R,'rou_plane.mb'); p=bytearray(r.payload); k=0
    for i,x in enumerate(n):
        m=re.fullmatch(r'SE_LOCATOR_(Engine|Jet)_0([12])',x)
        if m: q=struct.unpack_from('<3f',p,rest+48*i+16); struct.pack_into('<3f',p,rest+48*i+16,.869 if q[0]>0 else -.869,.054,-.93); k+=1
    assert k==4; print('flames moved',k); R[R.index(r)]=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu); return R
def scenes():
    import saartplus_build as SB,vita_convert as vc,pc_model,inject,kart,rename
    real=pc_model.upgrade_scene
    def up(res,pc,conv,names,report,*a,**k): inject.inject(pc); kart.build(pc); inject.skull(res,pc); return real(res,pc,conv,names,report,*a,**k)
    pc_model.upgrade_scene=up; conv=vc.SceneConverter(); out={}
    for kind,v,names in(('local','racers/amy/amy.mux.svt',['localcharacters/rou/rou','characters/rou/rou']),('fe','fecharacters/amy_fe/amy_fe.mux.svt',['fecharacters/rou_fe/rou_fe'])):
        c,g=SB.scene_files(conv,v,'amy',kind); R=rename.rename(vc.read_scene(c,g)); R=__import__('rotor').nodes(flames(R)) if kind=='local' else R; t='out/tmp/rouge/sc_'; vc.write_scene(R,t+'c',t+'g')
        for n in names: out['data/hd/data/%s.etc.cpu.sao'%n]=open(t+'c','rb').read(); out['data/hd/data/%s.etc.gpu.sao'%n]=open(t+'g','rb').read()
    return out
if __name__=='__main__':
    import voice
    t0=time.time(); out={}
    import pickle
    def step(f):     # a step's result is kept until its own scripts change
        c='out/tmp/rouge/step_%s.pkl'%f.__name__; src=[__file__]+['out/tmp/rouge/%s.py'%x for x in{'scenes':('inject','kart','fit','rename'),'own_bank':('voice',),'pictures':('portrait','fit')}.get(f.__name__,())]
        if f.__name__ not in sys.argv and os.path.exists(c) and (f.__name__ in('scenes','own_bank') and os.path.getmtime(c)>max(map(os.path.getmtime,src[1:]))): return pickle.load(open(c,'rb'))
        r=f(); (f.__name__=='scenes') and pickle.dump(r,open(c,'wb')); return r
    for f in(tables,pictures,scenes,voice.own_bank): out.update(step(f)); print('%s done, %.0f s'%(f.__name__,time.time()-t0),flush=True)
    subprocess.check_call(['cp','-c',SRC,Z])
    with zipfile.ZipFile(Z,'a') as z:
        typ={i.filename:i.compress_type for i in z.filelist}; z.filelist=[i for i in z.filelist if i.filename not in out]; [z.NameToInfo.pop(n,None) for n in out]
        for n,d in out.items(): z.writestr(n,d,compress_type=typ.get(n,8))
    os.path.lexists(Z[:-4]+'_tune.zip') or os.symlink(os.path.abspath('out/SAARTplus_tune.zip'),Z[:-4]+'_tune.zip')
    print('slot add-on ready: %d files, %.0f s'%(len(out),time.time()-t0)); [print('  new file' if n not in LIST else '  changed ',n,len(d)) for n,d in out.items()]
