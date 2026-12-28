import sys; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np,rig,who,gltf
np.set_printoptions(precision=3,suppress=True,linewidth=200)
par,inv,me=rig.rouge(); G=[g for g in gltf.load(who.C['kart']) if any(k in g[0] for k in(who.C['name'],'Cheese'))]
print('==',who.CH,[(g[0],len(g[4]),len(g[1])) for g in G],[(x['mat'],len(x['vi'])//3) for x in me])
# match a corner by its uv (v flipped) and the triangle's three uvs
from collections import defaultdict
H=defaultdict(list)
for gi,g in enumerate(G):
    uv=g[3][g[4]].copy()
    for t in range(len(uv)): H[tuple(np.round(np.sort(uv[t].ravel()),3))].append((gi,t))
for x in me:
    u=x['uv'].copy(); u[:,1]=1-u[:,1]; u=u.reshape(-1,3,2); c=[len(H.get(tuple(np.round(np.sort(t.ravel()),3)),())) for t in u]; c=np.array(c); print('  ',x['mat'],len(c),'none',(c==0).sum(),'one',(c==1).sum(),'more',(c>1).sum())
