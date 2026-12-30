#!/usr/bin/env python3
"""displace.py OLD_OPT_TASK NEW_PREFIX MULT : build a re-optimisation chain (opt -> stab -> spmv, sptps) starting from OLD's minimum displaced along every mode below -10 cm-1 (max atomic displacement 0.20 A each). Writes waveD_<NEW_PREFIX>/ and prints the submit lines."""
# NOTE: method lines, temperature (298.15) and CPCM(SOLVENT) below are placeholders - set them to your project level of theory before use.
import numpy as np,os,sys,glob
old,new,mult=sys.argv[1],sys.argv[2],int(sys.argv[3])
TIGHT=len(sys.argv)>4 and sys.argv[4]=='tight'   # finer grid and tighter thresholds for the opt+freq step only (rotor-like modes that survive a plain re-optimisation)
R=sorted(glob.glob(f'results/{old}/a*/'))[-1]
L=open(R+old+'.hess').read().split('\n')
i=L.index('$vibrational_frequencies'); nf=int(L[i+1]); fr=[float(L[i+2+k].split()[1]) for k in range(nf)]
i0=L.index('$normal_modes'); n=int(L[i0+1].split()[0]); M=np.zeros((n,n)); k=i0+2; col=0
while col<n:
    cols=[int(x) for x in L[k].split()]; k+=1
    for r in range(n):
        p=L[k+r].split(); M[int(p[0]),cols]=[float(x) for x in p[1:]]
    k+=n; col+=len(cols)
X=open(R+old+'.xyz').read().split('\n'); nat=int(X[0]); s=[l.split()[0] for l in X[2:2+nat]]; P=np.array([[float(x) for x in l.split()[1:4]] for l in X[2:2+nat]])
bad=[m for m in range(nf) if fr[m]<-10]; assert bad,'no mode below -10'
Q=P.copy()
for m in bad:
    v=M[:,m].reshape(nat,3); Q+=v*(0.20/np.linalg.norm(v,axis=1).max())
    top=np.argsort(-np.linalg.norm(v,axis=1))[:4]; print(f'mode {m} {fr[m]:.1f} cm-1, largest on',[(int(a),s[a]) for a in top])
W=f'waveD_{new}'; mc=4000 if nat>=80 else 3000; ks='UKS'
XF='wB97X-D3 RIJCOSX def2-TZVP def2/J'
def w(nm,body,np_,mcx,files):
    d=f'{W}/inputs/{nm}'; os.makedirs(d,exist_ok=True)
    open(f'{d}/{nm}.inp','w').write(f'# re-optimisation after displacement along imaginary mode(s) {[round(fr[m],1) for m in bad]} of {old}\n{body}\n%pal nprocs {np_} end\n%maxcore {mcx}\n* xyzfile 0 {mult} geom.xyz\n')
    for f,c in files.items(): open(f'{d}/{f}','w').write(c)
geom=f'{nat}\n{old} minimum displaced along modes {bad} (max 0.20 A each)\n'+''.join(f'{e} {p[0]:.8f} {p[1]:.8f} {p[2]:.8f}\n' for e,p in zip(s,Q))
OPTKW='Opt VeryTightOpt Freq VeryTightSCF DefGrid3' if TIGHT else 'Opt TightOpt Freq TightSCF'
w(f'{new}_opt',f'! {ks} {XF} {OPTKW}\n%freq Temp 298.15 end\n%geom\n MaxIter 300\nend',32,mc,{'geom.xyz':geom})
w(f'{new}_stab',f'! {ks} {XF} TightSCF CPCM(SOLVENT)\n%scf\n StabPerform true\n StabRestartUHFifUnstable true\nend',16,3000,{'geom_from':f'{new}_opt'})
w(f'{new}_spmv',f'! {ks} wB97M-V def2-TZVPP RIJCOSX def2/J TightSCF DefGrid3 CPCM(SOLVENT) MORead\n%moinp "start.gbw"',16,3000,{'geom_from':f'{new}_opt','gbw_from':f'{new}_stab'})
w(f'{new}_sptps',f'! {ks} TPSSh D3BJ RIJCOSX def2-TZVP def2/J TightSCF CPCM(SOLVENT) MORead\n%moinp "start.gbw"',16,3000,{'geom_from':f'{new}_opt','gbw_from':f'{new}_stab'})
mem=int(32*mc*1.35/1000)+2
sh=['#!/bin/bash',f'# re-optimisation chain {new} (from {old}). Run once on the cluster.','cd ${CF_ROOT:-$HOME/cf_run}; s(){ o=$(bin/submit.sh "$@"); echo "$o"; id=${o##*job=}; case $id in *[!0-9]*|"") id=FAILED;; esac; eval "$1=$id"; }',
 f's {new}_opt 32 {mem} 3-00:00:00',f's {new}_stab 16 66 12:00:00 ${new}_opt',f's {new}_spmv 16 66 12:00:00 ${new}_opt:${new}_stab',f's {new}_sptps 16 66 12:00:00 ${new}_opt:${new}_stab']
open(f'{W}/run_{new}.sh','w').write('\n'.join(sh)+'\n'); print('\n'.join(sh[3:]))
