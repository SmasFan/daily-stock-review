#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开盘时段过滤回测：按 1h K 的日内位置对比 perp 策略开仓表现。"""
import argparse
import csv
import datetime as dt
import glob
import json
import math
import os

MOM_N = 12
MOM_TH = 0.03
EXIT_TH = 0.01
SL_PCT = 0.08
TP_PCT = 0.12
GIVE_BACK = 0.5
FEE = 0.0004
LEV = 5.0
RISK = 0.8
MAX_POS = 12
START_CASH = 100.0


def load_data(data_dir, start_date=None, end_date=None):
    closes, times = {}, set()
    for path in glob.glob(os.path.join(data_dir, '*_1h.csv')):
        sym = os.path.basename(path)[:-7]
        rows = list(csv.DictReader(open(path)))
        closes[sym] = {int(r['ts']): float(r['close']) for r in rows}
        for r in rows:
            times.add(int(r['ts']))
    ts = sorted(times)
    if start_date:
        t0 = int(dt.datetime.fromisoformat(start_date).replace(
            tzinfo=dt.timezone.utc).timestamp() * 1000)
        ts = [t for t in ts if t >= t0]
    if end_date:
        t1 = int(dt.datetime.fromisoformat(end_date).replace(
            tzinfo=dt.timezone.utc).timestamp() * 1000)
        ts = [t for t in ts if t <= t1]
    return sorted(closes), closes, ts


