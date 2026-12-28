"""The custom characters' table (the owner's own CrossWorlds files; nothing here is committed). CH=<code> picks one."""
import os
H=os.path.expanduser('~'); D=H+'/Downloads/'
T={'rou':dict(name='Rouge',rig=D+'Rouge the Bat/SK_Rouge.dae',voice=D+'Rouge',kart='Combine/Rouge/Mesh/SM_Handlingcar_02_ALL_Rouge.gltf',price=24),
 'cre':dict(name='Cream',rig=D+'Cream and Cheese Model/source/Cream/Cream_(CW).fbx',voice=D+'Cream Voice',kart='Combine/Cream/Mesh/SM_Handlingcar_04_ALL_Cream.gltf',price=36),
 'sil':dict(name='Silver',rig=D+'Silver the Hedgehog/source/Silver/SK_Silver.fbx',voice=D+'Silver',kart='Combine/Silver/Mesh/SM_Handlingcar_03_ALL_Silver.gltf',price=48),
 'bla':dict(name='Blaze',rig=D+'Blaze the Cat/source/Blaze/SK_Blaze.fbx',voice=D+'Blaze',kart='Combine/Blaze/Mesh/SM_Speedcar_03_ALL_Blaze.gltf',price=64),
 'esp':dict(name='Espio',rig=D+'Espio the Chameleon/source/Espio/Espio_(CW).fbx',voice=D+'Espio',kart='Combine/Espio/Mesh/SM_Speedcar_05_ALL_Espio.gltf',price=80),
 'vec':dict(name='Vector',rig=D+'Vector the Crocodile/SK_Vector.dae',voice=D+'Vector',kart='Combine/Vector/Mesh/SM_Powercar_03_ALL_Vector.gltf',price=100),
 # (the Babylon trio, swapped for the three above on 2026-12-26: one kart for all of them)
 'jet':dict(name='Jet',rig=D+'Jet the Hawk/Jet.dae',voice=D+'Jet',kart='Combine/Jet/Mesh/SM_Handlingcar_10_ALL_Jet.gltf',price=48),
 'wav':dict(name='Wave',rig=D+'Wave the Swallow/Wave.dae',voice=D+'Wave',kart='Combine/Wave/Mesh/SM_Handlingcar_10_ALL_Wave.gltf',price=64),
 'sto':dict(name='Storm',rig=D+'Storm the Albatross/Storm.dae',voice=D+'Storm',kart='Combine/Storm/Mesh/SM_Handlingcar_10_ALL_Storm.gltf',price=80)}
