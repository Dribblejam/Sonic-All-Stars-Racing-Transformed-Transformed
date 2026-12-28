import sys,wave; sys.path.insert(0,'out/tmp/rouge')
import numpy as np, voice
L=voice.lines(); used=[(g,k) for g,v in voice.WANT.items() for k in v]; ctl=[('(not put in)',k) for k in sorted(L) if k.startswith('fail_item_to')][:12]
x=np.fromfile(sys.argv[1],'<i2').reshape(-1,2).astype(float); n=1<<int(np.ceil(np.log2(len(x)+100000)))
X=[np.fft.rfft(np.diff(c,prepend=0),n) for c in (x[:,0],x[:,1])]; E=[np.concatenate([[0],np.cumsum(np.diff(c,prepend=0)**2)]) for c in (x[:,0],x[:,1])]; R=[]
for g,k in dict.fromkeys(used+ctl):
    w=wave.open(L[k][0]); p=np.frombuffer(w.readframes(w.getnframes()),'<i2').astype(float); a=np.abs(p)>300; i=np.flatnonzero(a); p=p[i[0]:i[-1]]; p=np.diff(p,prepend=0)[:48000]; m=len(p); P=np.conj(np.fft.rfft(p,n)); best=(0,)
    for c in (0,1):
        y=np.fft.irfft(X[c]*P,n)[:len(x)-m]; e=E[c][m:][:len(y)]-E[c][:-m][:len(y)]; q=y/np.sqrt(np.maximum(e,1e3*m)*(p**2).sum()); j=int(q.argmax()); best=max(best,(q[j],j/48000))
    R.append((best[0],best[-1],g,k))
R.sort(reverse=True); print(sys.argv[1].split('/')[-1],'%.0f s, level %.0f'%(len(x)/48000,x.std())); [print('   match %.2f at %5.1f s  %-15s %s'%r) for r in R[:9]]; print('   best of the lines not put in: %.2f'%max(r[0] for r in R if r[2][0]=='('))
