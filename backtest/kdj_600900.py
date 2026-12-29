#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""600900 长江电力 周线KDJ波段回测（J<10 主版本 + J<20 对照）。

口径：
  · 数据 data/cache/kline_long_600900_3200.json，窗口 2024-12-30 ~ 数据截止（最后完整周 2026-12-25）
  · 周线按 ISO 周重采样，只聚合 high/low/close；KDJ(9,3,3) 从 2013 年起算预热，K=D=50 起始
  · 信号只用完整周收盘后的 J 值：J<阈值 的每个完整周在次交易日开盘各买一笔独立仓位
    （连续信号周各自买入，不跳过、不加仓到已有仓位）；J>80 的每个完整周在次交易日开盘
    一次性清掉全部未平仓；(卖出价-买入价)/买入价，不计手续费
"""
import datetime
import json
import os
import statistics

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, 'data', 'cache', 'kline_long_600900_3200.json')
START = '2024-12-30'
ENTRY_THS = [('J<10', 10.0), ('J<20', 20.0)]
EXIT_TH = 80.0


def load():
    d = json.load(open(DATA))
    return d['dates'], d['opens'], d['closes'], d['highs'], d['lows']


def weekly_kdj(dates, highs, lows, closes, n=9):
    weeks, order = {}, []
    for i, dt in enumerate(dates):
        year, week, _ = datetime.date.fromisoformat(dt).isocalendar()
        key = (year, week)
        if key not in weeks:
            weeks[key] = dict(year=year, week=week, high=highs[i], low=lows[i],
                              close=closes[i], start=dt, end=dt, last_idx=i)
            order.append(key)
        else:
            w = weeks[key]
            w['high'] = max(w['high'], highs[i])
            w['low'] = min(w['low'], lows[i])
            w['close'] = closes[i]
            w['end'] = dt
            w['last_idx'] = i
    k, d = 50.0, 50.0
    for wi, key in enumerate(order):
        w = weeks[key]
        win = order[max(0, wi - n + 1):wi + 1]
        hh = max(weeks[x]['high'] for x in win)
        ll = min(weeks[x]['low'] for x in win)
        rsv = 50.0 if hh == ll else (w['close'] - ll) / (hh - ll) * 100
        k = 2 / 3 * k + 1 / 3 * rsv
        d = 2 / 3 * d + 1 / 3 * k
        w['J'] = 3 * k - 2 * d
    return [weeks[key] for key in order]


def run(dates, opens, weeks, entry_th):
    entries, exits = {}, {}
    for w in weeks:
        nxt = w['last_idx'] + 1
        if nxt >= len(dates):
            continue
        if dates[nxt] < START:
            continue
        if w['J'] < entry_th:
            entries[nxt] = w
        if w['J'] > EXIT_TH:
            exits[nxt] = w
    lots, trades = [], []
    for i, dt in enumerate(dates):
        if dt < START:
            continue
        if i in exits and lots:
            for buy_idx, sig in lots:
                px_in, px_out = opens[buy_idx], opens[i]
                trades.append(dict(
                    entry=dates[buy_idx], px_in=px_in, exit=dt, px_out=px_out,
                    ret=px_out / px_in - 1,
                    days=(datetime.date.fromisoformat(dt)
                          - datetime.date.fromisoformat(dates[buy_idx])).days,
                    week='%d-W%02d' % (sig['year'], sig['week']), j=sig['J'],
                    sig_end=sig['end']))
            lots = []
        if i in entries:
            lots.append((i, entries[i]))
    return trades


def report(title, trades):
    rets = [t['ret'] for t in trades]
    wins = sum(r > 0 for r in rets)
    print('【%s】' % title)
    if not trades:
        print('  无交易')
        return
    print('  总交易笔数 %d  胜率 %.1f%%  平均收益 %+.2f%%  最大单笔 %+.2f%%  '
          '最小单笔 %+.2f%%  平均持有 %.1f 天' % (
              len(trades), wins / len(trades) * 100,
              statistics.mean(rets) * 100, max(rets) * 100, min(rets) * 100,
              statistics.mean(t['days'] for t in trades)))
    for t in trades:
        print('  买 %s @%.2f → 卖 %s @%.2f  %+.2f%%  持有%d天  '
              '信号周 %s(J=%.2f, 周末%s)' % (
                  t['entry'], t['px_in'], t['exit'], t['px_out'],
                  t['ret'] * 100, t['days'], t['week'], t['j'], t['sig_end']))


def main():
    dates, opens, closes, highs, lows = load()
    weeks = weekly_kdj(dates, highs, lows, closes)
    complete = [w for w in weeks if w['end'] < dates[-1]]
    print('600900 长江电力 周线KDJ波段回测')
    print('窗口 %s ~ %s（最后完整周 %s ~ %s），KDJ(9,3,3)，J>%.0f 清仓，不计手续费\n' % (
        START, dates[-1], complete[-1]['start'], complete[-1]['end'], EXIT_TH))
    for title, th in ENTRY_THS:
        report(title, run(dates, opens, weeks, th))
        print()


if __name__ == '__main__':
    main()
