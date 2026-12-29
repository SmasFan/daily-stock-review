#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""永续动量策略的「回踩确认」回测。

对比：
  baseline        : 动量达到阈值后立即开仓（当前实盘口径）
  pullback        : 动量达阈值后先观察，价格从极值回撤到阈值才开仓
  pullback+bar    : 回踩后，下一根 1h K 收盘重新转强才开仓
  pullback+ma20   : 回踩后，收盘回到 20 小时均线正确一侧才开仓
  pullback+bar_ma : 同时满足转强 K 与 MA20 确认

口径与实盘一致：12 小时动量、美股 8% / 其他 5%、美股优先、
UTC 0/1 点禁开、12 仓、5x、risk 1.0、双边各 0.04% 手续费。
可选 --funding-dir 计入币安永续历史资金费率（正费率多头付、空头收，按持仓名义
在结算整点扣/收），默认不计。未计滑点。
"""
import argparse
import csv
import datetime as dt
import glob
import math
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
BOT = os.path.dirname(BASE)
sys.path.insert(0, BOT)
from perp_sim import CONTRACTS  # noqa: E402

MOM_N = 12
MA_N = 20
EXIT_TH = 0.01
SL_PCT = 0.08
TP_PCT = 0.12
GIVE_BACK = 0.5
FEE = 0.0004
LEV = 5.0
RISK = 1.0
MAX_POS = 12
START_CASH = 100.0
US_TH = 0.08
OTHER_TH = 0.05


def load_data(data_dir):
    files = sorted(glob.glob(os.path.join(data_dir, '*_1h.csv')))
    raw = {}
    for path in files:
        key = os.path.basename(path)[:-7]
        rows = list(csv.DictReader(open(path)))
        raw[key] = {int(r['ts']): float(r['close']) for r in rows}

    contracts = {}
    for sym, name, group in CONTRACTS:
        key = sym[:-4]
        if key in raw:
            contracts[key] = {'sym': sym, 'name': name, 'group': group}

    ts = sorted({t for rows in raw.values() for t in rows})
    closes = {key: raw[key] for key in contracts}

    mom, ma20, prev_close = {}, {}, {}
    for key, px in closes.items():
        m, a, pc = {}, {}, {}
        for t in ts:
            c = px.get(t)
            if c is None:
                continue
            p12 = px.get(t - MOM_N * 3600000)
            if p12 is not None:
                m[t] = c / p12 - 1
            vals = [px.get(t - k * 3600000) for k in range(MA_N)]
            if all(v is not None for v in vals):
                a[t] = sum(vals) / MA_N
            p0 = px.get(t - 3600000)
            if p0 is not None:
                pc[t] = p0
        mom[key], ma20[key], prev_close[key] = m, a, pc

    return contracts, closes, mom, ma20, prev_close, ts


def load_funding(funding_dir):
    """读取 *_funding.csv，返回 {key: {结算整点 ms: fundingRate}}。"""
    out = {}
    for path in glob.glob(os.path.join(funding_dir, '*_funding.csv')):
        key = os.path.basename(path)[:-12]
        rates = {}
        for r in csv.DictReader(open(path)):
            hour = (int(r['fundingTime']) // 3600000) * 3600000
            rates[hour] = float(r['fundingRate'])
        out[key] = rates
    return out


def simulate(contracts, closes, mom, ma20, prev_close, ts,
             us_th=US_TH, other_th=OTHER_TH, exit_th=EXIT_TH,
             sl=SL_PCT, tp=TP_PCT, lev=LEV, risk=RISK, max_pos=MAX_POS,
             fee=FEE, block_hours=(0, 1), us_priority=True,
             pullback=0.0, confirm='baseline', min_mom_ratio=0.5,
             max_wait=24, start_date=None, end_date=None, funding=None):
    keys = list(contracts)
    pos, realized, trades, curve = {}, 0.0, [], []
    funding_paid = 0.0
    funding_by_side = {'long': 0.0, 'short': 0.0}
    watch, was_above = {}, {}
    blocked = set(block_hours)
    start_i = MOM_N + 1
    if start_date:
        t0 = int(dt.datetime.fromisoformat(start_date).replace(
            tzinfo=dt.timezone.utc).timestamp() * 1000)
        start_i = max(start_i, next((j for j, t in enumerate(ts) if t >= t0), len(ts)))
    end_i = len(ts)
    if end_date:
        t1 = int(dt.datetime.fromisoformat(end_date).replace(
            tzinfo=dt.timezone.utc).timestamp() * 1000)
        end_i = next((j + 1 for j, t in enumerate(ts) if t > t1), len(ts))

    for i in range(start_i, end_i):
        cur_ts = ts[i]
        hour = dt.datetime.fromtimestamp(cur_ts / 1000, dt.timezone.utc).hour
        px = {k: closes[k][cur_ts] for k in keys if closes[k].get(cur_ts) is not None}

        # 资金费在整点结算：本根 K 开始前已持有的仓位（上一根收盘开的）参与结算。
        if funding:
            for k, p in pos.items():
                rate = funding.get(k, {}).get(cur_ts)
                if not rate:
                    continue
                sign = 1 if p['side'] == 'long' else -1
                cost = p['notional'] * rate * sign
                realized -= cost
                funding_paid += cost
                funding_by_side[p['side']] += cost

        for k in list(pos):
            p, q = pos[k], px.get(k)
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
            m = mom[k].get(cur_ts)
            if m is not None and (abs(m) < exit_th or
                                  (m > 0 and p['side'] == 'short') or
                                  (m < 0 and p['side'] == 'long')):
                reason = 'sig'
            if reason:
                net = (q / p['entry'] - 1) * sign * p['notional'] - p['notional'] * fee * 2
                realized += net
                trades.append({'i': i, 'ts': cur_ts, 'sym': k, 'side': p['side'],
                               'pnl': net, 'reason': reason, 'notional': p['notional'],
                               'group': contracts[k]['group']})
                del pos[k]

        def equity():
            eq = START_CASH + realized
            for k, p in pos.items():
                q = px.get(k, p['entry'])
                sign = 1 if p['side'] == 'long' else -1
                eq += (q / p['entry'] - 1) * sign * p['notional']
            return eq

        eq = equity()
        cands = []
        for k in keys:
            if k in pos or k not in px:
                continue
            m = mom[k].get(cur_ts)
            if m is None:
                continue
            th = us_th if contracts[k]['group'] == 'us' else other_th
            side = 'long' if m > 0 else 'short'
            if abs(m) <= th:
                was_above[k] = False
                watch.pop(k, None)
                continue

            if pullback <= 0:
                if hour not in blocked:
                    cands.append((abs(m), k, side))
                was_above[k] = True
                continue

            # 动量首次突破阈值，只开始观察，不直接追单。
            if k not in watch and not was_above.get(k, False):
                watch[k] = {'side': side, 'extreme': px[k], 'ts': cur_ts}
            was_above[k] = True
            w = watch.get(k)
            if not w:
                continue
            if cur_ts - w['ts'] > max_wait * 3600000:
                watch.pop(k, None)
                was_above[k] = False
                continue
            if w['side'] != side:
                watch.pop(k, None)
                was_above[k] = False
                continue

            if side == 'long':
                w['extreme'] = max(w['extreme'], px[k])
                in_pullback = px[k] <= w['extreme'] * (1 - pullback)
            else:
                w['extreme'] = min(w['extreme'], px[k])
                in_pullback = px[k] >= w['extreme'] * (1 + pullback)

            if not in_pullback or hour in blocked:
                continue
            if abs(m) < max(exit_th, th * min_mom_ratio):
                continue
            prev = prev_close[k].get(cur_ts)
            ma = ma20[k].get(cur_ts)
            bar_ok = prev is not None and (
                (side == 'long' and px[k] > prev) or
                (side == 'short' and px[k] < prev))
            ma_ok = ma is not None and (
                (side == 'long' and px[k] >= ma) or
                (side == 'short' and px[k] <= ma))
            ok = True
            if 'bar' in confirm:
                ok = ok and bar_ok
            if 'ma' in confirm:
                ok = ok and ma_ok
            if ok:
                cands.append((abs(m), k, side))

        if us_priority:
            cands.sort(key=lambda x: (contracts[x[1]]['group'] == 'us', x[0]), reverse=True)
        else:
            cands.sort(reverse=True)
        for _, k, side in cands[:max_pos - len(pos)]:
            pos[k] = {'side': side, 'entry': px[k], 'peak': 0.0,
                      'notional': eq * lev * risk / max_pos}
            watch.pop(k, None)
            was_above[k] = True

        curve.append(equity())

    peak, mdd = START_CASH, 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak * 100)
    rets = [curve[j] / curve[j - 1] - 1 for j in range(1, len(curve))]
    mean = sum(rets) / len(rets) if rets else 0.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in rets) / len(rets)) if rets else 0.0
    wins = [t for t in trades if t['pnl'] > 0]
    us_trades = [t for t in trades if t['group'] == 'us']
    return {
        'ret_pct': curve[-1] / START_CASH * 100 - 100 if curve else 0.0,
        'mdd_pct': mdd,
        'sharpe': mean / sd * math.sqrt(24 * 365) if sd else 0.0,
        'trades': trades,
        'trades_n': len(trades),
        'win_pct': len(wins) / len(trades) * 100 if trades else 0.0,
        'avg_pnl': sum(t['pnl'] for t in trades) / len(trades) if trades else 0.0,
        'us_trades_pct': len(us_trades) / len(trades) * 100 if trades else 0.0,
        'funding_paid': funding_paid,
        'funding_by_side': funding_by_side,
    }


def fmt_row(name, r):
    return '| %s | %+.1f%% | %.1f%% | %.2f | %d | %.1f%% | %+.3f | %.1f%% |' % (
        name, r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades_n'],
        r['win_pct'], r['avg_pnl'], r['us_trades_pct'])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data-dir', default=os.path.join(BASE, 'data_perp_us'))
    ap.add_argument('--us-th', type=float, default=US_TH)
    ap.add_argument('--other-th', type=float, default=OTHER_TH)
    ap.add_argument('--exit', type=float, default=EXIT_TH)
    ap.add_argument('--sl', type=float, default=SL_PCT)
    ap.add_argument('--tp', type=float, default=TP_PCT)
    ap.add_argument('--lev', type=float, default=LEV)
    ap.add_argument('--risk', type=float, default=RISK)
    ap.add_argument('--max-pos', type=int, default=MAX_POS)
    ap.add_argument('--fee', type=float, default=FEE)
    ap.add_argument('--pullbacks', default='0.005,0.01,0.015,0.02,0.03')
    ap.add_argument('--funding-dir', default=None)
    ap.add_argument('--max-wait', type=int, default=24)
    ap.add_argument('--start-date', default=None)
    ap.add_argument('--end-date', default=None)
    ap.add_argument('--out-csv', default='perp_pullback_results.csv')
    ap.add_argument('--out-md', default='PERP_PULLBACK.md')
    args = ap.parse_args()

    contracts, closes, mom, ma20, prev_close, ts = load_data(args.data_dir)
    print('data: %d symbols, %s ~ %s' % (
        len(contracts),
        dt.datetime.fromtimestamp(ts[0] / 1000, dt.timezone.utc).date(),
        dt.datetime.fromtimestamp(ts[-1] / 1000, dt.timezone.utc).date()))
    funding = load_funding(args.funding_dir) if args.funding_dir else None
    common = dict(us_th=args.us_th, other_th=args.other_th, exit_th=args.exit,
                  sl=args.sl, tp=args.tp, lev=args.lev, risk=args.risk,
                  max_pos=args.max_pos, fee=args.fee, max_wait=args.max_wait,
                  start_date=args.start_date, end_date=args.end_date,
                  funding=funding)
    rows = []

    base = simulate(contracts, closes, mom, ma20, prev_close, ts, **common)
    rows.append(('baseline 直接追', base))
    print(fmt_row('baseline', base))

    for pp in [float(x) for x in args.pullbacks.split(',') if x.strip()]:
        for confirm in ('none', 'bar', 'ma', 'bar_ma'):
            r = simulate(contracts, closes, mom, ma20, prev_close, ts,
                         **common, pullback=pp, confirm=confirm)
            label = '回踩 %.1f%% + %s' % (pp * 100, confirm)
            rows.append((label, r))
            print(fmt_row(label, r))

    out_csv = os.path.join(BASE, args.out_csv)
    with open(out_csv, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['variant', 'ret_pct', 'mdd_pct', 'sharpe', 'trades', 'win_pct',
                    'avg_pnl', 'us_trades_pct'])
        for label, r in rows:
            w.writerow([label, round(r['ret_pct'], 3), round(r['mdd_pct'], 3),
                        round(r['sharpe'], 3), r['trades_n'], round(r['win_pct'], 3),
                        round(r['avg_pnl'], 5), round(r['us_trades_pct'], 3)])

    out_md = os.path.join(BASE, args.out_md)
    with open(out_md, 'w') as f:
        f.write('# 永续动量回踩确认回测\n\n')
        f.write('- 数据：`backtest/%s`，%d 标的，%s ~ %s（1h 收盘价）\n' % (
            os.path.basename(args.data_dir.rstrip('/')), len(contracts),
            dt.datetime.fromtimestamp(ts[0] / 1000, dt.timezone.utc).date(),
            dt.datetime.fromtimestamp(ts[-1] / 1000, dt.timezone.utc).date()))
        f.write('- 口径：12h 动量；美股阈值 %.1f%%、其他 %.1f%%；离场 %.1f%%；'
                '%.0fx、risk %.1f、%d 仓；双边各 %.2f%% 手续费；UTC 0/1 禁开\n' % (
                    args.us_th * 100, args.other_th * 100, args.exit * 100,
                    args.lev, args.risk, args.max_pos, args.fee * 100))
        f.write('- 回踩：动量首次突破阈值后，从观察期极值回撤达到阈值，'
                '且同向动量仍高于开仓阈值的 %.0f%%，最多等待 %d 小时\n' % (
                    0.5 * 100, args.max_wait))
        if funding:
            f.write('- 已按 `backtest/%s` 计入币安永续历史资金费率（正费率多头付、空头收，%d 标的）\n' % (
                os.path.basename(args.funding_dir.rstrip('/')), len(funding)))
        else:
            f.write('- 未计资金费\n')
        f.write('- 未计滑点；数据样本较短（多个标的 2026 年中后上市）\n')
        f.write('- 资金费合计（正=净支付）：%s\n\n' % ', '.join(
            '%s %.2fU（多 %.2f / 空 %.2f）' % (label, r['funding_paid'],
                r['funding_by_side']['long'], r['funding_by_side']['short']) for label, r in rows))
        f.write('| 变体 | 收益 | 最大回撤 | Sharpe | 交易 | 胜率 | 平均单笔 | 美股交易占比 |\n')
        f.write('|---|---:|---:|---:|---:|---:|---:|---:|\n')
        for label, r in rows:
            f.write(fmt_row(label, r) + '\n')
    print('wrote', out_csv, out_md)


if __name__ == '__main__':
    main()
