import sys; sys.path.insert(0,'out/tmp/rouge')
import numpy as np, fit
from rig import rouge
np.set_printoptions(precision=2,suppress=True,linewidth=200)
par,inv,me=rouge()
for n in inv:
    if 'lid' in n or 'lash' in n:
        B=np.linalg.inv(inv[n]); print('%-18s'%n,'<-',par[n],B[:3,3],'x',B[:3,0],'y',B[:3,1],'z',B[:3,2])
for x in me:
    if 'Eye_L' in x['name']: print('eye',x['pos'].min(0),x['pos'].max(0),x['infl'][0])
    use={}
    for p,i in zip(x['pos'],x['infl']):
        for b,q in i:
            if 'lid' in b or 'lash' in b: use.setdefault(b,[]).append(p)
    for b,p in sorted(use.items()): print('  ',x['name'],b,len(p),np.min(p,0),np.max(p,0))
