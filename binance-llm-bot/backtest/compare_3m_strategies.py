#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最近 3 个月（2026-09-18 → 2026-12-18）真实数据策略对比。

现有：币安竞技场 6 策略（方案 B，5x，双边 0.04%）在 23 个 TradFi 永续上。
候选（上一轮总结的 3 类，能在币安永续行情上回测的）：
  A. 日线时序/截面动量 + 波动率倒数分配（每周调仓，1x gross）
  B. 4h 波动收缩后区间突破（ATR 过滤 + 2ATR/4ATR 止损止盈，3x/0.5risk）
  C. 日线 RSI(2) 均值回归（SMA200 趋势过滤，2x/0.5risk）
另附：当前 15m 观察策略（MACD+KDJ+AI代理，SL1.5%/TP3%，无信号离场，冷却 24h）
数据全部来自币安主网 TradFi 永续公开行情（VPS backtest/data 与 /opt/dsr-bot/bn15m）。
"""
import bisect
import csv
import datetime as dt
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
D = os.path.join(HERE, 'data')
START = os.environ.get('COMPARE_START', '2026-09-18')
END = os.environ.get('COMPARE_END', '2026-12-18')
START_MS = int(dt.datetime.strptime(START, '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
END_MS = int(dt.datetime.strptime('2026-12-19', '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)

ALL = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
       'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
       'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']


def day_of(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime('%Y-%m-%d')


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


def eq_from_daily(dm, start):
    ds = [d for d in sorted(dm) if d >= start]
    vals = [dm[d] for d in ds]
    return dmetrics(vals) if len(vals) >= 3 else dict(total=0, mdd=0, sharpe=0), len(ds)


def ts_to_daily(ts, eq):
    dm = {}
    for t, v in zip(ts, eq):
        dm[day_of(int(t))] = float(v)
    return dm


def load_binance_csv(sym, tf):
    rows = []
    with open(os.path.join(D, '%s_%s.csv' % (sym, tf))) as f:
        for r in csv.DictReader(f):
            rows.append((int(r['ts']), float(r['open']), float(r['high']),
                         float(r['low']), float(r['close']), float(r['volume'])))
    return rows


# ---------------- 现有 6 策略（方案 B）最近 3 个月 ----------------
def run_existing():
    from shortterm import load
    from arena import sim_hybrid, sim_breakout
    from unified_compare import SCORE_CFG, SL_BASE, run_strat
    from unified_sweep import DTH
    syms = ALL
    warm_ms = int(dt.datetime.strptime(os.environ.get('COMPARE_WARM', '2026-06-01'), '%Y-%m-%d').replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    cache = {}
    for s in syms:
        h = [r for r in load(s, '1h') if r[0] >= warm_ms]
        d1 = load(s, '1d')
        dts = np.array([r[0] for r in d1], dtype=np.int64)
        dc = np.array([r[4] for r in d1], dtype=float)
        ddir = np.zeros(len(dc), dtype=np.int8)
        for i in range(20, len(dc)):
            m = dc[i] / dc[i - 20] - 1
            ddir[i] = 1 if m > DTH else (-1 if m < -DTH else 0)
        cache[s] = dict(h=h, dc=dc, dts=dts, ddir=ddir)
    weights = {'S1': 0.60, 'S5': 0.20, 'S2': 0.08, 'S6': 0.07, 'S4': 0.05}
    curves = {}
    stats = {}
    for n in ['S1', 'S5']:
        tsx, eq, st = run_strat(n, sim_hybrid if n == 'S1' else sim_breakout, syms, cache, sl=SL_BASE[n])
        curves[n] = (tsx, eq); stats[n] = st
    for n in ['S2', 'S4', 'S6']:
        cfg = SCORE_CFG[n]
        tsx, eq, st = run_strat(n, None, syms, cache, score_cfg=cfg, sl=cfg['sl'])
        curves[n] = (tsx, eq); stats[n] = st
    names = ['S1', 'S5', 'S2', 'S6', 'S4']
    at = sorted({int(t) for n in names for t in curves[n][0]})
    tot = sum(weights.values())
    comb = []
    for t in at:
        v = 0.0
        for n in names:
            ts, e = curves[n]
            j = bisect.bisect_right(ts, t) - 1
            v += (e[j] if j >= 0 else e[0]) * weights[n] / tot
        comb.append(v)
    out = {}
    for n in names:
        dm = ts_to_daily(curves[n][0], curves[n][1])
        m, days = eq_from_daily(dm, START)
        out[n] = (m, stats[n]['n'], stats[n]['win'])
    mB, days = eq_from_daily(ts_to_daily(at, comb), START)
    out['B_combo'] = (mB, sum(stats[n]['n'] for n in names),
                      sum(stats[n]['win'] * stats[n]['n'] for n in names) / max(1, sum(stats[n]['n'] for n in names)))
    return out


# ---------------- A. 日线动量 + 波动率倒数 ----------------
def run_momvol(look=20, rebal=5, K=3):
    daily = {}
    all_dates = set()
    for s in ALL:
        rows = load_binance_csv(s, '1d')
        m = {day_of(r[0]): r[4] for r in rows if r[0] < END_MS + 86400000}
        daily[s] = m
        all_dates |= {d for d in m if d >= '2026-06-01'}
    dates = sorted(all_dates)
    start_i = bisect.bisect_left(dates, START)
    closes = {s: [daily[s].get(d) for d in dates] for s in ALL}
    # 日收益
    rets = {s: [None] * len(dates) for s in ALL}
    for s in ALL:
        for i in range(1, len(dates)):
            a, b = closes[s][i - 1], closes[s][i]
            if a and b:
                rets[s][i] = b / a - 1
    eq = 100.0; w = {s: 0.0 for s in ALL}; curve = []; nreb = 0; turnover = 0.0
    last_reb = -10 ** 9
    for i in range(start_i, len(dates) - 1):
        if i - last_reb >= rebal:
            last_reb = i
            nreb += 1
            mom = {}
            vol = {}
            for s in ALL:
                c = closes[s]
                if i - look < 0 or c[i] is None or c[i - look] is None:
                    continue
                mom[s] = c[i] / c[i - look] - 1
                r = [x for x in rets[s][i - 19:i + 1] if x is not None]
                if len(r) >= 15:
                    sd = float(np.std(r)) * math.sqrt(252)
                    if sd > 0.01:
                        vol[s] = sd
            picks = [(s, mom[s]) for s in mom if s in vol]
            longs = sorted([x for x in picks if x[1] > 0], key=lambda x: -x[1])[:K]
            shorts = sorted([x for x in picks if x[1] < 0], key=lambda x: x[1])[:K]
            nw = {s: 0.0 for s in ALL}
            if longs:
                iv = sum(1 / vol[s] for s, _ in longs)
                for s, _ in longs:
                    nw[s] += 0.5 * (1 / vol[s]) / iv
            if shorts:
                iv = sum(1 / vol[s] for s, _ in shorts)
                for s, _ in shorts:
                    nw[s] -= 0.5 * (1 / vol[s]) / iv
            turn = sum(abs(nw[s] - w[s]) for s in ALL)
            turnover += turn
            eq *= (1 - turn * 0.0004)
            w = nw
        r = 0.0
        valid = False
        for s in ALL:
            if w[s] and closes[s][i] and closes[s][i + 1]:
                r += w[s] * (closes[s][i + 1] / closes[s][i] - 1)
                valid = True
        if valid:
            eq *= (1 + r)
        curve.append((dates[i + 1], eq))
    m = dmetrics([v for _, v in curve])
    return dict(m=m, rebal=nreb, turnover=round(turnover, 2), days=len(curve))


# ---------------- 公共事件回测（4h 突破 / 日线 RSI2 用自定义循环） ----------------
def sim_portfolio(bars_by, ts_all, sig_fn, stop_atr=2.0, tp_atr=4.0, max_hold=0,
                  lev=3.0, risk=0.5, max_pos=5, sl_pct=None, tp_pct=None, cooldown_bars=12,
                  fee=0.0004, exit_fn=None):
    """bars_by: sym -> dict(ts,o,h,l,c,ind,pos_idx) ; sig_fn(sym, i, side)->score or None.
       exit_fn(sym,i,side)->bool 信号离场（可选）。
    """
    start_idx = bisect.bisect_left(ts_all, START_MS)
    START_EQ = 100.0
    realized = START_EQ * 0 + 0.0
    eq = START_EQ
    positions = {}; pending_open = {}; pending_close = set(); last_exit = {}
    n_win = n_loss = 0; gw = gl = 0.0
    curve = []
    last_px = {}
    def close_pos(s, px, why, t):
        nonlocal realized, n_win, n_loss, gw, gl
        p = positions.pop(s)
        sign = 1 if p['side'] == 1 else -1
        gross = (px / p['entry'] - 1) * sign * p['notional']
        fee_c = (p['entry'] + px) * p['qty'] * fee
        net = gross - fee_c
        realized += net
        if net > 0: n_win += 1; gw += net
        else: n_loss += 1; gl += -net
        last_exit[s] = t
    for ti in range(start_idx, len(ts_all)):
        t = ts_all[ti]
        bars = {}
        for s, obj in bars_by.items():
            i = obj['pos_idx'].get(t)
            if i is None: continue
            d = obj['d']; ind = obj['ind']
            bars[s] = i
            last_px[s] = d['c'][i]
        # pending closes at open
        for s in list(pending_close):
            if s in bars and s in positions:
                close_pos(s, bars_by[s]['d']['o'][bars[s]], '信号离场', t)
            pending_close.discard(s)
        # pending opens at open
        for s in list(pending_open):
            side = pending_open.pop(s)
            if s in positions or s not in bars: continue
            i = bars[s]; o = bars_by[s]['d']['o'][i]
            ind = bars_by[s]['ind']
            if sl_pct:
                sl = o * (1 - sl_pct) if side == 1 else o * (1 + sl_pct)
                tp = o * (1 + tp_pct) if side == 1 else o * (1 - tp_pct) if tp_pct else 0.0
            else:
                a = ind['atr'][i]
                sl = o - stop_atr * a if side == 1 else o + stop_atr * a
                if tp_atr > 0:
                    tp = o + tp_atr * a if side == 1 else o - tp_atr * a
                else:
                    tp = 0.0
            notional = eq * lev * risk / max_pos
            if notional < 1: continue
            realized -= notional * fee
            positions[s] = dict(side=side, entry=o, notional=notional, qty=notional / o,
                                sl=sl, tp=tp, opened=t, open_i=i)
        # intrabar stop/tp
        for s, p in list(positions.items()):
            if s not in bars: continue
            i = bars[s]; d = bars_by[s]['d']; o = d['o'][i]; h = d['h'][i]; l = d['l'][i]
            if p['side'] == 1:
                if l <= p['sl']:
                    close_pos(s, o if o < p['sl'] else p['sl'], '止损', t)
                elif p['tp'] and h >= p['tp']:
                    close_pos(s, o if o > p['tp'] else p['tp'], '止盈', t)
            else:
                if h >= p['sl']:
                    close_pos(s, o if o > p['sl'] else p['sl'], '止损', t)
                elif p['tp'] and l <= p['tp']:
                    close_pos(s, o if o < p['tp'] else p['tp'], '止盈', t)
        # time stop / signal exit at close → queue next open
        for s, p in list(positions.items()):
            if s in pending_close or s not in bars: continue
            i = bars[s]
            if max_hold and i - p['open_i'] >= max_hold:
                pending_close.add(s); continue
            if exit_fn and exit_fn(s, i, p['side']):
                pending_close.add(s)
        # entry signals at close -> queue next open
        cands = []
        for s, i in bars.items():
            if s in positions or s in pending_open: continue
            if s in last_exit and (ti - bisect.bisect_left(ts_all, last_exit[s])) < cooldown_bars:
                continue
            ind = bars_by[s]['ind']
            for side in (1, -1):
                sc = sig_fn(s, i, side)
                if sc is not None and sc > 0:
                    cands.append((sc, s, side))
        slots = max_pos - len(positions) - len(pending_open)
        if slots > 0 and cands:
            seen = set()
            for sc, s, side in sorted(cands, reverse=True):
                if s in seen: continue
                seen.add(s); pending_open[s] = side
                if len(seen) >= slots: break
        eq = START_EQ + realized
        for s, p in positions.items():
            px = last_px.get(s, p['entry']); sign = 1 if p['side'] == 1 else -1
            eq += (px / p['entry'] - 1) * sign * p['notional']
            eq -= px * p['qty'] * fee
        curve.append((t, eq))
    for s in list(positions):
        close_pos(s, last_px.get(s, positions[s]['entry']), '回测结束', ts_all[-1])
    dm = {}
    for t, v in curve:
        dm[day_of(t)] = float(v)
    m, days = eq_from_daily(dm, START)
    return dict(m=m, trades=n_win + n_loss, win_rate=(n_win / max(1, n_win + n_loss) * 100),
                pf=(gw / gl if gl > 0 else 0), days=days, d0=min(dm) if dm else '-', d1=max(dm) if dm else '-')


def ema_list(x, n):
    a = 2.0 / (n + 1); out = [x[0]]
    for i in range(1, len(x)): out.append(a * x[i] + (1 - a) * out[-1])
    return out


def atr_list(h, l, c, n=14):
    tr = [0.0] * len(c)
    for i in range(1, len(c)):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    out = [0.0] * len(c)
    if len(c) <= n: return out
    s = sum(tr[1:n + 1]); out[n] = s / n
    a = 1.0 / n
    for i in range(n + 1, len(c)): out[i] = a * tr[i] + (1 - a) * out[i - 1]
    return out


# ---------------- B. 4h 波动收缩突破 ----------------
def run_breakout4h():
    bars_by = {}
    for s in ALL:
        rows = load_binance_csv(s, '1h')
        if not rows: continue
        agg = {}
        for ts, o, h, l, c, v in rows:
            b = ts // (4 * 3600 * 1000)
            if b not in agg:
                agg[b] = [b * 4 * 3600 * 1000, o, h, l, c, v]
            else:
                a = agg[b]; a[2] = max(a[2], h); a[3] = min(a[3], l); a[4] = c; a[5] += v
        d = [agg[k] for k in sorted(agg)]
        ts, o, h, l, c, v = [list(x) for x in zip(*d)]
        atr = atr_list(h, l, c, 14)
        n = len(c)
        ind = {'atr': atr}
        bars_by[s] = dict(d={'ts': ts, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v}, ind=ind,
                          pos_idx={t: i for i, t in enumerate(ts)}, _h=h, _l=l, _atr_pct=[atr[i] / c[i] if c[i] else 0 for i in range(n)])
    ts_all = sorted({t for s in bars_by for t in bars_by[s]['d']['ts']})
    def sig(s, i, side):
        obj = bars_by[s]; h = obj['_h']; l = obj['_l']; c = obj['d']['c']; ap = obj['_atr_pct']; atr = obj['ind']['atr']
        if i < 30 or i < 110 or not atr[i]: return None
        med = sorted(ap[i - 90:i])[45]
        if ap[i] > med: return None   # 波动必须处于收缩状态
        if side == 1 and c[i] > max(h[i - 20:i]):
            return (c[i] / max(h[i - 20:i]) - 1) * 100 + (1 - ap[i] / med)
        if side == -1 and c[i] < min(l[i - 20:i]):
            return (min(l[i - 20:i]) / c[i] - 1) * 100 + (1 - ap[i] / med)
        return None
    return sim_portfolio(bars_by, ts_all, sig, stop_atr=2.0, tp_atr=4.0, lev=3.0, risk=0.5,
                         max_pos=5, cooldown_bars=12)


# ---------------- C. 日线 RSI(2) 均值回归 ----------------
def run_rsi2(lo=10, hi=90, sma_n=200):
    bars_by = {}
    for s in ALL:
        rows = load_binance_csv(s, '1d')
        if not rows: continue
        ts, o, h, l, c, v = [list(x) for x in zip(*rows)]
        n = len(c)
        rsi = [50.0] * n
        for i in range(2, n):
            gains = losses = 0.0
            for j in (i - 1, i):
                dlt = c[j] - c[j - 1]
                if dlt > 0: gains += dlt
                else: losses -= dlt
            rsi[i] = 100.0 if losses == 0 else 100.0 - 100.0 / (1 + (gains / 2) / (losses / 2))
        sma200 = [None] * n; sma5 = [None] * n
        cs = np.cumsum(np.insert(np.array(c), 0, 0.0))
        for i in range(n):
            if i >= sma_n - 1: sma200[i] = (cs[i + 1] - cs[i + 1 - sma_n]) / sma_n
            if i >= 4: sma5[i] = (cs[i + 1] - cs[i - 4]) / 5
        atr = atr_list(h, l, c, 14)
        ind = dict(rsi=rsi, sma200=sma200, sma5=sma5, atr=atr)
        bars_by[s] = dict(d={'ts': ts, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v}, ind=ind,
                          pos_idx={t: i for i, t in enumerate(ts)})
    ts_all = sorted({t for s in bars_by for t in bars_by[s]['d']['ts']})
    def sig(s, i, side):
        ind = bars_by[s]['ind']; c = bars_by[s]['d']['c']
        if i < sma_n or ind['sma200'][i] is None or ind['rsi'][i] is None: return None
        r = ind['rsi'][i]; m = ind['sma200'][i]
        if side == 1 and c[i] > m and r < lo:
            return 20 - r
        if side == -1 and c[i] < m and r > hi:
            return r - 80
        return None
    def exit_fn(s, i, side):
        ind = bars_by[s]['ind']; c = bars_by[s]['d']['c']
        if side == 1:
            return ind['rsi'][i] is not None and ind['rsi'][i] > 60
        return ind['rsi'][i] is not None and ind['rsi'][i] < 40
    return sim_portfolio(bars_by, ts_all, sig, stop_atr=3.0, tp_atr=0.0, lev=2.0, risk=0.5,
                         max_pos=5, cooldown_bars=2, exit_fn=exit_fn, tp_pct=None)


def main():
    print('=== 最近 3 个月真实数据对比：%s → 2026-12-18 ===' % START)
    print('手续费：双边各 0.04%（taker）；所有策略均为 PAPER 纸面模拟，无真实下单')
    print('\n--- 现有：币安竞技场方案 B（23 标的，5x） ---')
    ex = run_existing()
    for n in ['S1', 'S5', 'S2', 'S6', 'S4', 'B_combo']:
        m, tr, win = ex[n]
        label = '组合B(60/20/8/7/5)' if n == 'B_combo' else n
        print('  %-18s 收益%+7.1f%% MDD%5.1f%% Sh%5.2f | 全期交易%5d 胜率%5.1f%%' % (
            label, m['total'] * 100, m['mdd'] * 100, m['sharpe'], tr, win))

    print('\n--- 候选 A：日线动量 + 波动率倒数（23 标的，gross 1x） ---')
    for look in (20, 60):
        r = run_momvol(look=look, rebal=5, K=3)
        m = r['m']
        print('  look=%2d rebal=5日 K=3 收益%+7.1f%% MDD%5.1f%% Sh%5.2f | %d 天 调仓%d 换手%.1f' % (
            look, m['total'] * 100, m['mdd'] * 100, m['sharpe'], r['days'], r['rebal'], r['turnover']))

    print('\n--- 候选 B：4h 波动收缩突破（23 标的，3x/0.5risk，最多5仓） ---')
    r = run_breakout4h()
    print('  收益%+7.1f%% MDD%5.1f%% Sh%5.2f | 交易%3d 胜率%5.1f%% PF%4.2f (%s→%s, %d天)' % (
        r['m']['total'] * 100, r['m']['mdd'] * 100, r['m']['sharpe'], r['trades'], r['win_rate'],
        r['pf'], r['d0'], r['d1'], r['days']))

    print('\n--- 候选 C：日线 RSI(2) 均值回归（23 标的，2x/0.5risk，最多5仓） ---')
    r = run_rsi2()
    print('  收益%+7.1f%% MDD%5.1f%% Sh%5.2f | 交易%3d 胜率%5.1f%% PF%4.2f (%s→%s, %d天)' % (
        r['m']['total'] * 100, r['m']['mdd'] * 100, r['m']['sharpe'], r['trades'], r['win_rate'],
        r['pf'], r['d0'], r['d1'], r['days']))

    print('\n--- 现有附加观察：15m 短线策略（MACD+KDJ+AI代理：align SL1.5%/TP3% noSigExit cd96） ---')
    try:
        from backtest_15m_ai import simulate
        r = simulate(ALL, START, end_date=END, mode='align', sl=0.015, tp=0.03, ai_th=0.875, ai_exit=0,
                     cooldown_bars=96, exit_on_signal=False)
        print('  收益%+7.1f%% MDD%5.1f%% Sh%5.2f | 交易%4d 胜率%5.1f%% PF%4.2f (%s→%s)' % (
            r['total'] * 100, r['mdd'] * 100, r['sharpe'], r['trades'], r['win_rate'], r['pf'],
            r['d0'], r['d1']))
    except Exception as e:
        print('  ERR', e)


if __name__ == '__main__':
    main()
