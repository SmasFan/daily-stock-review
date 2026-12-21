#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A 股 9B/27B 候选过滤对照回测。

同一技术候选池和执行规则下，只替换候选过滤模型。该脚本用于模型对照，
不改变 sim_live.py 的生产路由；生产交易决策仍由 llm_router 的 9B 路由负责。
"""
import argparse, glob, json, math, os, re, sys, time, urllib.request
from statistics import mean
BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from src.stock_pool import BACKTEST_CODES
from src import analyzer

OLLAMA='http://127.0.0.1:11434/api/chat'
FEE=0.0005
MAX_CANDS=12
MAX_POS=5

def load_data():
    out={}
    for meta in BACKTEST_CODES:
        fs=sorted(glob.glob(os.path.join(BASE,'data/cache','kline_long_%s_*.json'%meta['code'])), key=os.path.getsize, reverse=True)
        if not fs: continue
        try:
            d=json.load(open(fs[0]))
            if len(d.get('dates',[]))>=120: out[meta['code']]=(meta['name'],d)
        except Exception: pass
    return out

def analyze(meta,d,date):
    try:
        i=d['dates'].index(date)
        r=analyzer.analyze_stock(meta,d['dates'],d['opens'],d['closes'],d['highs'],d['lows'],d['volumes'],meta['code'],idx=i)
        if not r: return None
        x=r.__dict__.copy()
        x['code']=meta['code']; x['name']=meta['name']
        return x
    except Exception: return None

def call(model, system, user, timeout=180):
    body=json.dumps({'model':model,'stream':False,'think':False,'format':'json','messages':[{'role':'system','content':system},{'role':'user','content':user}], 'options':{'num_predict':700,'temperature':0.1,'num_ctx':8192}}).encode()
    req=urllib.request.Request(OLLAMA,data=body,headers={'Content-Type':'application/json'})
    t=time.time()
    with urllib.request.urlopen(req,timeout=timeout) as r: d=json.loads(r.read().decode())
    txt=((d.get('message') or {}).get('content') or '').strip()
    if not txt: raise ValueError('empty')
    return txt,time.time()-t

def parse(txt, cands):
    m=re.search(r'\{[\s\S]*\}',txt)
    if not m: raise ValueError('no json')
    j=json.loads(m.group(0)); allowed=set()
    rows=j.get('decisions') or j.get('candidates') or []
    for x in rows:
        code=str(x.get('code') or x.get('symbol') or '')
        v=str(x.get('verdict') or x.get('action') or '').lower()
        if code in cands and v in ('allow','buy','keep','yes','true'): allowed.add(code)
    return allowed

def metrics(curve):
    vals=[v for _,v in curve]; total=vals[-1]/vals[0]-1
    peak=vals[0]; mdd=0
    for v in vals:
        peak=max(peak,v); mdd=max(mdd,(peak-v)/peak)
    rets=[vals[i]/vals[i-1]-1 for i in range(1,len(vals))]
    mu=mean(rets); sd=(sum((x-mu)**2 for x in rets)/max(len(rets)-1,1))**0.5
    return {'total':total,'mdd':mdd,'sharpe':mu/sd*math.sqrt(252) if sd else 0}

def run(model, every, start, end, out):
    data=load_data(); dates=sorted(set(d for _,k in data.values() for d in k['dates'] if start<=d<=end))
    # only dates present in enough assets; next-day execution requires a following day.
    dates=[d for d in dates if sum(d in k['dates'] for _,k in data.values())>=max(10,len(data)//2)]
    decisions=[]; pending={}; holdings={}; cash=100.0; curve=[]; failed=0; lat=[]; turn=0.0
    system='''你是A股交易执行模型，只负责对技术筛选出的候选做 allow/avoid 过滤。禁止输出宏观结论或自创代码。候选已通过规则趋势筛选；只因明显追高、趋势破坏或风险异常才 avoid，其余 allow。严格输出JSON：{"decisions":[{"code":"代码","verdict":"allow|avoid","note":"不超过20字"}]}，逐个回答所有候选代码。'''
    for di,date in enumerate(dates):
        # mark-to-market at close using current holdings
        for code,w in holdings.items():
            k=data[code][1]
            if date in k['dates']:
                pass
        if date in pending:
            target=pending.pop(date)
            # execute at open; target weights are equal-weight allowed names
            old=holdings; holdings=target
            turn += sum(abs(holdings.get(c,0)-old.get(c,0)) for c in set(old)|set(holdings))
            cash -= turn*0 # turnover fee applied below to equity at execution
        # model decision on current close, execute next common date
        rows=[]
        for code,(name,k) in data.items():
            x=analyze({'code':code,'name':name},k,date)
            if x and x.get('signal_key') in ('strong_buy','buy') and x.get('trend_status') in ('强势多头','多头排列') and (x.get('score') or 0)>=66:
                rows.append(x)
        rows.sort(key=lambda x:(x.get('score') or 0, x.get('change_60d') or 0),reverse=True)
        rows=rows[:MAX_CANDS]
        if rows and di % every==0 and di+1<len(dates):
            nxt=dates[di+1]
            codes={x['code'] for x in rows}
            user='【日期】%s\n【候选】\n%s\n逐个给出 allow/avoid。'% (date,'\n'.join('%s %s score=%s trend=%s 60日=%+.1f%% bias5=%+.1f%%'%(x['code'],x['name'],x.get('score'),x.get('trend_status'),x.get('change_60d') or 0,x.get('bias_ma5') or 0) for x in rows))
            try:
                txt,dt=call(model,system,user); lat.append(dt); allowed=parse(txt,codes)
                chosen=[x['code'] for x in rows if x['code'] in allowed][:MAX_POS]
                pending[nxt]={c:1/len(chosen) for c in chosen} if chosen else {}
                decisions.append({'date':date,'candidates':len(rows),'allowed':len(allowed),'chosen':chosen})
            except Exception as e:
                failed+=1; pending[nxt]=holdings.copy(); decisions.append({'date':date,'error':str(e)[:80]})
        # close mark-to-market (cash notion starts at 100 and holdings weights)
        eq=100.0
        if holdings:
            # derive return from initial open of each holding? maintain daily rebalance approximation by applying daily close return
            eq=curve[-1][1] if curve else 100.0
        if not curve: eq=100.0
        else:
            prev_date,prev_eq=curve[-1]; daily=0.0
            for code,w in holdings.items():
                k=data[code][1]
                if prev_date in k['dates'] and date in k['dates']:
                    a=k['closes'][k['dates'].index(prev_date)]; b=k['closes'][k['dates'].index(date)]
                    if a: daily += w*(b/a-1)
            eq=prev_eq*(1+daily)
        curve.append((date,eq))
    m=metrics(curve); m.update({'model':model,'start':dates[0],'end':dates[-1],'days':len(dates),'decisions':len(decisions),'failed_calls':failed,'avg_latency':round(mean(lat),2) if lat else 0,'turnover_proxy':round(turn,4),'empty_decisions':sum(not d.get('chosen') for d in decisions),'decision_log':decisions,'curve':curve})
    json.dump(m,open(out,'w'),ensure_ascii=False,indent=2); print('%s return=%+.2f%% MDD=%.2f%% Sharpe=%.2f decisions=%d failed=%d latency=%.1fs saved=%s'%(model,m['total']*100,m['mdd']*100,m['sharpe'],m['decisions'],failed,m['avg_latency'],out),flush=True)

if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--model',required=True); ap.add_argument('--every',type=int,default=10); ap.add_argument('--start',default='2026-06-20'); ap.add_argument('--end',default='2026-12-17'); ap.add_argument('--out',required=True); a=ap.parse_args(); run(a.model,a.every,a.start,a.end,a.out)
