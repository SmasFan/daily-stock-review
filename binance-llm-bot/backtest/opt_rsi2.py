#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RSI(2) 均值回归策略优化：在币安永续 23 标的 + 美股 12 标的（2 年日线代理）双数据集检验。

基线：N=2、RSI<10 做多 / RSI>90 做空、SMA200 趋势过滤、RSI>60/<40 离场、3ATR 止损、5仓、2x*0.5risk。
"""
import bisect
import csv
import datetime as dt
import math
import os

import numpy as np

D_BN = '/opt/dsr-bot/binance-llm-bot/backtest/data'
D_US = '/opt/dsr-bot/bt_us_data'
US12 = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'META', 'TSLA', 'AMD', 'PLTR', 'COIN', 'HOOD', 'NFLX']
ALL = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
       'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
       'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']


def day_of(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime('%Y-%m-%d')


def atr_list(h, l, c, n=14):
    tr = [0.0] * len(c)
    for i in range(1, len(c)):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    out = [0.0] * len(c)
    if len(c) <= n:
        return out
    s = sum(tr[1:n + 1]); out[n] = s / n; a = 1.0 / n
    for i in range(n + 1, len(c)):
        out[i] = a * tr[i] + (1 - a) * out[i - 1]
    return out


def load_dir(data_dir, syms):
    out = {}
    for s in syms:
        rows = []
        p = os.path.join(data_dir, s + '_1d.csv')
        if not os.path.exists(p):
            continue
        with open(p) as f:
            for r in csv.DictReader(f):
                rows.append((int(r['ts']), float(r['open']), float(r['high']), float(r['low']),
                             float(r['close']), float(r['volume'])))
        out[s] = rows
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
    return dict(total=total, mdd=mdd, sharpe=float(r.mean() / sd * math.sqrt(252)) if sd else 0.0)


def run_rsi2(data_dir, syms, start, end=None, N=2, lo=10, hi=90, exit_lo=60, exit_hi=40,
             sma_n=200, stop_atr=3.0, lev=2.0, risk=0.5, max_pos=5, cooldown=2, fee=0.0004):
    raw = load_dir(data_dir, syms)
    bars_by = {}
    for s, rows in raw.items():
        if not rows:
            continue
        ts, o, h, l, c, v = [list(x) for x in zip(*rows)]
        n = len(c)
        cs = np.cumsum(np.insert(np.array(c, dtype=float), 0, 0.0))
        sma = [None] * n
        for i in range(n):
            if i >= sma_n - 1:
                sma[i] = (cs[i + 1] - cs[i + 1 - sma_n]) / sma_n
        rsi = [50.0] * n
        for i in range(N, n):
            gains = losses = 0.0
            for j in range(i - N + 1, i + 1):
                d = c[j] - c[j - 1]
                if d > 0: gains += d
                else: losses -= d
            if losses == 0:
                rsi[i] = 100.0
            elif gains == 0:
                rsi[i] = 0.0
            else:
                rs = (gains / N) / (losses / N)
                rsi[i] = 100.0 - 100.0 / (1 + rs)
        bars_by[s] = dict(d={'ts': ts, 'o': o, 'h': h, 'l': l, 'c': c},
                          ind=dict(rsi=rsi, sma=sma, atr=atr_list(h, l, c, 14)),
                          pos_idx={t: i for i, t in enumerate(ts)})
    ts_all = sorted({t for s in bars_by for t in bars_by[s]['d']['ts']})
    start_ms = int(dt.datetime.strptime(start, '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    end_ms = int(dt.datetime.strptime(end, '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000) if end else 10 ** 18
    ts_all = [t for t in ts_all if start_ms <= t <= end_ms]
    if len(ts_all) < 5:
        return dict(total=0, mdd=0, sharpe=0, trades=0, win=0, pf=0, days=0)
    START_EQ = 100.0
    realized = 0.0; eq = START_EQ; curve = []
    positions = {}; pend_open = {}; pend_close = set(); last_exit = {}
    n_win = n_loss = 0; gw = gl = 0.0; last_px = {}

    def close_pos(s, px, why, t):
        nonlocal realized, n_win, n_loss, gw, gl
        p = positions.pop(s)
        sign = 1 if p['side'] == 1 else -1
        gross = (px / p['entry'] - 1) * sign * p['notional']
        net = gross - (p['entry'] + px) * p['qty'] * fee
        realized += net
        if net > 0: n_win += 1; gw += net
        else: n_loss += 1; gl += -net
        last_exit[s] = t

    for ti, t in enumerate(ts_all):
        bars = {}
        for s, obj in bars_by.items():
            i = obj['pos_idx'].get(t)
            if i is not None:
                bars[s] = i
                last_px[s] = obj['d']['c'][i]
        for s in list(pend_close):
            if s in bars and s in positions:
                close_pos(s, bars_by[s]['d']['o'][bars[s]], '信号离场', t)
            pend_close.discard(s)
        for s in list(pend_open):
            side = pend_open.pop(s)
            if s in positions or s not in bars:
                continue
            o = bars_by[s]['d']['o'][bars[s]]
            ind = bars_by[s]['ind']; i = bars[s]
            sl = o - stop_atr * ind['atr'][i] if side == 1 else o + stop_atr * ind['atr'][i]
            notional = eq * lev * risk / max_pos
            if notional < 1 or stop_atr <= 0:
                if notional < 1: continue
                sl = -1
            realized -= notional * fee
            positions[s] = dict(side=side, entry=o, notional=notional, qty=notional / o, sl=sl, opened=t)
        for s, p in list(positions.items()):
            if s not in bars: continue
            i = bars[s]; d = bars_by[s]['d']; o = d['o'][i]; h = d['h'][i]; l = d['l'][i]
            if p['sl'] > 0:
                if p['side'] == 1 and l <= p['sl']:
                    close_pos(s, o if o < p['sl'] else p['sl'], '止损', t)
                elif p['side'] == -1 and h >= p['sl']:
                    close_pos(s, o if o > p['sl'] else p['sl'], '止损', t)
        for s, p in list(positions.items()):
            if s not in bars or s in pend_close: continue
            i = bars[s]; ind = bars_by[s]['ind']; c = bars_by[s]['d']['c']
            r = ind['rsi'][i]
            if p['side'] == 1 and r > exit_lo:
                pend_close.add(s)
            elif p['side'] == -1 and r < exit_hi:
                pend_close.add(s)
        cands = []
        for s, i in bars.items():
            if s in positions or s in pend_open: continue
            if s in last_exit:
                # cooldown in rows
                if ti - (bisect.bisect_left(ts_all, last_exit[s])) < cooldown: continue
            ind = bars_by[s]['ind']; c = bars_by[s]['d']['c']
            if i < sma_n or ind['sma'][i] is None: continue
            r = ind['rsi'][i]; m = ind['sma'][i]
            if c[i] > m and r < lo:
                cands.append((20 - r, s, 1))
            elif c[i] < m and r > hi:
                cands.append((r - 80, s, -1))
        slots = max_pos - len(positions) - len(pend_open)
        if slots > 0 and cands:
            seen = set()
            for sc, s, side in sorted(cands, reverse=True):
                if s in seen: continue
                seen.add(s); pend_open[s] = side
                if len(seen) >= slots: break
        eq = START_EQ + realized
        for s, p in positions.items():
            px = last_px.get(s, p['entry']); sign = 1 if p['side'] == 1 else -1
            eq += (px / p['entry'] - 1) * sign * p['notional']
            eq -= px * p['qty'] * fee
        curve.append((t, eq))
    for s in list(positions):
        close_pos(s, last_px.get(s, positions[s]['entry']), '结束', ts_all[-1])
    dm = {}
    for t, v in curve:
        dm[day_of(t)] = float(v)
    ds = [d for d in sorted(dm) if d >= start]
    m = dmetrics([dm[d] for d in ds])
    return dict(total=m['total'], mdd=m['mdd'], sharpe=m['sharpe'], trades=n_win + n_loss,
                win=(n_win / max(1, n_win + n_loss) * 100), pf=(gw / gl if gl > 0 else 0), days=len(ds))


def main():
    print('=== RSI2 策略优化（基线 N=2, <10/>90, SMA200, 3ATR, 5仓, 2x*0.5risk）===')
    variants = [
        ('baseline', {}),
        ('N=3', dict(N=3)),
        ('lo/hi 5/95', dict(lo=5, hi=95)),
        ('lo/hi 15/85', dict(lo=15, hi=85)),
        ('lo/hi 20/80', dict(lo=20, hi=80)),
        ('exit 50/50', dict(exit_lo=50, exit_hi=50)),
        ('exit 70/30', dict(exit_lo=70, exit_hi=30)),
        ('SMA50', dict(sma_n=50)),
        ('SMA100', dict(sma_n=100)),
        ('EMA? no-SMA(sma20)', dict(sma_n=20)),
        ('stop 2ATR', dict(stop_atr=2.0)),
        ('stop 4ATR', dict(stop_atr=4.0)),
        ('stop 0 (no stop)', dict(stop_atr=0)),
        ('maxpos 3', dict(max_pos=3)),
        ('maxpos 8', dict(max_pos=8)),
    ]
    print('\n-- 币安 23 标的（近3个月 2026-09-18→12-18）--')
    for lab, kw in variants:
        p = dict(N=2, lo=10, hi=90, exit_lo=60, exit_hi=40, sma_n=200, stop_atr=3.0, max_pos=5, lev=2.0, risk=0.5, cooldown=2)
        p.update(kw)
        r = run_rsi2(D_BN, ALL, '2026-09-18', '2026-12-18', **p)
        print('%-18s 收益%+7.1f%% MDD%5.1f%% Sh%5.2f 交易%3d 胜率%5.1f%% PF%4.2f' % (
            lab, r['total'] * 100, r['mdd'] * 100, r['sharpe'], r['trades'], r['win'], r['pf']))

    print('\n-- 美股 12 标的（2年日线代理 2024-12-18→2026-12-17）--')
    for lab, kw in variants:
        p = dict(N=2, lo=10, hi=90, exit_lo=60, exit_hi=40, sma_n=200, stop_atr=3.0, max_pos=5, lev=1.0, risk=0.5, cooldown=2)
        p.update(kw)
        r = run_rsi2(D_US, US12, '2024-12-18', '2026-12-17', **p)
        print('%-18s 收益%+7.1f%% MDD%5.1f%% Sh%5.2f 交易%3d 胜率%5.1f%% PF%4.2f' % (
            lab, r['total'] * 100, r['mdd'] * 100, r['sharpe'], r['trades'], r['win'], r['pf']))


if __name__ == '__main__':
    main()