_d=lambda c,**k:T[c].update(k)
_d('rou',cm=1,tex=D+'Rouge the Bat/',body='T_Rouge_body_L_Bc.png',ao='T_Rouge_body_L_O.png',eye='T_Rouge_eye_Bc_Composite.png')
_d('vec',cm=1,big=.70,reach=.3,tex=D+'Vector the Crocodile/',body='T_Vector_body_L_Bc.png',ao='T_Vector_body_L_O.png',eye='T_Vector_eye_Bc_Composite.png')
_d('wav',cm=100,tex=D+'Wave the Swallow/',body='T_Wave_body_L_Bc.png',ao='T_Wave_body_L_MRO_b.png',eye0='T_Wave_eye_Bc.png',high='T_Tails_eye_High.png')
_d('sto',cm=100,big=.8,reach=.3,tex=D+'Storm the Albatross/',body='T_Storm_body_L_Bc.png',ao='T_Storm_body_L_MRO_b.png',eye0='T_Storm_eye_Bc.png',high='T_storm_eye_High.png')
_d('jet',cm=100,tex=D+'Jet the Hawk/',body='T_Jet_body_L_Bc.png',ao='T_Jet_body_L_MRO_b.png',eye0='T_Jet_eye_Bc.png',high='T_Sonic_eye_High.png')
_d('cre',cm=1/13.8,tex=D+'Cream and Cheese Model/textures/',body='T_Cream_body_L_Bc.png',ao='T_Cream_body_L_MRO.png',eye0='T_Cream_eye_Bc.png',high='../../Jet the Hawk/T_Sonic_eye_High.png',tex2='T_Cheese_body_L_Bc.png',cheese=((-.32,.97,-.21),1.),skip='Exclam|Heart|Cheeyelid|Eyelash0[23]|Ueyelid')
_e=D+'Silver the Hedgehog/source/Silver/'
_d('sil',cm=1,yup=1,tex=_e,body='T_silver_body_L_Bc.png',ao='T_silver_body_L_O.png',eye='T_Silver_eye_Bc_Composite.png',eyer=(1.6,4.2),skip='chestfur',flat={'neonhand':((0,170,162),1500)})     # flat = pieces with a picture of their own: one colour, in a spot of the sheet
_d('bla',cm=1,yup=1,tex=D+'Blaze the Cat/source/Blaze/',body='T_Blaze_body_L_Bc.png',ao='T_Blaze_body_L_O.png',eye='T_Blaze_eye_Bc_Composite.png',skip='blurAdd|Ueyelid01',bend={'Tail0_bla':-55,'Tail1_bla':-25,'Tail2_bla':-10})
_d('esp',cm=1/12,yup=1,tris=13500,tex=D+'Espio the Chameleon/source/Espio/textures/',body='T_Espio_body_L_Bc.png',ao='T_Espio_body_L_MRO.png',eye0='T_Espio_eye_Bc.png',high='../../../../Silver the Hedgehog/source/Silver/T_Sonic_eye_High.png',eyer=(1.6,4.2),bend={'Tail0_esp':-60,'Tail1_esp':-25})
_h=lambda n,k:{'Front':('HND/HND_%s/Texture/T_Handlingcar_%s_Front_L'%(n,n),(0,0,1024,512)),'Rear':('HND/HND_%s/Texture/T_Handlingcar_%s_Rear_L'%(n,n),(1024,0,1024,512)),
 'Cockpit':('Common/Texture/T_Speedcar_00_Cockpit_L',(0,512,1024,512)),'Flight':('Common/Texture/T_Speedcar_00_Flight_L',(1024,512,512,512)),'Aqua':('Common/Texture/T_Speedcar_00_Aqua_L',(1536,512,512,512)),
 'Side':('HND/Side/Texture/T_Handlingcar_%s_%s_Side_L'%(n,n),(0,1024,1024,1024)),'Tire':('HND/HND_%s/Texture/T_Handlingcar_%s_Tire_L'%(n,n),(1024,1024,1024,1024))}
