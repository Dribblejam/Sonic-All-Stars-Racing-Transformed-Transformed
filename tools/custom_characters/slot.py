"""The custom characters as racers of their own beside Amy: a test add-on for the Mac (her files come from the owner's Downloads; nothing here is committed)."""
import sys,re,struct,os,zipfile,subprocess,copy,time; sys.path[:0]=['tools','out/tmp/cc']
import ssrt,ui_tiles,ui_text,ui_upscale,layout_learn; from sumo_hash import sumo_hash as H; from PIL import Image,ImageFilter
SRC='out/SAARTplus.zip'; Z='out/tmp/cc/addon_slot.zip'; zs=zipfile.ZipFile(SRC); LIST=set(zs.namelist()); obb=layout_learn.obb(); G='data/common/data/Gamedata/'
OUT={}; rd=lambda n:OUT[n] if n in OUT else (zs if n in LIST else obb).read(n)
import who,pickle; ORDER=[c for c in 'rou cre esp vec sil bla jet wav sto'.split() if c in os.environ.get('ONLY','rou cre sil bla esp vec').split()]
FREE=os.environ.get('FREE','0')=='1'     # 0: locked until bought with stars, not among the rivals before (owner 2026-12-28, a new install had all six); FREE=1 = owned from the start, for testing (2026-12-25)
PLACE=dict(cre='amy',rou='wreckitralph',esp='meemee',vec='esp',sil='reala',bla='sil')     # who stands before them on the select screen and in the shop (owner 2026-12-26: Rouge just before Shadow)
PIC=TXT=CH=N=W=None
def use(c):
    global PIC,TXT,CH,N,W
    CH=c; W=who.T[c]; N=W['name']; U=N.upper(); PIC={k:H('saartplus_%s_%s'%(N.lower(),k)) for k in('tile','reward','thumb','small','map','results')}; TXT={k:H('SAARTPLUS_%s_%s'%(U,k.upper())) for k in('lower','title','popup','item','desc','ready')}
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
# Acceleration, Speed, Handling, Boost before upgrades (these add the same to everybody, up to 2 a bar of 6; 4 is the game's highest). Combinations no other racer has (owner 2026-12-26; types from the
# owner: Espio, Blaze speed; Rouge, Cream, Silver flight = Tails 3 3 4 2; Vector power = Knuckles 2 4 4 3). 12 in all as the game's racers, Vector 13 as Knuckles
STATS=dict(rou=(2,3,4,3),cre=(3,2,4,3),sil=(2,3,3,4),bla=(3,4,2,3),esp=(3,4,3,2),vec=(2,4,3,4))
DRIVER='CharacterEntity CharacterMayaFile RootFEEntity CarAnimationFilePrefix BoatAnimationFilePrefix PlaneAnimationFilePrefix TransformAnimationFilePrefix WeaponFxDef_AllStar WeaponFxDef_RCVehicle'.split()
def tables():
    out={}
    # Racers.dat
    h,T=ssrt.parse_all(rd(G+'Racers.dat')); t,p=T[0]; base=next(r for r in t.rows if r.name==b'DefaultRacer')
    chant=base.get(C('AudienceChant')); chant=ssrt.pool_string(p,chant[1]).decode()
    def s(c,v):
        if c==C('CharacterName') or c==C('Parameter'): return CH
        if c==C('DisplayName'): return N.upper()
        if c==C('UpgradeProject'): return 'empty'
        if c==C('AudienceChant'): return chant
        if c in(C('WeaponFxDef_AllStar'),C('WeaponFxDef_RCVehicle'),C('MarkerTextureAircraft')): return v
        return re.sub('(?i)amy',lambda m:CH.title() if m.group()[0]=='A' else CH,v)
    q,p=rowcopy(t,p,'amy',CH,s)
    for c,v in(('NetworkId',24+list(who.T).index(CH)),('HashNameLower',TXT['lower']),('HashNameTitle',TXT['title']),('UnlockPopupDesc',TXT['popup']),('MiniMapIcon',PIC['map']),('CharRaceResultThumbnailHash',PIC['thumb']),
                ('CharProgressionRewardHash',PIC['small']),('AccordionRewardEarned',PIC['reward']),('ImageUnlockHash',PIC['results']),('LeaderboardImageHash',PIC['tile']),('CharacterColourR',W['rgb'][0]),('CharacterColourG',W['rgb'][1]),('CharacterColourB',W['rgb'][2]),('AllStarBaseWeaponType',H('none'))): put(q,c,v)     # her all-star: flight and speed only, no attack (owner 2026-12-25)
    if CH in STATS:
        k4=[C(c) for c in('Acceleration','Speed','Handling','Boost')]; others={tuple(r.get(k) for k in k4):r.name for r in t.rows}; assert STATS[CH] not in others,(CH,others.get(STATS[CH]))
        for c,v in zip(k4,STATS[CH]): assert q.set(c,v)
    if 'bones' in W:     # the driver (entity, animation files) is another racer's under a name of its own; the vehicle stays Amy's
        b=next(r for r in t.rows if r.name.decode()==W['bones']); pool=bytearray(p)
        for c in DRIVER:
            v=b.get(C(c)); 
            if isinstance(v,tuple): x=re.sub('(?i)'+W['bones'],W['called'],ssrt.pool_string(bytes(p),v[1]).decode('latin1')) if 'WeaponFx' not in c else ssrt.pool_string(bytes(p),v[1]).decode('latin1'); v=('pool',len(pool)); pool+=x.encode()+b'\0'; print('  ',CH,c,x)
            put(q,c,v)
        for c in('BrakeLightMaterial',): x=re.sub('(?i)amy',W['parts'],ssrt.pool_string(bytes(p),next(r for r in t.rows if r.name==b'amy').get(C(c))[1]).decode('latin1')); put(q,c,('pool',len(pool))); pool+=x.encode()+b'\0'; print('  ',CH,c,x)
        p=bytes(pool)
    g=C('GridOrder'); at=next(r for r in t.rows if r.name.decode()==PLACE.get(CH,'amy')).get(g)+1
    for r in t.rows:
        if at<=r.get(g)<100: r.set(g,r.get(g)+1)
    q.set(g,at); t.rows.append(q); T[0]=(t,p); out[G+'Racers.dat']=ssrt.pack_all(h,T)
    # Economy.dat: Amy's 22 rows as hers; bought with stars (owner 2026-12-25: 24, the first custom character)
    h,T=ssrt.parse_all(rd(G+'Economy.dat')); t,p=T[0]; rows,p=ssrt.clone_family(t,p,'amy',CH,H); e=rows[0]
    for c,v in(('Purchased',int(FREE)),('Locked',0),('ShowPrice',1),('BaseRingCost',-1),('BaseStarCost',W['price']),('ItemStringHash',TXT['item']),('ItemDescHash',TXT['desc']),('ItemImageHash',PIC['tile'])): put(e,c,v)
    assert e.set(0x09fc76c1,TXT['ready']); i=next(k for k,r in enumerate(t.rows) if r.name.decode()==PLACE.get(CH,'amy')); t.rows[i+1:i+1]=[e]; t.rows+=rows[1:]; T[0]=(t,p); out[G+'Economy.dat']=ssrt.pack_all(h,T); print('  shop rows',len(rows))
    # AI handling, sounds
    for f,cond in(('AIProfiles.dat',('HandlingProfile',)),('AudioDat.dat',('VehicleAudio','AllStarWeaponAudio','RacerVO'))):
        h,T=ssrt.parse_all(rd(G+f)); n=0
        for k,(t,p) in enumerate(T):
            if t.name.decode() in cond:
                vo=t.name==b'RacerVO'; q,p=rowcopy(t,p,'amy',CH,lambda c,v:{'amy':CH,'CHVO_Amy':'CHVO_'+N,'Cvo_Amy':'Cvo_'+N}.get(v,v if not(vo and v=='Amy') else N)); t.rows.append(q); T[k]=(t,p); n+=1
                if t.name==b'VehicleAudio': son=next(x for x in t.rows if x.name==b'sonic'); assert q.set(C('AllStarMusic'),son.get(C('AllStarMusic')))     # Sonic's all-star song (owner)
        assert n==len(cond); out[G+f]=ssrt.pack_all(h,T)
    T1,T2=b'<%s>'%CH.encode(),b'</%s>'%CH.encode()
    for f in('cars.xml','cars1.xml','boats.xml','planes.xml','HoverPlane.xml','RacerParams.xml','WeaponManager.xml','cameras.xml'):
        b=rd(G+f); c=re.sub(rb'([ \t]*)<amy>.*?</amy>\r?\n',lambda m:m.group()+m.group().replace(b'<amy>',T1).replace(b'</amy>',T2),b,flags=re.S); c=re.sub(rb'[ \t]*<amy_weight>.*?</amy_weight>\r?\n',lambda m:m.group()+m.group().replace(b'amy_weight',CH.encode()+b'_weight'),c); assert c.count(T1)==b.count(b'<amy>')>0,f
        if f=='RacerParams.xml': c,k=re.subn(rb'('+T1+rb'\s*<TopSpeedMul>)1(</TopSpeedMul>)',rb'\g<1>1.08\2',c); assert k==1     # Sonic's all-star speed
        out[G+f]=c
    return out
