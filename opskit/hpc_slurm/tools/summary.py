#!/usr/bin/env python3
"""Summarise results on the local copy. Prints failures, tasks finished since the last run, and per-task key numbers. Read-only except the 'seen' file."""
import re,glob,os,sys,json
R=os.path.dirname(os.path.abspath(__file__)); seenf=R+'/.summary_seen.json'
seen=set(json.load(open(seenf))) if os.path.exists(seenf) else set()
def info(d,t):
    o=f'{d}/{t}.out'
    if not os.path.exists(o): return {}
    x=open(o,errors='replace').read(); g=lambda r:re.findall(r,x)
    e=g(r'FINAL SINGLE POINT ENERGY\s+(-?\d+\.\d+)'); s=g(r'<S\*\*2>\s+:\s+(-?\d+\.\d+)'); G=g(r'G-E\(el\)\s+\.\.\.\s+(-?\d+\.\d+)')
    f=[]
    if 'VIBRATIONAL FREQUENCIES' in x:
        b=x.split('VIBRATIONAL FREQUENCIES')[-1].split('NORMAL MODES')[0]; f=[float(v) for v in re.findall(r'^\s*\d+:\s+(-?\d+\.\d+)\s+cm',b,re.M)]; f=[v for v in f if abs(v)>1e-6]
    st=g(r'wavefunction is (stable|unstable)')
    return dict(E=e[-1] if e else None,S2=s[-1] if s else None,GmE=G[-1] if G else None,imag=[v for v in f if v<0],low=f[:2],stab=''.join(c[0] for c in st),cyc=len(g(r'GEOMETRY OPTIMIZATION CYCLE')))
new=[];fail=[];run=0;ok=0
for sf in sorted(glob.glob(R+'/results/*/a*/STATE')):
    d=os.path.dirname(sf); t=os.path.basename(os.path.dirname(d)); a=os.path.basename(d); last=open(sf).read().strip().split('\n')[-1]
    key=f'{t}/{a}'
    if 'OUTPUT_VERIFIED' in last:
        ok+=1
        if key not in seen: new.append((t,info(d,t))); seen.add(key)
    elif 'FAILED' in last:
        if not t.startswith('T_FAIL'):   # deliberate failure tests
            fail.append((key,last.split()[-1]))
            if key not in seen: seen.add(key)
    else: run+=1
print(f'verified {ok}  failed {len(fail)}  running-or-unfinished {run}')
print('== FAILED'); [print(' ',k,r) for k,r in fail]
print('== NEW since last summary')
for t,i in new:
    flag=''
    if i.get('imag'): flag+=f" IMAG{[round(v,1) for v in i['imag']]}"
    if 'u' in i.get('stab',''): flag+=' (was unstable->restarted)'
    print(f"  {t}: E={i.get('E')} S2={i.get('S2')} G-E={i.get('GmE')} low={i.get('low')} cyc={i.get('cyc')}{flag}")
if '--keep' not in sys.argv: json.dump(sorted(seen),open(seenf,'w'))
