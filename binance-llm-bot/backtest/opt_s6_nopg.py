#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S6 优化在「无 profit_guard」口径（与 arena_engine 纸面一致）下复核。"""
import bisect, datetime as dt, math, os, sys
import numpy as np
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,HERE)
from shortterm import load, sma_arr
from arena import Book, _flat, SHORT_W, stats, ALL
from unified_compare import run_strat
from unified_sweep import DTH, score

def sim_nopg(rows, dc, dts, ddir, b, sl, w, oth, eth, f5sign):
    ts=np.array([r[0] for r in rows],dtype=np.int64); o=np.array([r[1] for r in rows],float)
    h=np.array([r[2] for r in rows],float); l=np.array([r[3] for r in rows],float); c=np.array([r[4] for r in rows],float)
    ma20,ma200,dma50=sma_arr(c,20),sma_arr(c,200),sma_arr(dc,50)
    for i in range(200,len(c)):
        if b.eq and b.eq[-1] <= 0: break
        px=c[i]
        if _flat(b,o,h,l,px,i,b.side,sl): b.step(ts[i],px); continue
        sc=score(c,dc,dts,ts,ddir,i,w,ma20,ma200,dma50,f5sign)
        if b.qty>0:
            side=b.side
            if (side>0 and sc<=eth) or (side<0 and sc>=-eth): b.close(px)
        elif sc>=oth:
            b.open(px,1,1.0); b.stop=b.entry*(1-sl)
        elif sc<=-oth:
            b.open(px,-1,SHORT_W); b.stop=b.entry*(1+sl)
        b.step(ts[i],px)
    if b.qty>0 and b.ts:
        b.close(c[-1]); b.eq[-1]=max(0.0,b.margin+b.realized)

def run_cfg(cfg, syms, cache, sl):
    curves=[]; pnls=[]
    margin=100.0/len(syms)
    for s in syms:
        c=cache[s]; b=Book(margin)
        sim_nopg(c['h'],c['dc'],c['dts'],c['ddir'],b,sl,cfg['w'],cfg['oth'],cfg['eth'],cfg['f5'])
        curves.append((np.array(b.ts,dtype=np.int64),np.array(b.eq,float))); pnls.extend(b.pnls)
    at=sorted({int(t) for ts,_ in curves for t in ts})
    eq=[]
    for t in at:
        v=0.0
        for tsx,e in curves:
            j=bisect.bisect_right(tsx,t)-1; v += e[j] if j>=0 else e[0]
        eq.append(v)
    return np.array(at), np.array(eq), stats(pnls)

def day_of(ms): return dt.datetime.fromtimestamp(ms/1000,dt.timezone.utc).strftime('%Y-%m-%d')
def dm_of(ts,eq):
    d={}
    for t,v in zip(ts,eq): d[day_of(int(t))]=float(v)
    return d
def mw(dm,start):
    ds=[d for d in sorted(dm) if d>=start]
    v=np.array([dm[d] for d in ds]);
    if len(v)<3: return dict(total=0,mdd=0,sharpe=0)
    peak=np.maximum.accumulate(v); r=np.diff(v)/v[:-1]; sd=r.std()
    return dict(total=v[-1]/v[0]-1,mdd=float(((peak-v)/peak).max()),sharpe=float(r.mean()/sd*math.sqrt(252)) if sd else 0.0)

def main():
    warm=int(dt.datetime.strptime('2026-05-01','%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp()*1000)
    cache={}
    for s in ALL:
        h=[r for r in load(s,'1h') if r[0]>=warm]
        d1=load(s,'1d'); dts=np.array([r[0] for r in d1],dtype=np.int64); dc=np.array([r[4] for r in d1],float)
        ddir=np.zeros(len(dc),dtype=np.int8)
        for i in range(20,len(dc)):
            m=dc[i]/dc[i-20]-1; ddir[i]=1 if m>DTH else (-1 if m<-DTH else 0)
        cache[s]=dict(h=h,dc=dc,dts=dts,ddir=ddir)
    cfgs=[
        ('baseline .65/.25/.02', (1,1,1,1,1), .65,.25,.02,-1),
        ('opt .85/.25/.025', (1,1,1,1,1), .85,.25,.025,-1),
        ('opt .85/.45/.025', (1,1,1,1,1), .85,.45,.025,-1),
        ('opt .85/.15/.015', (1,1,1,1,1), .85,.15,.015,-1),
        ('w2210 .65/.25/.02', (2,2,0,1,0), .65,.25,.02,-1),
    ]
    for lab,w,oth,eth,sl,f5 in cfgs:
        tsx,eq,st=run_cfg(dict(w=w,oth=oth,eth=eth,f5=f5),ALL,cache,sl)
        dm=dm_of(tsx,eq); mf=mw(dm,'2026-07-16'); m3=mw(dm,'2026-09-18')
        print('%-24s 全 %+6.1f%%/%5.1f%%/%5.2f | 3m %+6.1f%%/%5.1f%%/%5.2f | n%d win%.1f%%'%(
            lab,mf['total']*100,mf['mdd']*100,mf['sharpe'],m3['total']*100,m3['mdd']*100,m3['sharpe'],st['n'],st['win']))

if __name__=='__main__': main()