VEHICLE='BrakeLightMaterial TankTrackMaterial PlanePropMaxVelocity PlanePropIdleVelocity BoatPropMaxVelocity Thruster_Speed Thruster_AccellAngle Thruster_BrakeAngle Thruster_BoostAngle WingFlaps_Speed WingFlap1_MaxAngle WingFlap2_MaxAngle WingFlap3_MaxAngle WingFlap4_MaxAngle RudderMaxAngle SwitchVehicleDelay HotrodBoat SuspensionFrontRight ShieldCarOffsetY ShieldCarOffsetZ ShieldCarScale ShieldBoatOffsetY ShieldBoatOffsetZ ShieldBoatScale ShieldPlaneOffsetY ShieldPlaneOffsetZ ShieldPlaneScale'.split()
def vehicle_rows(racer,code):
    """a racer of the game with a vehicle built on Amy's: what the tables say about the vehicle comes from hers (parts' names, lights, moving parts, sizes for collisions); the racer's own ratings and speed stay"""
    out={}; h,T=ssrt.parse_all(rd(G+'Racers.dat')); t,p=T[0]; A,B=[next(r for r in t.rows if r.name.decode()==n) for n in('amy',racer)]; cols={C(x) for x in VEHICLE}; pool=bytearray(p); k=0
    cols|={0xca98c675,0x8272c20c,0xfc118df6}     # the other three struts' names
    for f in A.fields:
        if f[0] not in cols: continue
        v=f[2]; g=next(x for x in B.fields if x[0]==f[0]); cols.discard(f[0])
        if isinstance(v,tuple):
            s=re.sub('(?i)amy',code,ssrt.pool_string(p,v[1]).decode('latin1')); v=('pool',len(pool)); pool+=s.encode()+b'\0'
        k+=g[2]!=v; g[2]=v
    T[0]=(t,bytes(pool)); out[G+'Racers.dat']=ssrt.pack_all(h,T); print('  vehicle columns set',k,'not in the table',['%08x'%c for c in cols])
    for f in('cars.xml','cars1.xml','boats.xml','planes.xml','HoverPlane.xml'):
        b=rd(G+f); a=re.findall(rb'<amy>(.*?)</amy>',b,re.S); i=iter(a); x=racer.encode(); c,n=re.subn(rb'(<'+x+rb'>).*?(</'+x+rb'>)',lambda m:m.group(1)+next(i)+m.group(2),b,flags=re.S); assert n==len(a)>0,(f,n,len(a)); out[G+f]=c
    return out