_c='Common/Texture/T_Speedcar_00_'; _p='POW/POW_03/Texture/T_Powercar_03_'
_v=dict(_h('02',0),Front=(_p+'Front_L',(0,0,1024,512)),Rear=(_p+'Rear_L',(1024,0,1024,512)),Side=(_p+'03_Side_L',(0,1024,1024,512)),Anim=(_p+'movelight',(0,1536,512,512)),Tire=(_p+'Tire_L',(1024,1024,1024,1024)))
_K=dict(S=.904,UP=.032,TIRE=1.2,handle=(.585,.204)); A10=(.991102,.618309,0.)
# paints and light colours: the materials' own (linear). Handlingcar_10 comes with one paint (orange / blue) for the three Babylon Rogues: each gets the colours of its driver here, so that they can be told apart
_d('rou',**_K,sheet=_h('02',0),tint={'Front':(.270867,.784362,1.),'Tire':(0.,.438499,1.)},paint=((0.60436,0.675151,0.722222),(0.324535,0.0,0.399305),(0.0273,0.0296,0.0365)),rgb=(214,60,190))
_d('cre',tris=13500,**_K,sheet=_h('04',0),tint={'Front':(1.,.73856,.545139)},paint=((.703125,.129543,0.),(1.,.756536,.45107),(1.,.600431,.177083)),tyre=((.979,.979,.979),(.901,.878,.821),(.0104,.0104,.0104)),rgb=(255,150,60))
_d('jet',**_K,sheet=_h('10',0),tint={k:A10 for k in('Front','Rear','Tire')},paint=((.012,.30,.022),(.80,.60,.02),(.60,.012,.01)),tyre=((.012,.30,.022),(.80,.60,.02),(.1,.1,.1)),rgb=(40,200,60))
_d('wav',**_K,sheet=_h('10',0),tint={k:A10 for k in('Front','Rear','Tire')},paint=((.28,.02,.30),(.75,.75,.80),(.60,.012,.02)),tyre=((.28,.02,.30),(.75,.75,.80),(.1,.1,.1)),rgb=(170,50,200))
_d('sto',**dict(_K,handle=(.688,.208)),sheet=_h('10',0),tint={k:A10 for k in('Front','Rear','Tire')},paint=((.12,.20,.27),(.75,.30,.01),(.70,.70,.75)),tyre=((.12,.20,.27),(.75,.30,.01),(.1,.1,.1)),rgb=(110,140,165))
_d('vec',S=.725,UP=.009,TIRE=1.07,handle=(1.02,.169),sheet=_v,tint={'Front':(1.,.984379,.416986)},paint=((.111932,.396755,.008023),(1.,.603827,0.),(1.,0.,0.)),tyre=((.111932,.396755,.008023),(1.,.603827,0.),(.25,.25,.25)),units='rou',rgb=(120,210,40))
# (owner 2026-12-26: Silver, Blaze and Espio)
_q=lambda n:{k:('SPD/SPD_%s/Texture/T_Speedcar_%s_%s_L'%(n,n,k),r) for k,r in(('Front',(0,0,1024,512)),('Rear',(1024,0,1024,512)),('Tire',(1024,1024,1024,1024)))}
_d('sil',**_K,sheet=dict(_h('03',0),Side=('HND/Side/Texture/T_Handlingcar_03_03_Side_L',(0,1024,1024,512)),Anim=('HND/HND_03/Texture/T_Handlingcar_03_movelight',(0,1536,512,512))),tint={'Tire':(0.,.438499,1.)},paint=((.651476,.822917,.796737),(.019719,.029526,.03125),(.651406,.822786,.799103)),tyre=((.651042,.298442,.04428),(.295003,.364011,.390625),(.023645,.023941,.026042)),rgb=(120,205,215))
_d('bla',**dict(_K,S=.810,UP=.026,TIRE=1.16,handle=(.585,.209)),units='rou',sheet=dict(_h('02',0),**_q('03'),Side=('SPD/Side/Texture/T_Speedcar_03_03_Side_L',(0,1024,1024,512)),Engraving=('SPD/Side/Texture/T_Speedcar_03_03_SideEngraving_L',(0,1536,1024,512))),tint={'Front':(1.,.933968,.707734)},paint=((.366253,.171441,.964686),(.366253,.171441,.964686),(.627257,.101731,.930111)),tyre=((.693872,.072278,.341166),(1.,1.,1.),(.0156,)*3),rgb=(140,80,215))
_d('esp',**dict(_K,S=.810,UP=.026,TIRE=1.16,handle=(.585,.209)),units='rou',sheet=dict(_h('02',0),**_q('05'),Side=('SPD/Side/Texture/T_Speedcar_05_05_Side_L',(0,1024,1024,1024))),tint={'Front':(1.,.915293,.265973)},paint=((.048172,.048172,.07036),(.351533,.019382,1.),(1.,.672443,.187821)),tyre=((1.,.672443,.187821),(1.,1.,1.),(.0156,)*3),rgb=(190,45,165))
for _c,_s,_l in(('rou','arm',.02),('cre',(226,190,156),.045),('sil','arm',.04),('bla','head',.012)): _d(_c,stem=_s,lower=_l)     # a neck, in this colour (fit.stem)
for _c,_g in(('rou',{1:'happy04',4:'happy02'}),('cre',{1:'happy',4:'happy02'}),('bla',{1:'happy04',4:'happy'}),('sil',{2:'happy'}),('esp',{1:'happy',2:'happy03'}),('vec',{1:'happy04',2:'happy03',3:'happy'})): _d(_c,grid=_g)     # clear gestures on the starting grid (grid.py)
# Amy and Shadow (owner 2026-12-25): the game's own racers, only the vehicle swapped for their CrossWorlds one
T['amy']=dict(name='Amy',stock='amy',kart='Combine/Amy/Mesh/SM_Handlingcar_01_ALL_Amy.gltf',**_K,sheet=_h('01',0),tint={'Front':(1.,.732154,.472222),'Rear':(1.,.732154,.472222)},paint=((.571,.06852,.19414),(.526605,.676371,.730903),(.907986,.919343,1.)),tyre=((1.,1.,1.),(.947917,.589351,0.),(.0156,.0156,.0156)),rgb=(240,110,170))
_s='SPD/SPD_02/Texture/T_Speedcar_02_'
# (his own body, voice and animations; the vehicle built on Amy's models, then put in his scene by mix.py. seat = how far his driver moves so that his hands meet Amy's steering wheel as hers do)
T['sha']=dict(name='Shadow',driver='shadow',seat=(0.,-.116,.061),kart='Combine/Shadow/Mesh/SM_Speedcar_02_ALL_Shadow.gltf',**dict(_K,S=.810,UP=.026,TIRE=1.16,handle=(.585,.209)),units='rou',
 sheet=dict(_h('02',0),Front=(_s+'Front_L',(0,0,1024,512)),Rear=(_s+'Rear_L',(1024,0,1024,512)),Side=('SPD/Side/Texture/T_Speedcar_02_02_Side_L',(0,1024,1024,1024)),Tire=(_s+'Tire_L',(1024,1024,1024,1024))),
 tint={'Rear':(1.,.0,.004)},paint=((.049707,.049707,.068478),(.930111,.003347,.003347),(1.,1.,1.)),tyre=((.725883,.725883,1.),(.088542,)*3,(.091667,)*3),rgb=(235,0,0))
