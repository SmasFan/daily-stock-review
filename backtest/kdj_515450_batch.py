#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""515450 周KDJ J<10 买入 / J>80 减 1/3 / J>90 清仓 / 止损5% 两年回测。

口径同 backtest/kdj_515450_curve.py；输出 backtest/kdj_515450_batch.html。
"""
import datetime, json, math, os, statistics

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, 'data', 'cache', 'kline_long_515450_3200.json')
START, END = '2024-12-30', '2026-12-25'
FEE, CAPITAL, LOT = 0.0008, 100000.0, 100


def load():
    d = json.load(open(DATA))
    return d['dates'], d['opens'], d['closes'], d['highs'], d['lows']


def weekly_kdj(dates, highs, lows, closes, n=9):
    def iso(dt):
        return datetime.date.fromisoformat(dt).isocalendar()[:2]
    weeks, order = {}, []
    for i, dt in enumerate(dates):
        k = iso(dt)
        if k not in weeks:
            weeks[k] = dict(high=highs[i], low=lows[i], close=closes[i], start=dt, end=dt, idx=[])
            order.append(k)
        else:
            b = weeks[k]
            b['high'] = max(b['high'], highs[i]); b['low'] = min(b['low'], lows[i])
            b['close'] = closes[i]; b['end'] = dt
        weeks[k]['idx'].append(i)
    K = D = 50.0
    for wi, k in enumerate(order):
        w = weeks[k]; win = order[max(0, wi - n + 1):wi + 1]
        hh = max(weeks[x]['high'] for x in win); ll = min(weeks[x]['low'] for x in win)
        rsv = 50.0 if hh == ll else (w['close'] - ll) / (hh - ll) * 100
        K = 2 / 3 * K + 1 / 3 * rsv; D = 2 / 3 * D + 1 / 3 * K
        w['K'], w['D'], w['J'] = K, D, 3 * K - 2 * D
    prev = {}
    for wi, k in enumerate(order):
        sig = (weeks[order[wi - 1]]['J'], wi - 1) if wi > 0 else (None, None)
        for i in weeks[k]['idx']:
            prev[i] = sig
    return prev


def run(dates, opens, closes, highs, lows, prev, win_i,
        entry_th=10, steps=((80, 1/3), (90, 1.0)), stop=0.05, fee=FEE):
    cash, shares, avg, buy_idx, buy_week, step_i = CAPITAL, 0, 0.0, None, None, 0
    trades, curve = [], []
    for i in win_i:
        if shares > 0:
            pj, pw = prev[i]
            new_week = pw is not None and pw > buy_week
            stop_px = avg * (1 - stop)
            if lows[i] <= stop_px:
                cash += shares * stop_px * (1 - fee)
                trades.append(dict(entry=dates[buy_idx], exit=dates[i], px=stop_px,
                                   ret=stop_px / avg * (1 - fee) - 1, days=i - buy_idx, why='止损5%'))
                shares = 0; avg = 0.0; buy_week = None; step_i = 0
            elif new_week and pj is not None and step_i < len(steps) and pj > steps[step_i][0]:
                frac = steps[step_i][1]
                n = shares if frac >= 1.0 else int(shares * frac / 100) * 100
                if n <= 0:
                    n = shares
                cash += n * opens[i] * (1 - fee)
                trades.append(dict(entry=dates[buy_idx], exit=dates[i], px=opens[i], n=n,
                                   ret=opens[i] / avg * (1 - fee) - 1, days=i - buy_idx,
                                   why='J>%d减%d%%' % (steps[step_i][0], int(frac * 100))))
                shares -= n; step_i += 1
                if shares <= 0:
                    shares = 0; avg = 0.0; buy_week = None; step_i = 0
        if shares == 0:
            pj, pw = prev[i]
            if pj is not None and pj < entry_th:
                n = int(cash / (opens[i] * (1 + fee)) / LOT) * LOT
                if n > 0:
                    cash -= n * opens[i] * (1 + fee)
                    shares = n; avg = opens[i]; buy_idx = i; buy_week = pw; step_i = 0
        curve.append(cash + shares * closes[i])
    if shares > 0:
        trades.append(dict(entry=dates[buy_idx], exit=dates[win_i[-1]], px=closes[win_i[-1]], n=shares,
                           ret=closes[win_i[-1]] / avg * (1 - fee) - 1,
                           days=win_i[-1] - buy_idx, why='期末'))
    return curve, trades


def metrics(curve):
    r = [curve[i] / curve[i - 1] - 1 for i in range(1, len(curve))]
    sd = statistics.pstdev(r) if len(r) > 1 else 0.0
    sh = statistics.mean(r) / sd * math.sqrt(252) if sd > 0 else 0.0
    pk = curve[0]; mdd = 0.0
    for x in curve:
        pk = max(pk, x); mdd = max(mdd, (pk - x) / pk)
    return dict(total=curve[-1] / curve[0] - 1, ann=(curve[-1] / curve[0]) ** (252 / (len(curve) - 1)) - 1,
                mdd=mdd, sharpe=sh)


def main():
    dates, opens, closes, highs, lows = load()
    prev = weekly_kdj(dates, highs, lows, closes)
    win_i = [i for i, dt in enumerate(dates) if START <= dt <= END]
    strat, trades = run(dates, opens, closes, highs, lows, prev, win_i)
    n = int(CAPITAL / (opens[win_i[0]] * (1 + FEE)) / LOT) * LOT
    cash0 = CAPITAL - n * opens[win_i[0]] * (1 + FEE)
    bh = [cash0 + n * closes[i] for i in win_i]
    ms, mb = metrics(strat), metrics(bh)
    print('策略  总收益 %+.2f%%  年化 %+.2f%%  最大回撤 %.2f%%  Sharpe %.2f' % (
        ms['total'] * 100, ms['ann'] * 100, ms['mdd'] * 100, ms['sharpe']))
    print('买入持有 总收益 %+.2f%%  年化 %+.2f%%  最大回撤 %.2f%%  Sharpe %.2f' % (
        mb['total'] * 100, mb['ann'] * 100, mb['mdd'] * 100, mb['sharpe']))
    for t in trades:
        print('  %s → %s %s 卖%.3f %+.2f%% %d日' % (
            t['entry'], t['exit'], t['why'], t['px'], t['ret'] * 100, t['days']))
    out = os.path.join(BASE, 'backtest', 'kdj_515450_batch_data.json')
    json.dump(dict(dates=[dates[i] for i in win_i], strat=strat, bh=bh, trades=trades,
                   metrics=dict(strat=ms, bh=mb)), open(out, 'w'), ensure_ascii=False, indent=1)
    print('saved', out)


if __name__ == '__main__':
    main()
