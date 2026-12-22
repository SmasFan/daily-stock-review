#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""15m 短线策略回测：MACD + KDJ 判趋势，选股/买卖叠加「AI 过滤层」。

说明（诚实标注）：
  - 真实 LLM 无法对历史逐根 K 线确定性复现（无历史缓存、温度非确定、还有数据/成本问题），
    因此回测里的「AI 判断」用一套**可复现的多因子 AI 代理**：
      趋势(EMA50 同侧) + MACD 柱方向/扩张 + KDJ 区间/方向 + 量能放大 + ATR 波动区间；
    实盘可将该层替换为 llm_gate 调用（失败放行），回测只验证底层 MACD+KDJ 规则和
    「质量过滤」有没有效果。
  - 数据：币安 TradFi 永续主网 15m K 线（backtest/download_binance_15m.py），
    合约 2026-01~07 才上线，所以主窗口是 2026-07-16 → 2026-12-18（约 5 个月）。
  - 规则（15m 收盘算信号，下一根开盘成交；5x 杠杆；双边各 0.04% 手续费）：
      * 多头状态：DIF > DEA 且 K > D；空头状态：DIF < DEA 且 K < D
      * 做多/做空状态刚成立且 J 未极端（<85 / >15）→ 候选
      * AI 代理评分低于阈值 → 否决候选（选股）或触发持仓离场（复核）
      * 持仓：反向状态 / AI 降级 → 下一根开盘平仓；固定止损/止盈用当根高低点触发
      * 组合：最多 MAX_POS=5 个仓位，单笔名义 = 权益 × 5x × 0.5 / 5，按评分取前几名

