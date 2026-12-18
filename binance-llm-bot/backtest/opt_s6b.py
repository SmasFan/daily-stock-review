#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S6 均衡打分细化网格（阈值为分档值：等权 5 因子净分以 0.2 为步长）。"""
import datetime as dt
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from shortterm import load
from unified_compare import run_strat
from unified_sweep import DTH

D = os.path.join(HERE, 'data')
ALL = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
       'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
       'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']
START_FULL = '2026-07-16'
START_3M = '2026-09-18'


def day_of(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime('%Y-%m-%d')


def ts_to_daily(ts, eq):
    dm = {}
    for t, v in zip(ts, eq):
        dm[day_of(int(t))] = float(v)
    return dm


def dmetrics(vals):
    vals = np.asarray(vals, dtype=float)
    if len(vals) < 3:
        return dict(total=0.0, mdd=0.0, sharpe=0.0)
    total = vals[-1] / vals[0] - 1
    peak = np.maximum.accumulate(vals)
    mdd = float(((peak - vals) / peak).max())
    r = np.diff(vals) / vals[:-1]
    sd = r.std()
    return dict(total=total, mdd=mdd, sharpe=float(r.mean() / sd * math.sqrt(252)) if sd else 0.0)


def mw(dm, start):
    ds = [d for d in sorted(dm) if d >= start]
    return dmetrics([dm[d] for d in ds]) if len(ds) > 2 else dmetrics([1, 1, 1])


def main():
    warm = int(dt.datetime.strptime('2026-05-01', '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    cache = {}
    for s in ALL:
        h = [r for r in load(s, '1h') if r[0] >= warm]
        d1 = load(s, '1d')
        dts = np.array([r[0] for r in d1], dtype=np.int64)
        dc = np.array([r[4] for r in d1], dtype=float)
        ddir = np.zeros(len(dc), dtype=np.int8)
        for i in range(20, len(dc)):
            m = dc[i] / dc[i - 20] - 1
            ddir[i] = 1 if m > DTH else (-1 if m < -DTH else 0)
        cache[s] = dict(h=h, dc=dc, dts=dts, ddir=ddir)
    basew = (1, 1, 1, 1, 1)
    rows = []
    for oth in (0.35, 0.45, 0.55, 0.65, 0.85):
        for eth in (0.15, 0.25, 0.35, 0.45):
            for sl in (0.015, 0.02, 0.025, 0.03):
                cfg = dict(w=basew, oth=oth, eth=eth, f5=-1)
                try:
                    tsx, eq, st = run_strat('S6', None, ALL, cache, score_cfg=cfg, sl=sl)
                except Exception as e:
                    continue
                dm = ts_to_daily(tsx, eq)
                mf = mw(dm, START_FULL); m3 = mw(dm, START_3M)
                rows.append(('oth%.2f eth%.2f sl%.3f' % (oth, eth, sl), mf, m3, st['n'], st['win']))
    # weights variants at a few thresholds
    for w in [(2, 1, 1, 2, 1), (1, 1, 1, 2, 1), (1, 2, 1, 1, 1), (2, 2, 0, 1, 0), (0, 0, 0, 0, 3), (1, 0, 2, 2, 0)]:
        for oth, eth in [(0.55, 0.25), (0.65, 0.25), (0.65, 0.15)]:
            cfg = dict(w=w, oth=oth, eth=eth, f5=-1)
            try:
                tsx, eq, st = run_strat('S6', None, ALL, cache, score_cfg=cfg, sl=0.02)
            except Exception:
                continue
            dm = ts_to_daily(tsx, eq)
            rows.append(('w%s oth%.2f eth%.2f' % (w, oth, eth), mw(dm, START_FULL), mw(dm, START_3M), st['n'], st['win']))
    rows.sort(key=lambda x: -(x[1]['total'] + x[2]['total'] + x[1]['sharpe'] + x[2]['sharpe']))
    print('=== S6 细化网格：综合（全期+近3月 收益与Sharpe）Top 18 ===')
    for lab, mf, m3, n, win in rows[:18]:
        print('%-35s | 全 %+6.1f%%/%5.1f%%/%5.2f | 3m %+6.1f%%/%5.1f%%/%5.2f | n%d win%.1f%%' % (
            lab, mf['total'] * 100, mf['mdd'] * 100, mf['sharpe'], m3['total'] * 100,
            m3['mdd'] * 100, m3['sharpe'], n, win))
    print('\n=== 只看全期收益 Top 8 ===')
    for lab, mf, m3, n, win in sorted(rows, key=lambda x: -x[1]['total'])[:8]:
        print('%-35s | 全 %+6.1f%%/%5.1f%%/%5.2f | 3m %+6.1f%%/%5.1f%%/%5.2f' % (
            lab, mf['total'] * 100, mf['mdd'] * 100, mf['sharpe'], m3['total'] * 100,
            m3['mdd'] * 100, m3['sharpe']))


if __name__ == '__main__':
    main()
