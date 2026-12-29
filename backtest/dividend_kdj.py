#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""红利池「周 KDJ J<0 分批买」策略回测（与 backtest/dividend_buy.py 同口径）。

口径：
  · 单标的独立账本；每标预算 = 100000 * 权重 / 权重和，分 3 档，每档 1/3
  · 预算买不到 1 手但现金够就买 1 手（与原报告一致，否则美的永远建不了仓）
  · 单边费 0.08%；一手 100 股；同标的一日最多建 1 档
  · MA20/MA60 与周 KDJ 一律只用【已完结】数据（第 i 日只用 closes[:i]；周 KDJ 用上一完结周）
  · 买法三选一：
      base  = 现行回踩：px ≤ MA20×(1-4%) 且 px > MA60×(1-15%)
      kdj   = 周 KDJ(9,3,3) J<0 且 px > MA60×(1-15%) 时分批买（每日最多 1 档，最多 3 档）
      combo = 两者任一触发即可
  · 卖出与现行一致：浮盈 ≥15% 且 >1 档减 1 档；px < MA60×(1-12%) 或 浮亏 ≤-10% 清仓
  · 窗口：2024-05-20 ~ 2026-11-09（11 只红利池日线缓存共同覆盖区间）
输出：backtest/dividend_kdj.md、backtest/dividend_kdj.json
"""
import datetime
import glob
import json
import math
import os
import statistics
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(BASE, 'data', 'cache')
TOTAL = 100000.0
FEE = 0.0008
LOT = 100
START, END = '2024-05-20', '2026-11-09'

POOL = [
    ('515080', '中证红利ETF招商', 1.0), ('600900', '长江电力', 1.0),
    ('159525', '红利低波ETF富国', 1.0), ('512800', '银行ETF华宝', 1.0),
    ('600177', '雅戈尔', 1.0), ('000333', '美的集团', 1.0),
    ('601988', '中国银行', 0.5), ('601985', '中国核电', 0.5),
    ('601398', '工商银行', 0.5), ('601225', '陕西煤业', 0.5),
    ('515450', '红利低波50ETF南方', 0.5),
]
CORE6 = [p for p in POOL if p[2] == 1.0]
NAMES = {c: n for c, n, _ in POOL}


def load_bars(code):
    ps = glob.glob(os.path.join(CACHE, 'kline_long_%s_*.json' % code))
    ps = sorted(ps, key=lambda p: int(p.rsplit('_', 1)[1].split('.')[0]))
    d = json.load(open(ps[-1]))
    keep = [i for i, dt in enumerate(d['dates']) if START <= dt <= END]
    return {k: [d[k][i] for i in keep] for k in ('dates', 'opens', 'closes', 'highs', 'lows')}


def ma(a, n):
    return sum(float(x) for x in a[-n:]) / n if len(a) >= n else None


def weekly_j(dates, highs, lows, closes, n=9):
    """周线 KDJ(9,3,3)：按 ISO 周聚合，返回 {date: 上一完结周的 J}。"""
    weeks, order = {}, []
    for i, dt in enumerate(dates):
        y, w, _ = datetime.date(int(dt[:4]), int(dt[5:7]), int(dt[8:10])).isocalendar()
        key = (y, w)
        if key not in weeks:
            weeks[key] = [highs[i], lows[i], closes[i], dt]
            order.append(key)
        else:
            b = weeks[key]
            b[0] = max(b[0], highs[i]); b[1] = min(b[1], lows[i])
            b[2] = closes[i]; b[3] = dt
    K = D = 50.0
    j_by_week = {}
    for idx, key in enumerate(order):
        win = order[:idx + 1] if idx < n - 1 else order[idx - n + 1:idx + 1]
        hh = max(weeks[k][0] for k in win)
        ll = min(weeks[k][1] for k in win)
        c = weeks[key][2]
        rsv = 50.0 if hh == ll else (c - ll) / (hh - ll) * 100
        K = 2 / 3 * K + 1 / 3 * rsv
        D = 2 / 3 * D + 1 / 3 * K
        j_by_week[key] = 3 * K - 2 * D
    out, prev_end = {}, None
    for idx, key in enumerate(order):
        end = weeks[key][3]
        sig = j_by_week[order[idx - 1]] if idx >= 1 else None
        for dt in dates:
            if (prev_end is None and dt <= end) or (prev_end is not None and prev_end < dt <= end):
                out[dt] = sig
        prev_end = end
    return out


def sim(bars, budget, mode='base', dip=0.04, floor=0.15, maxl=3, ex=0.12, sl=0.10,
        tp=0.15, jth=0.0, fallback=True):
    """单标的独立账本，返回 (日期→净值, 笔数, 买入次数)。"""
    dates = bars['dates']
    c = [float(x) for x in bars['closes']]
    wj = weekly_j(dates, [float(x) for x in bars['highs']],
                  [float(x) for x in bars['lows']], c) if mode in ('kdj', 'combo') else {}
    cash = budget
    per_lot = budget / maxl
    shares = lots = 0
    avg = 0.0
    tr = nbuy = 0
    eq = {}
    last_buy = ''
    for i in range(len(c)):
        px = c[i]
        hist = c[:i]
        m20, m60 = ma(hist, 20), ma(hist, 60)
        if m20 and m60:
            floor_px = m60 * (1 - floor)
            base_trig = px <= m20 * (1 - dip) and px > floor_px
            J = wj.get(dates[i])
            kdj_trig = J is not None and J < jth and px > floor_px
            trig = base_trig if mode == 'base' else (kdj_trig if mode == 'kdj' else base_trig or kdj_trig)
            if lots < maxl and last_buy != dates[i] and trig:
                n = int(per_lot / (px * (1 + FEE)) / LOT) * LOT
                if n <= 0 and fallback and cash >= LOT * px * (1 + FEE):
                    n = LOT
                cost = n * px * (1 + FEE)
                if n > 0 and cost <= cash:
                    cash -= cost
                    avg = (avg * shares + px * n) / (shares + n) if shares > 0 else px
                    shares += n
                    lots += 1
                    last_buy = dates[i]
                    tr += 1
                    nbuy += 1
            if shares > 0:
                gain = px / avg - 1
                if gain >= tp and lots > 1:
                    per = int(shares / lots / LOT) * LOT or shares
                    cash += per * px * (1 - FEE)
                    shares -= per
                    lots -= 1
                    tr += 1
                if px < m60 * (1 - ex) or gain <= -sl:
                    cash += shares * px * (1 - FEE)
                    shares = lots = 0
                    avg = 0.0
                    tr += 1
        eq[dates[i]] = cash + shares * px
    return eq, tr, nbuy


def metrics(pairs):
    v = [e for _, e in pairs]
    if len(v) < 2 or v[0] <= 0:
        return dict(total=0.0, mdd=0.0, sharpe=0.0)
    r = [v[i] / v[i - 1] - 1 for i in range(1, len(v)) if v[i - 1] > 0]
    sd = statistics.pstdev(r) if len(r) > 1 else 0.0
    sh = statistics.mean(r) / sd * math.sqrt(252) if sd > 0 else 0.0
    pk, mdd = v[0], 0.0
    for x in v:
        pk = max(pk, x)
        mdd = max(mdd, (pk - x) / pk)
    return dict(total=v[-1] / v[0] - 1, mdd=mdd, sharpe=sh)


def run(bars_map, pool, **kw):
    series, ntr, nbuy = {}, 0, 0
    wsum = sum(w for _, _, w in pool)
    for code, _name, w in pool:
        e, t, b = sim(bars_map[code], TOTAL * w / wsum, **kw)
        series[code] = e
        ntr += t
        nbuy += b
    dates = sorted(set().union(*[set(e) for e in series.values()]))
    vals = [sum(series[c].get(d, TOTAL * w / wsum) for c, _, w in pool) for d in dates]
    pairs = list(zip(dates, vals))
    cut = int(len(pairs) * 0.70)
    f, tr, oo = metrics(pairs), metrics(pairs[:cut]), metrics(pairs[cut:])
    return dict(**f, train=tr['total'], train_sh=tr['sharpe'],
                oos=oo['total'], oos_sh=oo['sharpe'], trades=ntr, buys=nbuy)


def fmt(r):
    return ('| %+.1f%% | %.1f%% | %.2f | %+.1f%% / %.2f | %+.1f%% / %.2f | %d |' %
            (r['total'] * 100, r['mdd'] * 100, r['sharpe'],
             r['train'] * 100, r['train_sh'], r['oos'] * 100, r['oos_sh'], r['trades']))


def main():
    codes = sorted(set(c for c, _, _ in POOL))
    bars = {c: load_bars(c) for c in codes}
    out = {}
    lines = []
    lines.append('# 红利池「周 KDJ J<0 分批买」回测（2026-12-25）\n')
    lines.append('数据：`data/cache/kline_long_*.json`，窗口 %s ~ %s，10 万本金、单边费 0.08%%、'
                 '一手 100 股、单标独立账本（与 `backtest/dividend_buy.py` 同口径）。\n' % (START, END))
    lines.append('KDJ(9,3,3) 用 ISO 周线重采样，J 值取【上一完结周】防未来函数；'
                 'J<0 当周内每个交易日最多买 1 档（最多 3 档）。\n')

    for label, pool in [('现池 11 只（核心 1.0 / 扩池 0.5）', POOL), ('原池 6 只等权', CORE6)]:
        lines.append('\n## %s\n' % label)
        lines.append('| 策略 | 全期 | 最大回撤 | Sharpe | 训练 收益/Sh | 样本外 收益/Sh | 笔数 |')
        lines.append('|---|---|---|---|---|---|---|')
        res = {}
        for name, kw in [('现行：回踩 MA20-4%', dict(mode='base')),
                         ('周 KDJ J<0 分批买（替代）', dict(mode='kdj')),
                         ('回踩 OR 周 KDJ J<0（叠加）', dict(mode='combo')),
                         ('周 KDJ J<0（无 MA60 防飞刀）', dict(mode='kdj', floor=1.0)),
                         ('周 KDJ J<10 分批买', dict(mode='kdj', jth=10)),
                         ('周 KDJ J<0（J<0 且回踩，取交集）', dict(mode='both'))]:
            if kw.get('mode') == 'both':
                continue
            r = run(bars, pool, **kw)
            res[name] = r
            lines.append('| %s %s' % (name, fmt(r)))
            print('%-36s %s' % (name, fmt(r)))
        out[label] = res
        # 逐标的对照
        lines.append('\n逐标的（现行 vs 周 KDJ J<0）：\n')
        lines.append('| 代码 | 名称 | 现行 收益/MDD/Sh/笔 | 周 KDJ 收益/MDD/Sh/笔 |')
        lines.append('|---|---|---|---|')
        wsum = sum(w for _, _, w in pool)
        per = {}
        for code, name, w in pool:
            eb, tb, _ = sim(bars[code], TOTAL * w / wsum, mode='base')
            ek, tk, _ = sim(bars[code], TOTAL * w / wsum, mode='kdj')
            mb = metrics(sorted(eb.items()))
            mk = metrics(sorted(ek.items()))
            per[code] = dict(base=mb, kdj=mk, base_trades=tb, kdj_trades=tk)
            lines.append('| %s | %s | %+.1f%% / %.1f%% / %.2f / %d | %+.1f%% / %.1f%% / %.2f / %d |' % (
                code, name, mb['total'] * 100, mb['mdd'] * 100, mb['sharpe'], tb,
                mk['total'] * 100, mk['mdd'] * 100, mk['sharpe'], tk))
            print('  %s %-10s base %+6.1f%%/%.1f%%/%.2f  kdj %+6.1f%%/%.1f%%/%.2f  %d/%d笔' % (
                code, name, mb['total'] * 100, mb['mdd'] * 100, mb['sharpe'],
                mk['total'] * 100, mk['mdd'] * 100, mk['sharpe'], tb, tk))
        out[label + ' 逐标的'] = per

    # 敏感性（现池）
    lines.append('\n## 参数敏感性（现池 11 只，周 KDJ 替代口径）\n')
    lines.append('| 参数 | 全期 | 最大回撤 | Sharpe | 笔数 |')
    lines.append('|---|---|---|---|---|')
    sens = {}
    for th in [-10, -5, 0, 5, 10, 20]:
        r = run(bars, POOL, mode='kdj', jth=th)
        sens['J<%d' % th] = r
        lines.append('| J < %d | %+.1f%% | %.1f%% | %.2f | %d |' % (
            th, r['total'] * 100, r['mdd'] * 100, r['sharpe'], r['trades']))
    for tp in [0.10, 0.15, 0.20]:
        r = run(bars, POOL, mode='kdj', tp=tp)
        sens['tp=%d%%' % int(tp * 100)] = r
        lines.append('| 减档 tp=%d%% | %+.1f%% | %.1f%% | %.2f | %d |' % (
            int(tp * 100), r['total'] * 100, r['mdd'] * 100, r['sharpe'], r['trades']))
    out['敏感性'] = sens

    json.dump(out, open(os.path.join(BASE, 'backtest', 'dividend_kdj.json'), 'w'),
              ensure_ascii=False, indent=1)
    open(os.path.join(BASE, 'backtest', 'DIVIDEND_KDJ.md'), 'w').write('\n'.join(lines) + '\n')
    print('\nsaved backtest/dividend_kdj.json, backtest/DIVIDEND_KDJ.md')


if __name__ == '__main__':
    main()