# whose skeleton, animations (and so posture) the driver has (owner 2026-12-25); the scene files say this character's code in the place of that racer's name: the game puts the names it looks for together from it
for _c,_b in(('sil','sonic'),('esp','shadow'),('jet','sonic'),('wav','tails'),('sto','wreckitralph'),('vec','wreckitralph')): T[_c].update(bones=_b,called=_c,parts=_c[:2]+'k')     # parts = the vehicle's own code: its pictures and materials must not share a name with the driver's
_d('sil',scale=1.04,hand=1.1,arm=1.05); _d('esp',scale=1.0,hand=1.1,arm=1.05)
_d('jet',scale=1.04,hand=1.1,arm=1.05); _d('wav',scale=.95,hand=1.1,arm=1.05); _d('sto',scale=1.2,hand=1.,arm=1.); _d('vec',scale=1.,hand=1.,arm=1.)     # size of the model beside that racer's bones
_d('sil',seat=(0.,.296,-.072)); _d('esp',seat=(0.,-.116,.061)); _d('jet',seat=(0.,.296,-.072)); _d('wav',seat=(0.,.19,.10),small=1.08); _d('sto',seat=(0.,-.09,-.01),small=.75,grip=1,gutter=1); _d('vec',seat=(0.,-.08,-.01),small=.80,grip=1,shoulder=(.285,1.187,-.123))     # the driver moved (and for the giant's bones made smaller) so that the hands meet the steering wheel of Amy's models
CH=os.environ.get('CH','rou'); C=T[CH]; O='out/tmp/cc/%s/'%CH; os.makedirs(O,exist_ok=True)
