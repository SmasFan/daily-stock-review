#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原美股模拟盘策略（S7 候选）日线回测：任意起始日/数据目录。

用法:
  python3 s7_usim_bt.py --data-dir /opt/dsr-bot/bt_us_data --start 2024-12-18
"""
import argparse
import csv
import datetime as dt
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, '/opt/dsr-bot')
from usim import config as ucfg, strategy as ustrat

US12 = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'META', 'TSLA', 'AMD', 'PLTR', 'COIN', 'HOOD', 'NFLX']


def load_daily_csv(data_dir, name):
    rows = []
    with open(os.path.join(data_dir, '%s_1d.csv' % name)) as f:
        for r in csv.DictReader(f):
            d = dt.datetime.fromtimestamp(int(r['ts']) / 1000, dt.timezone.utc).strftime('%Y-%m-%d')
            rows.append({'date': d, 'open': float(r['open']), 'high': float(r['high']),
                         'low': float(r['low']), 'close': float(r['close']),
                         'volume': float(r['volume'])})
    rows.sort(key=lambda x: x['date'])
    return rows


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


def run_usim_breakout(data_dir, syms, start):
    bars_map = {s: load_daily_csv(data_dir, s) for s in syms}
    bench = load_daily_csv(data_dir, 'SPY')
    idx = {s: {b['date']: i for i, b in enumerate(bars_map[s])} for s in syms}
    warm = max(ucfg.BREAKOUT_N, ucfg.SMA_SLOW, ucfg.ATR_N) + 5
    dates = [b['date'] for b in bench if b['date'] >= start]
    cash, pos, curve, trades = ucfg.CAPITAL, {}, [], []
    b_idx = {b['date']: i for i, b in enumerate(bench)}
    for n, d in enumerate(dates):
        close = {s: bars_map[s][idx[s][d]]['close'] for s in syms if d in idx[s]}
        for s in list(pos):
            px = close.get(s)
            if not px:
                continue
            p = pos[s]
            p['hold'] += 1
            reason, frac = ustrat.manage(p, px)
            if reason and p['hold'] >= 1:
                qty = p['qty'] if frac >= 1 else round(p['qty'] * frac, ucfg.QTY_DECIMALS)
                cash += qty * px
                p['qty'] -= qty
                trades.append([d, s, 'sell', qty, px, (px - p['avg']) * qty, reason])
                if frac >= 1:
                    pos.pop(s)
        if n + 1 < len(dates) and len(pos) < ucfg.MAX_POS:
            bi = b_idx.get(d)
            bench_bars = bench[:bi + 1] if bi is not None else []
            if ustrat.regime_ok(bench_bars):
                equity = cash + sum(p['qty'] * (close.get(s) or p['avg']) for s, p in pos.items())
                cands = []
                for s in syms:
                    i = idx[s].get(d)
                    if s in pos or i is None or i < warm or i + 1 >= len(bars_map[s]):
                        continue
                    sig = ustrat.evaluate(s, bars_map[s][:i + 1])
                    if sig:
                        cands.append(sig)
                cands.sort(key=lambda x: x['score'], reverse=True)
                for sig in cands:
                    if len(pos) >= ucfg.MAX_POS:
                        break
                    s = sig['symbol']
                    nxt = bars_map[s][idx[s][d] + 1]
                    px = nxt['open'] or nxt['close']
                    sig2 = dict(sig, price=px, stop=px - ucfg.STOP_ATR * sig['atr'])
                    qty = ustrat.size(equity, cash, sig2)
                    if qty <= 0 or qty * px > cash:
                        continue
                    cash -= qty * px
                    pos[s] = {'qty': qty, 'avg': px, 'stop': sig2['stop'], 'stop0': sig2['stop'],
                              'peak': px, 'atr': sig['atr'], 'took_half': False, 'hold': 0}
                    trades.append([nxt['date'], s, 'buy', qty, px, None, '突破'])
        curve.append((d, cash + sum(p['qty'] * (close.get(s) or p['avg']) for s, p in pos.items())))
    sells = [t for t in trades if t[2] == 'sell']
    wins = [t for t in sells if t[5] > 0]
    gw = sum(t[5] for t in wins)
    gl = -sum(t[5] for t in sells if t[5] <= 0)
    spy = (bench[-1]['close'] / bench[b_idx[dates[0]]]['close'] - 1) * 100 if dates else 0
    return curve, dict(trades=len(sells), win_rate=(len(wins) / len(sells) * 100 if sells else 0),
                       pf=(gw / gl if gl > 0 else 0), spy=spy)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data-dir', default=os.path.join(HERE, 'data'))
    ap.add_argument('--start', default='2024-12-18')
    ap.add_argument('--label', default='')
    a = ap.parse_args()
    curve, st = run_usim_breakout(a.data_dir, US12, a.start)
    dates = [d for d, _ in curve]; vals = [v for _, v in curve]
    m = dmetrics(vals)
    print('%-20s %s→%s 收益%+7.1f%% MDD%5.1f%% 日Sharpe%5.2f 平仓%3d 胜率%5.1f%% PF%4.2f | SPY %+.1f%%' % (
        a.label or a.start, dates[0] if dates else '-', dates[-1] if dates else '-',
        m['total'] * 100, m['mdd'] * 100, m['sharpe'], st['trades'], st['win_rate'],
        st['pf'], st['spy']))


if __name__ == '__main__':
    main()