def simulate(syms, closes, ts, allowed_hours, start_i=25, mom_n=MOM_N,
             mom_th=MOM_TH, exit_th=EXIT_TH, sl=SL_PCT, tp=TP_PCT,
             lev=LEV, risk=RISK, max_pos=MAX_POS, fee=FEE):
    pos, realized, trades, curve = {}, 0.0, [], []

    def equity(px):
        eq = START_CASH + realized
        for s, p in pos.items():
            q = px.get(s, p['entry'])
            sign = 1 if p['side'] == 'long' else -1
            eq += (q / p['entry'] - 1) * sign * p['notional']
        return eq

    for i in range(start_i, len(ts)):
        hour = dt.datetime.fromtimestamp(ts[i] / 1000, dt.timezone.utc).hour
        cur_ts = ts[i]
        px = {s: closes[s][cur_ts] for s in syms if closes[s].get(cur_ts) is not None}
        for s in list(pos):
            p, q = pos[s], px.get(s)
            if not q:
                continue
            sign = 1 if p['side'] == 'long' else -1
            gain = (q / p['entry'] - 1) * sign
            p['peak'] = max(p['peak'], gain)
            reason = ''
            if gain <= -sl:
                reason = 'sl'
            elif gain >= tp:
                reason = 'tp'
            elif p['peak'] >= tp * 0.6 and gain <= p['peak'] * (1 - GIVE_BACK):
                reason = 'giveback'
            prev_ts = cur_ts - mom_n * 3600000
            prev_px = closes[s].get(prev_ts)
            if prev_px is not None:
                mom = q / prev_px - 1
                if abs(mom) < exit_th or (mom > 0 and p['side'] == 'short') or \
                        (mom < 0 and p['side'] == 'long'):
                    reason = 'sig'
            if reason:
                net = (q / p['entry'] - 1) * sign * p['notional'] - p['notional'] * fee * 2
                realized += net
                trades.append({'i': i, 'sym': s, 'side': p['side'], 'pnl': net,
                               'reason': reason, 'notional': p['notional']})
                del pos[s]

        eq = equity(px)
        cands = []
        if hour in allowed_hours:
            for s in syms:
                if s in pos or s not in px or \
                        closes[s].get(cur_ts - mom_n * 3600000) is None:
                    continue
                mom = closes[s][cur_ts] / closes[s][cur_ts - mom_n * 3600000] - 1
                if abs(mom) > mom_th:
                    cands.append((abs(mom), s, 'long' if mom > 0 else 'short'))
        cands.sort(reverse=True)
        for _, s, side in cands[:max_pos - len(pos)]:
            pos[s] = {'side': side, 'entry': px[s], 'peak': 0.0,
                      'notional': eq * lev * risk / max_pos}
        curve.append(equity(px))

    peak, mdd = START_CASH, 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak * 100)
    rets = [curve[k] / curve[k - 1] - 1 for k in range(1, len(curve))]
    mean = sum(rets) / len(rets) if rets else 0.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in rets) / len(rets)) if rets else 0.0
    wins = [t for t in trades if t['pnl'] > 0]
    return {
        'ret_pct': curve[-1] / START_CASH * 100 - 100 if curve else 0.0,
        'mdd_pct': mdd,
    'sharpe': mean / sd * math.sqrt(24 * 365) if sd else 0.0,
        'trades': trades,
        'win_pct': len(wins) / len(trades) * 100 if trades else 0.0,
        'avg_pnl': sum(t['pnl'] for t in trades) / len(trades) if trades else 0.0,
        'trades_n': len(trades),
        'allowed_hours': sorted(allowed_hours),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data-dir', default=os.path.join(os.path.dirname(__file__), 'data_perp30_2y'))
    ap.add_argument('--start-date', default=None)
    ap.add_argument('--end-date', default=None)
    ap.add_argument('--days', type=float, default=None)
    ap.add_argument('--mom-th', type=float, default=MOM_TH)
    ap.add_argument('--mom-n', type=int, default=MOM_N)
    ap.add_argument('--exit-pct', type=float, default=EXIT_TH)
    ap.add_argument('--sl', type=float, default=SL_PCT)
    ap.add_argument('--tp', type=float, default=TP_PCT)
    ap.add_argument('--lev', type=float, default=LEV)
    ap.add_argument('--fee', type=float, default=FEE)
    ap.add_argument('--risk', type=float, default=RISK)
    ap.add_argument('--max-pos', type=int, default=MAX_POS)
    args = ap.parse_args()
    syms, closes, ts = load_data(args.data_dir)
    if args.days:
        start = max(0, len(ts) - int(args.days * 24))
    else:
        start = MOM_N + 1
    variants = {
        'all': set(range(24)),
        'not_0': set(range(1, 24)),
        'not_0_1': set(range(2, 24)),
        'not_0_1_2': set(range(3, 24)),
        'only_0_1': {0, 1},
    }
    out = {}
    print('%-12s %8s %7s %7s %6s %6s %8s' % ('variant', 'ret', 'mdd', 'sharpe', 'trades', 'win', 'avg'))
    for name, hours in variants.items():
        r = simulate(syms, closes, ts, hours, start_i=start, mom_n=args.mom_n,
                     mom_th=args.mom_th, exit_th=args.exit_pct, sl=args.sl,
                     tp=args.tp, lev=args.lev, risk=args.risk,
                     max_pos=args.max_pos, fee=args.fee)
        out[name] = r
        if name == 'all':
            all_trades = r['trades']
        print('%-12s %+7.1f%% %6.1f%% %7.2f %6d %5.1f%% %+7.3f' % (
            name, r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades_n'], r['win_pct'], r['avg_pnl']))
    buckets = {}
    for t in all_trades:
        hour = dt.datetime.fromtimestamp(ts[t['i']] / 1000, dt.timezone.utc).hour
        buckets.setdefault(hour, []).append(t)
    print('\nhour  trades  pnl      avg      win')
    for hour in range(24):
        xs = buckets.get(hour, [])
        if not xs:
            continue
        pnl = sum(t['pnl'] for t in xs)
        win = sum(t['pnl'] > 0 for t in xs) / len(xs) * 100
        print('%4d %6d %+8.2f %+8.3f %5.1f%%' % (hour, len(xs), pnl, pnl / len(xs), win))
    with open(os.path.join(os.path.dirname(__file__), 'PERP_OPEN_FILTER.md'), 'w') as f:
        f.write('# 开盘时段过滤回测\n\n')
        f.write('- 数据：`backtest/%s`，%s~%s\n' % (
            os.path.basename(args.data_dir.rstrip('/')),
            dt.datetime.fromtimestamp(ts[start] / 1000, dt.timezone.utc).date(),
            dt.datetime.fromtimestamp(ts[-1] / 1000, dt.timezone.utc).date()))
        f.write('- 口径：开仓阈值 %.1f%%、离场 %.1f%%、%d 仓、%.0fx、总名义 %.1fx、手续费 0.04%%\n' % (
            args.mom_th * 100, args.exit_pct * 100, args.max_pos, args.lev,
            args.lev * args.risk))
        f.write('- 费率：单边 %.2f%%\n' % (args.fee * 100))
        f.write('- allowed_hours 是允许新开仓的 UTC 小时；已有持仓仍按原规则离场\n\n')
        f.write('| 变体 | 收益 | 最大回撤 | Sharpe | 交易 | 胜率 | 平均单笔 |\n|---|---:|---:|---:|---:|---:|---:|\n')
        for name in out:
            r = out[name]
            f.write('| %s | %+.1f%% | %.1f%% | %.2f | %d | %.1f%% | %+.3f |\n' % (
                name, r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades_n'], r['win_pct'], r['avg_pnl']))


if __name__ == '__main__':
    main()
