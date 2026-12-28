import sys; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np,rig,who
np.set_printoptions(precision=2,suppress=True,linewidth=200)
par,inv,me=rig.rouge(); p={n:np.linalg.inv(m)[:3,3] for n,m in inv.items()}
print('==',who.CH,'bones',len(inv),{k:p[k].round(2).tolist() for k in('Hips','Neck','Head','LeftArm','RightArm','LeftHand','LeftUpLeg','LeftFoot','LeftToeBase') if k in p})
P=np.concatenate([x['pos'] for x in me]); print('  size',P.min(0),P.max(0))
for x in me: print('  ',x['name'],'|',x['mat'],len(x['vi'])//3,'uv',x['uv'].min(0),x['uv'].max(0),'x',x['pos'][x['vi']].min(0),x['pos'][x['vi']].max(0))
