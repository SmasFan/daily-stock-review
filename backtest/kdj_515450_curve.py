#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""515450 周KDJ J<10 买入 / J>=50 卖出 / 止损5% 两年回测（vs 买入持有）。

口径：
  · 数据 data/cache/kline_long_515450_3200.json，窗口 2024-12-30 ~ 2026-12-25
  · 周线 KDJ(9,3,3) 按 ISO 周重采样；只用【上一完结周】的 J，次日开盘买（无未来函数）
  · 空仓才买；持仓期间新信号不加仓
  · J>=50 在周线确认后次日开盘卖；止损按盘中最低价触及 5% 成交
  · 10 万本金、整手 100 股、单边费 0.08%
输出：backtest/kdj_515450_curve.html + backtest/charts/kdj_515450_curve.png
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
        entry_th=10, exit_j=50, stop=0.05, fee=FEE):
    cash, shares, avg, buy_idx, buy_week = CAPITAL, 0, 0.0, None, None
    trades, curve = [], []
    for i in win_i:
        if shares > 0:
            stop_px = avg * (1 - stop)
            if lows[i] <= stop_px:
                cash += shares * stop_px * (1 - fee)
                trades.append(dict(entry=dates[buy_idx], exit=dates[i], px_in=avg, px_out=stop_px,
                                   ret=stop_px / avg * (1 - fee) - 1, days=i - buy_idx, why='止损5%'))
                shares = 0; avg = 0.0; buy_week = None
            else:
                pj, pw = prev[i]
                if pw is not None and pw > buy_week and pj >= exit_j:
                    cash += shares * opens[i] * (1 - fee)
                    trades.append(dict(entry=dates[buy_idx], exit=dates[i], px_in=avg, px_out=opens[i],
                                       ret=opens[i] / avg * (1 - fee) - 1, days=i - buy_idx, why='J>=50'))
                    shares = 0; avg = 0.0; buy_week = None
        if shares == 0:
            pj, pw = prev[i]
            if pj is not None and pj < entry_th:
                n = int(cash / (opens[i] * (1 + fee)) / LOT) * LOT
                if n > 0:
                    cash -= n * opens[i] * (1 + fee)
                    shares = n; avg = opens[i]; buy_idx = i; buy_week = pw
        curve.append(cash + shares * closes[i])
    if shares > 0:
        trades.append(dict(entry=dates[buy_idx], exit=dates[win_i[-1]], px_in=avg,
                           px_out=closes[win_i[-1]], ret=closes[win_i[-1]] / avg * (1 - fee) - 1,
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
        print('  %s 买%.3f → %s 卖%.3f  %+.2f%%  %d日  %s' % (
            t['entry'], t['px_in'], t['exit'], t['px_out'], t['ret'] * 100, t['days'], t['why']))
    out = os.path.join(BASE, 'backtest', 'kdj_515450_curve_data.json')
    json.dump(dict(dates=[dates[i] for i in win_i], strat=strat, bh=bh, trades=trades,
                   metrics=dict(strat=ms, bh=mb)), open(out, 'w'), ensure_ascii=False, indent=1)
    print('saved', out)


if __name__ == '__main__':
    main()
