import sys,re,struct; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np,vita_convert as vc,pc_model,xf
from look import load
np.set_printoptions(precision=2,suppress=True,linewidth=220)
for n in sys.argv[1:]:
    try: pc=load('localcharacters/%s/%s'%(n,n))
    except Exception as e: print(n,'ERR',e); continue
    print('==',n)
    for r in pc:
        if r.type!=vc.SKELETON_TYPE: continue
        name=xf.nm(r)[-60:]
        if 'missile' in name or 'camera' in name or 'asm' in name: continue
        N=[b.decode() for b in pc_model.bone_names(r)]; w=struct.unpack_from('<24I',r.payload,0); M=np.frombuffer(r.payload,'<f4',16*len(N),w[8]).reshape(-1,4,4)
        if 'LeftShoulder' in N or 'LeftHand' in N: 
            print('  body',len(N),{k:M[N.index(k)][3,:3].round(3).tolist() for k in('Hips','Chest','Neck','Head','LeftCollar','LeftShoulder','LeftElbow','LeftHand','LeftThigh','LeftKnee','LeftFoot') if k in N},[k for k in N if re.search('Finger|Thumb|Index|Little|Ring',k)][:16])
        else: print('  ',name,len(N),sorted(x.replace('SE_LOCATOR_','~').replace('LOCATOR_','^') for x in N))
    
