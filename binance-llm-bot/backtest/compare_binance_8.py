#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同区间对比：币安实际永续行情中 8 只重叠美股（2026-03-26 起）
  - 现有竞技场方案 B（6 策略组合 60/20/8/7/5）
  - 原美股模拟盘突破策略（S7 候选）
  - 两者不同权重组合的日频净值近似

用法（VPS，数据在 backtest/data 与 /opt/dsr-bot/bt_us_data）:
  python3 compare_binance_8.py
"""
import bisect
import datetime as dt
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, '/opt/dsr-bot')
from shortterm import load
from arena import sim_hybrid, sim_breakout
from unified_compare import SCORE_CFG, SL_BASE, run_strat
from s7_usim_bt import run_usim_breakout

US8 = ['NVDA', 'GOOGL', 'AMZN', 'META', 'TSLA', 'PLTR', 'COIN', 'HOOD']
US_DATA = '/opt/dsr-bot/bt_us_data'
START = '2026-03-26'


def ts_of(d):
    return int(dt.datetime.strptime(d, '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def daily_from_ts(ts, eq):
    out = {}
    for t, v in zip(ts, eq):
        d = dt.datetime.fromtimestamp(int(t) / 1000, dt.timezone.utc).strftime('%Y-%m-%d')
        out[d] = float(v)
    return out


def dmetrics(vals):
    vals = np.asarray(vals, dtype=float)
    if len(vals) < 3:
        return dict(total=0.0, mdd=0.0, sharpe=0.0)
    total = vals[-1] / vals[0] - 1
    peak = np.maximum.accumulate(vals)
    mdd = float(((peak - vals) / peak).max())
    r = np.diff(vals) / vals[:-1]
    sd = r.std()
    sharpe = float(r.mean() / sd * math.sqrt(252)) if sd else 0.0
    return dict(total=total, mdd=mdd, sharpe=sharpe)


def main():
    start_ms = ts_of(START)
    cache = {}
    from unified_sweep import DTH
    for s in US8:
        h = [r for r in load(s, '1h') if r[0] >= start_ms]
        d1 = load(s, '1d')
        dts = np.array([r[0] for r in d1], dtype=np.int64)
        dc = np.array([r[4] for r in d1], dtype=float)
        ddir = np.zeros(len(dc), dtype=np.int8)
        for i in range(20, len(dc)):
            m = dc[i] / dc[i - 20] - 1
            ddir[i] = 1 if m > DTH else (-1 if m < -DTH else 0)
        cache[s] = dict(h=h, dc=dc, dts=dts, ddir=ddir)
    print('=== A. 竞技场方案B（币安实际 8 只美股，%s→今）===' % START)
    weights = {'S1': 0.60, 'S5': 0.20, 'S2': 0.08, 'S6': 0.07, 'S4': 0.05}
    curves, sts = {}, {}
    for n in ['S1', 'S5']:
        tsx, eq, st = run_strat(n, sim_hybrid if n == 'S1' else sim_breakout, US8, cache, sl=SL_BASE[n])
        curves[n] = (tsx, eq); sts[n] = st
    for n in ['S2', 'S4', 'S6']:
        cfg = SCORE_CFG[n]
        tsx, eq, st = run_strat(n, None, US8, cache, score_cfg=cfg, sl=cfg['sl'])
        curves[n] = (tsx, eq); sts[n] = st
    for n in ['S1', 'S5', 'S2', 'S6', 'S4']:
        tsx, eq = curves[n]
        dm = daily_from_ts(tsx, eq); dd = sorted(dm)
        m = dmetrics([dm[d] for d in dd])
        print('  %s %-6s 收益%+7.1f%% MDD%5.1f%% 日Sharpe%5.2f 交易%4d 胜率%5.1f%%' % (
            n, sts[n].get('name', ''), m['total'] * 100, m['mdd'] * 100, m['sharpe'],
            sts[n]['n'], sts[n]['win']))
    names = ['S1', 'S5', 'S2', 'S6', 'S4']
    at = sorted({int(t) for n in names for t in curves[n][0]})
    totw = sum(weights.values())
    comb = []
    for t in at:
        v = 0.0
        for n in names:
            ts, e = curves[n]
            j = bisect.bisect_right(ts, t) - 1
            v += (e[j] if j >= 0 else e[0]) * weights[n] / totw
        comb.append(v)
    dmB = daily_from_ts(at, comb); datesB = sorted(dmB); valsB = [dmB[d] for d in datesB]
    mB = dmetrics(valsB)
    print('  >>> 组合B 收益%+7.1f%% MDD%5.1f%% 日Sharpe%5.2f  (%s → %s)' % (
        mB['total'] * 100, mB['mdd'] * 100, mB['sharpe'], datesB[0], datesB[-1]))

    print('\n=== B. 原美股突破策略 S7（同 8 只美股，同起始日，日线，1x）===')
    curveS, stS = run_usim_breakout(US_DATA, US8, START)
    datesS = [d for d, _ in curveS]; valsS = [v for _, v in curveS]
    mS = dmetrics(valsS)
    print('  S7 收益%+7.1f%% MDD%5.1f%% 日Sharpe%5.2f 平仓%3d 胜率%5.1f%% PF%4.2f | SPY %+.1f%%' % (
        mS['total'] * 100, mS['mdd'] * 100, mS['sharpe'], stS['trades'], stS['win_rate'],
        stS['pf'], stS['spy']))
    print('  曲线 %s → %s (%d 天)' % (datesS[0], datesS[-1], len(datesS)))

    print('\n=== C. 组合权重情景（日频净值近似：B 组合 + S7）===')
    sd = dict(zip(datesS, valsS))
    common = sorted(set(sd) & set(dmB))
    b0 = dmB[common[0]]; s0 = sd[common[0]]
    # 从共同起点归一到 100
    sB = {d: dmB[d] / b0 for d in common}; sS = {d: sd[d] / s0 for d in common}
    for label, wb, ws in [('B 100%', 1, 0), ('B 90% + S7 10%', .9, .1),
                          ('B 80% + S7 20%', .8, .2), ('B 70% + S7 30%', .7, .3),
                          ('S7 100%', 0, 1)]:
        arr = [100 * (wb * sB[d] + ws * sS[d]) for d in common]
        m = dmetrics(arr)
        print('  %-14s 收益%+7.1f%% MDD%5.1f%% 日Sharpe%5.2f' % (
            label, m['total'] * 100, m['mdd'] * 100, m['sharpe']))
    print('  （对齐窗口 %s → %s，%d 天）' % (common[0], common[-1], len(common)))


if __name__ == '__main__':
    main()