def page(cells,size=1024):
    """[(id, RGBA picture, x, y)] -> an atlas page for ui_tiles.add_pages"""
    W=Image.new('RGBA',(size,size)); rec=[]
    for h,im,x,y in cells: W.paste(im,(x,y)); rec.append((h,x/size,y/size,(x+im.width)/size,(y+im.height)/size))
    m=W.getchannel('A'); return (ui_upscale.etc1_encode(W.convert('RGB').tobytes(),size,size),ui_upscale.etc1_encode(Image.merge('RGB',(m,m,m)).tobytes(),size,size),size,rec)
# where the face is in each render: top of the head, chin (of the height), middle (of the width)
FRAME=dict(rou=(.10,.335,.40),cre=(.17,.44,.43),sil=(.205,.435,.52),bla=(.275,.515,.47),esp=(.225,.505,.42),jet=(.107,.447,.36),wav=(.03,.285,.56),sto=(.05,.355,.50),vec=(.035,.335,.61))     # (owner 2026-12-26: closer, the faces as large as Sonic's, Tails' and Knuckles'; top and chin of the face proper, hair and ears left out)
ZOOM,CHIN=1.22,.04     # then wider again, the chin a little lower in the tile: the tops of the heads show (owner, same day)
def pictures(chars):
    import render_art; from PIL import ImageDraw
    out={}; C4={k:[] for k in('shop','fe','res','com','hud')}; prev=[]
    f=lambda n:next(x for x in sorted(LIST|set(obb.namelist())) if x.endswith('/%s_EN.stz'%n))
    shop=obb.read(f('iOSShopCharacters')); s=ui_tiles.stz_sections(shop); tex,_,imgs=ui_tiles.ptex_images(s[3]); bg=ui_tiles.tile_background(s,imgs,tex)
    B=Image.new('RGBA',(340,340)); [B.paste(tuple(bg[y//2])+(255,),(0,y,340,y+1)) for y in range(340)]
    def fill(im,back): a=im.getchannel('A'); q=back.resize(im.size).copy(); q.alpha_composite(im); q.putalpha(a); return q     # the edge colour is the tile's own background
    A=lambda n,x:out.__setitem__(f(n),ui_text.set_texts(out.get(f(n)) or rd(f(n)),x))
    for c_ in chars:
        use(c_); full=Image.open(os.path.expanduser('~/SAART/renders/%s.webp'%N.lower())).convert('RGBA'); head=Image.open('out/tmp/rouge/head.png' if CH=='rou' else 'out/tmp/cc/%s/head.png'%CH); BK=tuple(int(v*.22) for v in who.T[CH]['rgb'])
        top,chin,cx=FRAME[CH]; W0,H0=full.size; s0=(chin-top)*H0/(render_art.TILE_CUT+render_art.TILE_CHIN)     # framed by the other racers' rule (render_art FACES)
        def crop(w,h,k=1.,up=0.):
            a=s0*k*ZOOM; x,y=cx*W0-a/2,chin*H0-(render_art.TILE_CHIN+CHIN+up)*a; pad=Image.new('RGBA',(round(a),round(a*h/w))); pad.paste(full,(-round(x),-round(y))); m=pad.convert('RGBa').resize((w,h),Image.LANCZOS); return m.convert('RGBA')
        t=fill(crop(340,340),B); dark=Image.new('RGBA',(340,340),(0,0,0,255)); d=fill(Image.merge('RGBA',(*[Image.new('L',(340,340))]*3,t.getchannel('A'))),dark)
        c=B.copy(); c.alpha_composite(crop(340,340,1.12,.04)); m=Image.new('L',(1360,1360)); from PIL import ImageDraw; r=1360*.488; ImageDraw.Draw(m).ellipse((680-r,680-r,680+r,680+r),fill=255); c.putalpha(m.resize((340,340),Image.LANCZOS))
        th=fill(crop(214,214),B); sm=fill(crop(100,70,1.,-.10),B)
        bb=head.getchannel('A').getbbox(); hd=head.crop(bb); hd.thumbnail((140,140),Image.LANCZOS); mp=Image.new('RGBA',(168,168),(*BK,0)); a=Image.new('L',(168,168)); x,y=(168-hd.width)//2,(168-hd.height)//2; a.paste(hd.getchannel('A'),(x,y)); o=a.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(.8)); q=Image.new('RGBA',(168,168),(*BK,255)); q.paste(hd,(x,y),hd); q.putalpha(o); mp=q
        if CH=='sto': m=Image.new('L',(672,672)); ImageDraw.Draw(m).ellipse((116,164,556,604),fill=255); b=Image.new('RGBA',(168,168),(2,58,109,255)); b.putalpha(m.resize((168,168),Image.LANCZOS)); b.alpha_composite(mp); mp=b     # the marker's white disc behind his open lower half (owner): the ring's own blue
        C4['shop']+=[(PIC['tile'],t),(render_art.locked_tile_hash(PIC['tile']),d),(PIC['reward'],c)]; C4['fe']+=[(PIC['reward'],c),(PIC['tile'],t)]; C4['res']+=[(PIC['thumb'],th),(PIC['small'],sm)]; C4['com']+=[(PIC['small'],sm)]; C4['hud']+=[(PIC['map'],mp)]; prev+=[t,d,c,th,sm,mp]
        # results picture: Vyse's file with hers in it
        v=obb.read(f('iOSRaceResultsVyse')); s=ui_tiles.stz_sections(v); tex,_,imgs=ui_tiles.ptex_images(s[3]); aw=tex[0][1]; uv=imgs[0][1]; W,Hh=int(round(uv[2]*aw))*4,int(round(uv[5]*aw))*4; P=Image.new('RGBA',(aw*4,)*2)
        im=full.crop(full.getchannel('A').getbbox()); k=min(W*.96/im.width,Hh*.96/im.height); im=im.resize((int(im.width*k),int(im.height*k)),Image.LANCZOS); P.paste(im,((W-im.width)//2,Hh-im.height)); m=P.getchannel('A')
        n=render_art.replace_results_textures(v,ui_upscale.etc1_encode(P.convert('RGB').tobytes(),aw*4,aw*4),ui_upscale.etc1_encode(Image.merge('RGB',(m,m,m)).tobytes(),aw*4,aw*4),aw*4)
        s=[bytearray(x) for x in ui_tiles.stz_sections(n)]; c0=s[3].count(struct.pack('<I',imgs[0][0])); s[3]=bytearray(bytes(s[3]).replace(struct.pack('<I',imgs[0][0]),struct.pack('<I',PIC['results']))); g0,g1=[struct.pack('<I',C(x)) for x in('CHAR_VYSE','CHAR_'+CH.upper())]; assert bytes(s[3]).count(g0)==1; s[3]=bytearray(bytes(s[3]).replace(g0,g1)); print('  results picture',W,Hh,'id places',c0); out['data/common/data/ui/felores/iOSRaceResults/iOSRaceResults%s_EN.stz'%CH.title()]=ui_tiles.stz_pack(s)
        pop={TXT['popup']:('%s is now available in the Garage!'%N).encode()}; U=N.upper().encode(); A('iOSCommonStrings',{TXT['lower']:N.encode(),TXT['title']:U,**pop}); A('iOSPopups',pop); A('iOSMainFE',{TXT['item']:U,TXT['desc']:('Unlock %s.'%N).encode(),TXT['ready']:U+b' IS NOW READY TO RACE!'})
    for n,k in(('iOSShopCharacters','shop'),('iOSMainFE','fe'),('iOSResultsStandard','res'),('iOSCommonProjects','com'),('iOSHUD_Elements','hud')):     # shelves: as many pictures to a page as fit
        pages=[]; cur=[]; x=y=h=0
        size=max(256,min(z for z in(256,512,1024) if z==1024 or sum((i.width+4)*(i.height+4) for _,i in C4[k])<z*z*.8 and all(i.width<z for _,i in C4[k])))
        for q_,i in C4[k]:
            if x+i.width>size: x=0; y+=h+2; h=0
            if y+i.height>size: pages.append(cur); cur=[]; x=y=h=0
            cur.append((q_,i,x,y)); x+=i.width+2; h=max(h,i.height)
        pages.append(cur); print('  ',n,'pages',len(pages),size); out[f(n)]=ui_tiles.add_pages(out.get(f(n)) or rd(f(n)),[page(c,size) for c in pages])
    p=Image.new('RGB',(1320,len(chars)*350),(70,90,120))
    for k,i in enumerate(prev): p.paste(i,(sum(j.width+8 for j in prev[k//6*6:k]),k//6*350),i)
    p.save('out/tmp/cc/pictures.png'); return out
def voices(chars):
    import vita_audio as A; F=lambda n:'data/common/data/sound/%s.pck'%n; B,S=[A.read_pck(rd(F(n))) for n in('SoundBanks','StreamsMulti')]; b,st=[],[]
    for c in chars: x,y=pickle.load(open('out/tmp/cc/%s/voice.pkl'%c,'rb')); b.append(x); st+=y
    assert len({x[0] for x in B['banks']+b})==len(B['banks'])+len(b) and len({x[0] for x in S['streams']+st})==len(S['streams'])+len(st)
    return {F('SoundBanks'):A.write_pck(B['langmap'],B['banks']+b,B['streams']),F('StreamsMulti'):A.write_pck(S['langmap'],S['banks'],S['streams']+st)}
if __name__=='__main__':
    t0=time.time()
    for c in ORDER: use(c); OUT.update(tables()); OUT.update(pickle.load(open('out/tmp/cc/%s/scenes.pkl'%c,'rb')))
    for c in os.environ.get('KARTS','').split():     # (KARTS='amy sha': the game's own racers with their CrossWorlds vehicle. Off since 2026-12-26, owner: every CrossWorlds kart has the same boat and plane, "boring compared to the actual look changing in transformed")
        if os.path.exists('out/tmp/cc/%s/scenes.pkl'%c): X=pickle.load(open('out/tmp/cc/%s/scenes.pkl'%c,'rb')); assert set(X)<=LIST,set(X)-LIST; OUT.update(X); print('vehicle',c); d=who.T[c].get('driver'); d and OUT.update(vehicle_rows(d,c))
    print('tables, scenes %.0f s'%(time.time()-t0)); c_='out/tmp/cc/pictures_%d.pkl'%len(ORDER)
    if 'pic' in sys.argv or not os.path.exists(c_): pickle.dump(pictures(ORDER),open(c_,'wb'))
    OUT.update(pickle.load(open(c_,'rb'))); print('pictures %.0f s'%(time.time()-t0)); OUT.update(voices(ORDER)); print('voices %.0f s'%(time.time()-t0),flush=True)
    if 'dry' in sys.argv: sys.exit()
    typ={i.filename:i.compress_type for i in zs.infolist()}; f=open(SRC,'rb'); o=zipfile.ZipFile(Z,'w',allowZip64=True)     # unchanged entries: their stored bytes; written once, no old copies left inside
    for i in sorted(zs.infolist(),key=lambda i:i.header_offset):
        if i.filename in OUT: continue
        f.seek(i.header_offset); h=f.read(30); assert h[:4]==b'PK\3\4'; n,x=struct.unpack_from('<HH',h,26); left=30+n+x+i.compress_size; assert not i.flag_bits&8
        f.seek(i.header_offset); i=copy.copy(i); i.header_offset=o.fp.tell()
        while left: b=f.read(min(left,1<<24)); assert b; o.fp.write(b); left-=len(b)
        o.filelist.append(i); o.NameToInfo[i.filename]=i
    o.start_dir=o.fp.tell(); o._didModify=True
    for n,d in OUT.items(): o.writestr(n,d,compress_type=typ.get(n,8))
    o.close(); os.path.lexists(Z[:-4]+'_tune.zip') or os.symlink(os.path.abspath('out/SAARTplus_tune.zip'),Z[:-4]+'_tune.zip')
    print('slot add-on ready: %d files, %.0f s, %d bytes'%(len(OUT),time.time()-t0,os.path.getsize(Z)))