用法: python3 backtest_15m_ai.py
"""
import bisect
import csv
import datetime as dt
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA15 = os.environ.get('BN15M_DIR', '/opt/dsr-bot/bn15m')
ALL23 = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
         'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
         'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']
US8 = ['NVDA', 'GOOGL', 'AMZN', 'META', 'TSLA', 'PLTR', 'COIN', 'HOOD']

START_EQUITY = 100.0
LEV = 5.0
RISK = 0.5
MAX_POS = 5
FEE = 0.0004


def ts_of(d):
    return int(dt.datetime.strptime(d, '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def load15(sym, start_ms):
    ts, o, h, l, c, v = [], [], [], [], [], []
    with open(os.path.join(DATA15, sym + '_15m.csv')) as f:
        for r in csv.DictReader(f):
            t = int(r['ts'])
            if t < start_ms:
                continue
            ts.append(t); o.append(float(r['open'])); h.append(float(r['high']))
            l.append(float(r['low'])); c.append(float(r['close'])); v.append(float(r['volume']))
    return dict(ts=ts, o=o, h=h, l=l, c=c, v=v)


def ema_list(x, n):
    a = 2.0 / (n + 1)
    out = [x[0]]
    for i in range(1, len(x)):
        out.append(a * x[i] + (1 - a) * out[-1])
    return out


def rma_list(x, n):
    out = [0.0] * len(x)
    if len(x) < n:
        return out
    s = sum(x[1:n + 1])
    out[n] = s / n
    a = 1.0 / n
    for i in range(n + 1, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def indicators(d):
    c, h, l, v = d['c'], d['h'], d['l'], d['v']
    n = len(c)
    e12, e26 = ema_list(c, 12), ema_list(c, 26)
    dif = [e12[i] - e26[i] for i in range(n)]
    dea = ema_list(dif, 9)
    hist = [(dif[i] - dea[i]) * 2 for i in range(n)]
    # KDJ 9,3,3
    k = [50.0] * n; dd = [50.0] * n; j = [50.0] * n
    for i in range(n):
        lo = min(l[max(0, i - 8):i + 1]); hi = max(h[max(0, i - 8):i + 1])
        rsv = (c[i] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        if i == 0:
            k[i] = dd[i] = 50.0
        else:
            k[i] = k[i - 1] * 2 / 3 + rsv / 3
            dd[i] = dd[i - 1] * 2 / 3 + k[i] / 3
        j[i] = 3 * k[i] - 2 * dd[i]
    tr = [0.0] * n
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    atr = rma_list(tr, 14)
    e50 = ema_list(c, 50)
    vma = [0.0] * n
    s = 0.0
    for i in range(n):
        s += v[i]
        if i >= 20:
            s -= v[i - 20]
        vma[i] = s / min(i + 1, 20) if i >= 0 else 0.0
    return dict(dif=dif, dea=dea, hist=hist, k=k, d=dd, j=j, atr=atr, atr_pct=[atr[i] / c[i] for i in range(n)],
                e50=e50, vma=vma)


def ai_score(ind, i, side):
    """可复现的 AI 代理评分 0..1（趋势/动量/量能/波动/超买超卖一致性）。"""
    if i < 1:
        return 0.0
    c = ind['c']; dif = ind['dif']; dea = ind['dea']; hist = ind['hist']; k = ind['k']; d = ind['d']; j = ind['j']
    checks = []
    if side == 'long':
        checks = [c[i] > ind['e50'][i], hist[i] > 0, hist[i] > hist[i - 1],
                  dif[i] > dea[i], k[i] > d[i], ind['v'][i] > ind['vma'][i],
                  15 <= j[i] <= 85, 0.0005 <= ind['atr_pct'][i] <= 0.012]
    else:
        checks = [c[i] < ind['e50'][i], hist[i] < 0, hist[i] < hist[i - 1],
                  dif[i] < dea[i], k[i] < d[i], ind['v'][i] > ind['vma'][i],
                  15 <= j[i] <= 85, 0.0005 <= ind['atr_pct'][i] <= 0.012]
    return sum(1 for x in checks if x) / len(checks)


def dmetrics_from_curve(curve):
    """curve: [(ts_ms, equity)] → 按 UTC 日期取收盘 → total/mdd/sharpe(日)。"""
    dm = {}
    for t, v in curve:
        day = dt.datetime.fromtimestamp(int(t) / 1000, dt.timezone.utc).strftime('%Y-%m-%d')
        dm[day] = float(v)
    days = sorted(dm)
    vals = np.array([dm[d] for d in days], dtype=float)
    if len(vals) < 3:
        return dict(total=0.0, mdd=0.0, sharpe=0.0)
    total = vals[-1] / vals[0] - 1
    peak = np.maximum.accumulate(vals)
    mdd = float(((peak - vals) / peak).max())
    r = np.diff(vals) / vals[:-1]
    sd = r.std()
    sharpe = float(r.mean() / sd * math.sqrt(252)) if sd else 0.0
    return dict(total=total, mdd=mdd, sharpe=sharpe)


def simulate(syms, start_date, end_date=None, mode='align', sl=0.012, tp=0.02, ai_th=0.0, ai_exit=0.0, cooldown_bars=4, fee=FEE, exit_on_signal=True):
    """15m 事件回测。mode: align(状态满足即候选) / cross(状态刚成立)。"""
    start_ms = ts_of(start_date)
    data = {}
    for s in syms:
        d = load15(s, start_ms)
        if len(d['ts']) < 200:
            print('  skip', s, len(d['ts'])); continue
        ind = indicators(d)
        ind['c'] = d['c']; ind['v'] = d['v']
        data[s] = dict(d=d, ind=ind, pos_idx={t: i for i, t in enumerate(d['ts'])})
    end_ms = ts_of(end_date) if end_date else None
    ts_all = sorted({t for s in data for t in data[s]['d']['ts'] if end_ms is None or t < end_ms})
    last_px = {}
    realized = 0.0
    positions = {}         # sym -> {side, entry, notional, qty, sl, tp, opened}
    pending_open = {}      # sym -> side
    pending_close = set()
    last_exit = {}         # sym -> bar ts
    curve, trades = [], []
    eq = START_EQUITY
    n_win = n_loss = 0; gw = 0.0; gl = 0.0
    def close_pos(s, px, why, ts):
        nonlocal realized, eq, n_win, n_loss, gw, gl
        p = positions.pop(s)
        sign = 1 if p['side'] == 'long' else -1
        gross = (px / p['entry'] - 1) * sign * p['notional']
        fee_c = (p['entry'] + px) * p['qty'] * fee
        net = gross - fee_c
        realized += net
        if net > 0: n_win += 1; gw += net
        else: n_loss += 1; gl += -net
        trades.append((ts, s, p['side'], p['entry'], px, net, gross / p['notional'] * 100 * sign, why))
        last_exit[s] = ts
    for t in ts_all:
        # 1) open/close pending at bar open; collect current bars
        bars = {}
        for s, obj in data.items():
            i = obj['pos_idx'].get(t)
            if i is None:
                continue
            d = obj['d']; ind = obj['ind']
            bars[s] = (i, d['o'][i], d['h'][i], d['l'][i], d['c'][i])
            last_px[s] = d['c'][i]
        # pending closes (from signal at previous close)
        for s in list(pending_close):
            if s in bars and s in positions:
                i, o, h, l, c = bars[s]
                close_pos(s, o, '信号离场', t)
            pending_close.discard(s)
        # pending opens
        for s in list(pending_open):
            side = pending_open.pop(s)
            if s in positions or s not in bars:
                continue
            i, o, h, l, c = bars[s]
            if ai_th > 0 and ai_score(data[s]['ind'], i, side) < ai_th:
                continue
            notional = eq * LEV * RISK / MAX_POS
            if notional < 1:
                continue
            realized -= notional * fee
            positions[s] = dict(side=side, entry=o, notional=notional, qty=notional / o,
                                sl=o * (1 - sl) if side == 'long' else o * (1 + sl),
                                tp=o * (1 + tp) if side == 'long' else o * (1 - tp),
                                opened=t)
        # 2) intrabar stop / take profit
        for s, p in list(positions.items()):
            bar = bars.get(s)
            if not bar:
                continue
            i, o, h, l, c = bar
            if p['side'] == 'long':
                if l <= p['sl']:
                    fill = o if o < p['sl'] else p['sl']
                    close_pos(s, fill, '止损', t)
                elif tp > 0 and h >= p['tp']:
                    fill = o if o > p['tp'] else p['tp']
                    close_pos(s, fill, '止盈', t)
            else:
                if h >= p['sl']:
                    fill = o if o > p['sl'] else p['sl']
                    close_pos(s, fill, '止损', t)
                elif tp > 0 and l <= p['tp']:
                    fill = o if o < p['tp'] else p['tp']
                    close_pos(s, fill, '止盈', t)
        # 3) signals at bar close
        cands = []
        for s, bar in bars.items():
            i = bar[0]
            obj = data[s]; ind = obj['ind']; d = obj['d']
            if i < 210:
                continue
            long_state = ind['dif'][i] > ind['dea'][i] and ind['k'][i] > ind['d'][i]
            short_state = ind['dif'][i] < ind['dea'][i] and ind['k'][i] < ind['d'][i]
            # 持仓：状态破坏或 AI 复核不通过 → 下一根开盘平仓
            if s in positions:
                p = positions[s]
                bad = (p['side'] == 'long' and not long_state) or (p['side'] == 'short' and not short_state)
                if not bad and ai_exit > 0:
                    if ai_score(ind, i, p['side']) < ai_exit:
                        bad = True
                if bad and exit_on_signal:
                    pending_close.add(s)
                continue
            if s in pending_open:
                continue
            # cooldown
            if s in last_exit and t - last_exit[s] < cooldown_bars * 15 * 60 * 1000:
                continue
            for side, state in (('long', long_state), ('short', short_state)):
                if not state:
                    continue
                prev_state = False
                if i > 0:
                    if side == 'long':
                        prev_state = ind['dif'][i - 1] > ind['dea'][i - 1] and ind['k'][i - 1] > ind['d'][i - 1]
                    else:
                        prev_state = ind['dif'][i - 1] < ind['dea'][i - 1] and ind['k'][i - 1] < ind['d'][i - 1]
                if mode == 'cross' and prev_state:
                    continue
                if side == 'long' and ind['j'][i] >= 85:
                    continue
                if side == 'short' and ind['j'][i] <= 15:
                    continue
                sc = ai_score(ind, i, side) if ai_th > 0 else 0.5
                if ai_th > 0 and sc < ai_th:
                    continue
                tech = abs(ind['hist'][i]) / max(d['c'][i], 1e-9) * 100 + abs(ind['k'][i] - ind['d'][i]) / 100
                cands.append((sc * 10 + tech, side, s, sc))
        # fill slots (pending_open + existing positions count)
        slots = MAX_POS - len(positions) - len(pending_open)
        if slots > 0 and cands:
            # 每个 symbol 只取一个方向
            seen = set(); chosen = []
            for sc, side, s, rawsc in sorted(cands, reverse=True):
                if s in seen:
                    continue
                seen.add(s); chosen.append((s, side))
                if len(chosen) >= slots:
                    break
            for s, side in chosen:
                pending_open[s] = side
        # 4) mark-to-market equity
        eq = START_EQUITY + realized
        for s, p in positions.items():
            px = last_px.get(s, p['entry'])
            sign = 1 if p['side'] == 'long' else -1
            eq += (px / p['entry'] - 1) * sign * p['notional']
        # 扣除持仓预计平仓费（对称，强制按现价）
        for s, p in positions.items():
            px = last_px.get(s, p['entry'])
            eq -= px * p['qty'] * fee
        curve.append((t, eq))
    # force close at last price
    for s in list(positions):
        close_pos(s, last_px.get(s, positions[s]['entry']), '回测结束', ts_all[-1])
    eq = START_EQUITY + realized
    m = dmetrics_from_curve(curve)
    # train/test 70/30 split by curve length
    k = int(len(curve) * 0.7)
    mtr = dmetrics_from_curve(curve[:k]); mte = dmetrics_from_curve(curve[k:])
    return dict(total=m['total'], mdd=m['mdd'], sharpe=m['sharpe'], oos=mte['total'],
                oos_sh=mte['sharpe'], trades=len(trades), win_rate=(n_win / max(n_win + n_loss, 1) * 100),
                pf=(gw / gl if gl > 0 else 0), days=len({t // 86400000 for t, _ in curve}),
                d0=dt.datetime.fromtimestamp(curve[0][0]/1000, dt.timezone.utc).strftime('%Y-%m-%d'),
                d1=dt.datetime.fromtimestamp(curve[-1][0]/1000, dt.timezone.utc).strftime('%Y-%m-%d'))


def main():
    print('=== 15m MACD+KDJ 短线回测（币安主网 TradFi 永续 15m；5x；双边0.04%）===')
    combos = [
        ('align SL1.2 TP2 无AI cd4', dict(mode='align', sl=0.012, tp=0.02, ai_th=0, ai_exit=0, cooldown_bars=4)),
        ('cross SL1.2 TP2 AI0.75 cd8', dict(mode='cross', sl=0.012, tp=0.02, ai_th=0.75, ai_exit=0, cooldown_bars=8)),
        ('align SL1.2 TP2 AI0.75 cd8', dict(mode='align', sl=0.012, tp=0.02, ai_th=0.75, ai_exit=0, cooldown_bars=8)),
        ('align SL1.5 TP2.5 AI0.875 cd16', dict(mode='align', sl=0.015, tp=0.025, ai_th=0.875, ai_exit=0, cooldown_bars=16)),
        ('cross SL1.5 TP2.5 AI0.875 cd16', dict(mode='cross', sl=0.015, tp=0.025, ai_th=0.875, ai_exit=0, cooldown_bars=16)),
        ('align AI0.875 SL1.5 TP3 noSigExit', dict(mode='align', sl=0.015, tp=0.03, ai_th=0.875, ai_exit=0, cooldown_bars=16, exit_on_signal=False)),
        ('cross AI0.875 SL1.5 TP3 noSigExit', dict(mode='cross', sl=0.015, tp=0.03, ai_th=0.875, ai_exit=0, cooldown_bars=16, exit_on_signal=False)),
        ('align AI0.875 SL1.5 TP3 noSigExit cd96', dict(mode='align', sl=0.015, tp=0.03, ai_th=0.875, ai_exit=0, cooldown_bars=96, exit_on_signal=False)),
        ('align SL1.5 TP2.5 AI1.0 cd16', dict(mode='align', sl=0.015, tp=0.025, ai_th=1.0, ai_exit=0, cooldown_bars=16)),
        ('align SL1.5 TP2.5 AI0.75 cd16 nofee', dict(mode='align', sl=0.015, tp=0.025, ai_th=0.75, ai_exit=0, cooldown_bars=16, fee=0)),
        ('cross SL1.5 TP2.5 AI0.875 cd16 nofee', dict(mode='cross', sl=0.015, tp=0.025, ai_th=0.875, ai_exit=0, cooldown_bars=16, fee=0)),
    ]
    for label, syms, start in [('23 标主窗口 2026-07-16 起', ALL23, '2026-07-16'),
                                ('8 只美股窗口 2026-03-26 起', US8, '2026-03-26')]:
        print('\n--- %s ---' % label)
        for name, p in combos:
            r = simulate(syms, start, **p)
            print('%-28s %s→%s 收益%+7.1f%% MDD%5.1f%% Sh%5.2f 交易%4d 胜率%5.1f%% PF%4.2f | 样本外%+7.1f%% OOS_Sh%5.2f' % (
                name, r['d0'], r['d1'], r['total'] * 100, r['mdd'] * 100, r['sharpe'],
                r['trades'], r['win_rate'], r['pf'], r['oos'] * 100, r['oos_sh']), flush=True)


if __name__ == '__main__':
    main()
