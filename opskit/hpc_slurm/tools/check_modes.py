#!/usr/bin/env python3
"""List verified opt outputs whose lowest mode is in (-50,-10) cm-1 and show which atoms move most (to confirm methyl/methoxy rotors)."""
import numpy as np,glob,os,re
for st in sorted(glob.glob('results/*/a*/STATE')):
    if 'OUTPUT_VERIFIED' not in open(st).read().strip().split('\n')[-1]: continue
    d=os.path.dirname(st); t=d.split('/')[1]; h=f'{d}/{t}.hess'
    if not os.path.exists(h): continue
    L=open(h).read().split('\n')
    try: i=L.index('$vibrational_frequencies')
    except ValueError: continue
    nf=int(L[i+1]); fr=[float(L[i+2+k].split()[1]) for k in range(nf)]
    bad=[m for m in range(nf) if fr[m]<-10]
    if not bad: continue
    i0=L.index('$normal_modes'); n=int(L[i0+1].split()[0]); M=np.zeros((n,n)); k=i0+2; col=0
    while col<n:
        cols=[int(x) for x in L[k].split()]; k+=1
        for r in range(n):
            p=L[k+r].split(); M[int(p[0]),cols]=[float(x) for x in p[1:]]
        k+=n; col+=len(cols)
    ia=L.index('$atoms'); nat=int(L[ia+1]); s=[L[ia+2+j].split()[0] for j in range(nat)]
    for m in bad:
        v=np.linalg.norm(M[:,m].reshape(nat,3),axis=1); top=np.argsort(-v)[:6]; frac=float((v[[j for j in range(nat) if s[j]=='H']]**2).sum()/(v**2).sum())
        print(f'{t}: {fr[m]:.1f} cm-1  H-share {frac:.2f}  top {[s[j]+str(j) for j in top]}')
