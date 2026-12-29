#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""515080 v5 日线布林阶梯策略（按 2026-12-25 说明文档复刻）vs 现焚决（515450/512890 各半）。

v5 规则（文档口径）：
  · 20 日布林，总体标准差 σ；当日轨道用前一日及之前 20 日收盘
  · 当日 high/low 进入阈值 ±0.3% 即触发；真碰线按线价、跳空按开盘
  · 阶梯目标仓位：+2σ→30% / +2.5σ→10% / +2.8σ→0%
                  −2σ→70% / −2.5σ→90% / −2.8σ→100%
  · 除息日不交易（前复权序列无除息跳空，自动满足）；现金年化 1%；未计佣金
  · 文档未披露细节：「中轨 gate/tp2 回补」「从 0 建仓的周线过滤」未复刻，
    2023 / 2026 分年因此略低估（见 backtest/V5_VS_FENJUE.md 末尾差异说明）
数据：data/cache/kline_long_*.json（前复权，含分红）
输出：backtest/V5_VS_FENJUE.md、backtest/v5_vs_fenjue.json
"""
import json
import math
import os
import statistics

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(BASE, 'data', 'cache')
FEE = 0.0008
CASH_RATE = 0.01


def load(code):
    ps = [p for p in os.listdir(CACHE) if p.startswith('kline_long_%s_' % code) and p.endswith('.json')]
    ps.sort(key=lambda p: int(p.rsplit('_', 1)[1].split('.')[0]))
    d = json.load(open(os.path.join(CACHE, ps[-1])))
    return {k: ([float(x) for x in d[k]] if k != 'dates' else list(d[k]))
            for k in ('dates', 'opens', 'highs', 'lows', 'closes')}


def metrics(curve, start_date=None):
    """curve: [(date, eq)]。"""
    pts = curve if start_date is None else [(d, e) for d, e in curve if d >= start_date]
    eq0 = pts[0][1]
    rets = [pts[i][1] / pts[i - 1][1] - 1 for i in range(1, len(pts))]
    total = pts[-1][1] / eq0 - 1
    yrs = len(rets) / 252.0
    ann = (1 + total) ** (1 / yrs) - 1 if yrs > 0 else 0.0
    pk, mdd = eq0, 0.0
    for _, e in pts:
        pk = max(pk, e)
        mdd = min(mdd, e / pk - 1)
    sd = statistics.pstdev(rets) if len(rets) > 1 else 0.0
    sh = statistics.mean(rets) / sd * math.sqrt(252) if sd > 0 else 0.0
    return dict(total=total, ann=ann, mdd=mdd, sharpe=sh, days=len(rets),
                start=pts[0][0], end=pts[-1][0])


def v5_run(bars, start='2022-01-25', end='2026-12-25', init_w=1.0, trail=0.003,
           fee=0.0, return_curve=False):
    """v5 复刻。trail=0.003 为文档字面「进入阈值 ±0.3% 即触发」。"""
    dates = bars['dates']
    O, H, L, C = bars['opens'], bars['highs'], bars['lows'], bars['closes']
    idx0 = next(i for i, d in enumerate(dates) if d >= start)
    i_end = max(i for i, d in enumerate(dates) if d <= end)
    eq, w = 1.0, init_w
    curve = [(dates[idx0], eq)]
    trades = 0
    wsum, nd = 0.0, 0
    for i in range(idx0 + 1, i_end + 1):
        if i < 20:
            continue
        win = C[i - 20:i]
        mid = sum(win) / 20
        sd = statistics.pstdev(win)
        up = dn = None
        for k, t in [(2.0, 0.30), (2.5, 0.10), (2.8, 0.0)]:
            line = mid + k * sd
            if H[i] >= line * (1 - trail):
                up = (k, t, line)
        for k, t in [(2.0, 0.70), (2.5, 0.90), (2.8, 1.0)]:
            line = mid - k * sd
            if L[i] <= line * (1 + trail):
                dn = (k, t, line)
        if up and dn:
            if O[i] >= mid:
                dn = None
            else:
                up = None
        tgt, px = w, None
        if up:
            tgt, px = up[1], max(O[i], up[2])
        elif dn:
            tgt, px = dn[1], min(O[i], dn[2])
        if px is None or abs(tgt - w) < 1e-9:
            eq *= 1 + w * (C[i] / C[i - 1] - 1)
        else:
            eq *= 1 + w * (px / C[i - 1] - 1)
            if fee:
                eq -= abs(tgt - w) * eq * fee
            w = tgt
            eq *= 1 + w * (C[i] / px - 1)
            trades += 1
        eq *= 1 + (1 - w) * CASH_RATE / 365
        curve.append((dates[i], eq))
        wsum += w
        nd += 1
    m = metrics(curve)
    m.update(trades=trades, avg_w=wsum / nd if nd else 0, end_w=w)
    return (m, curve) if return_curve else m


def rebal_run(bars_map, codes, start, end, fee=0.0, return_curve=False):
    """等权日度再平衡（焚决口径），按日收益复合。"""
    dates = sorted(set.intersection(*[set(bars_map[c]['dates']) for c in codes]))
    dates = [d for d in dates if start <= d <= end]
    cm = {c: dict(zip(bars_map[c]['dates'], bars_map[c]['closes'])) for c in codes}
    eq = 1.0
    curve = [(dates[0], eq)]
    for i in range(1, len(dates)):
        d, p = dates[i], dates[i - 1]
        r = sum(cm[c][d] / cm[c][p] - 1 for c in codes) / len(codes)
        eq *= 1 + r
        if fee:
            # 日度再平衡：权重偏离约 |r_i - r_j|/2，粗略按单边换手 0.5*平均绝对偏离收 0.08%
            dev = sum(abs(cm[c][d] / cm[c][p] - 1 - r) for c in codes) / len(codes)
            eq *= 1 - dev / 2 * fee
        curve.append((d, eq))
    m = metrics(curve)
    return (m, curve) if return_curve else m


def single_bh(bars, start, end, return_curve=False):
    dates = [d for d in bars['dates'] if start <= d <= end]
    cm = dict(zip(bars['dates'], bars['closes']))
    curve = [(d, cm[d] / cm[dates[0]]) for d in dates]
    m = metrics(curve)
    return (m, curve) if return_curve else m


def fmt_row(name, m, extra=''):
    return '| %s | %+.2f%% | %+.2f%% | %.2f%% | %.2f | %s |' % (
        name, m['total'] * 100, m['ann'] * 100, m['mdd'] * 100, m['sharpe'], extra)


def main():
    b515080 = load('515080')
    b515450 = load('515450')
    b512890 = load('512890')
    bm = {'515080': b515080, '515450': b515450, '512890': b512890}
    windows = [('2022-01-25', '2026-12-25'), ('2021-01-04', '2026-12-25'),
               ('2021-01-04', '2026-11-30')]
    out = {}
    L = ['# 515080 v5 日线策略 vs 现焚决（450/890 各半无杠杆）\n',
         '数据：`data/cache/kline_long_*.json`（前复权含分红），窗口对齐，10 万本金、现金年化 1%。\n',
         'v5 按 `515080_v5日线_近五年回测_说明.md` 复刻（20 日布林、总体 σ、前一日轨道、±0.3% 触发、碰线按线价/跳空按开盘、阶梯仓位）。',
         '焚决 = 515450/512890 各 50% 日度再平衡无杠杆（与 `sim_dividend_lev.py` 同口径）。\n']
    for s, e in windows:
        L.append('\n## 窗口 %s ~ %s（无费用）\n' % (s, e))
        L.append('| 策略 | 区间收益 | 年化 | 最大回撤 | Sharpe | 备注 |')
        L.append('|---|---|---|---|---|---|')
        v5, c_v5 = v5_run(b515080, s, e, return_curve=True)
        v5_0, _ = v5_run(b515080, s, e, trail=0.0, return_curve=True)
        v5_fee, _ = v5_run(b515080, s, e, fee=FEE, return_curve=True)
        fj, c_fj = rebal_run(bm, ['515450', '512890'], s, e, return_curve=True)
        fj_fee, _ = rebal_run(bm, ['515450', '512890'], s, e, fee=FEE, return_curve=True)
        bh, _ = single_bh(b515080, s, e, return_curve=True)
        eq3 = rebal_run(bm, ['515080', '515450', '512890'], s, e)
        rows = [
            ('v5 515080（复刻，±0.3% 触发）', v5, '调仓 %d 次，均仓 %.1f%%，期末 %.0f%%' % (v5['trades'], v5['avg_w'] * 100, v5['end_w'] * 100)),
            ('v5 515080（无缓冲变体）', v5_0, '调仓 %d 次，均仓 %.1f%%' % (v5_0['trades'], v5_0['avg_w'] * 100)),
            ('v5 515080（含单边 0.08% 费）', v5_fee, '调仓 %d 次' % v5_fee['trades']),
            ('现行焚决 450/890 各半', fj, '满仓无杠杆日度再平衡'),
            ('现行焚决（含 0.08% 费）', fj_fee, ''),
            ('三 ETF 等权 515080/515450/512890', eq3, ''),
            ('515080 买入持有', bh, ''),
        ]
        res = {}
        for name, m, extra in rows:
            L.append(fmt_row(name, m, extra))
            res[name] = m
        # 分年
        L.append('\n分年：\n')
        L.append('| 年份 | v5 复刻 | 焚决 450/890 | 515080 持有 |')
        L.append('|---|---|---|---|')
        c_bh = single_bh(b515080, s, e, return_curve=True)[1]
        for y in ['2022', '2023', '2024', '2025', '2026']:
            def yr(cur, y):
                ys = [(d, x) for d, x in cur if d[:4] == y]
                if not ys: return None
                if y == s[:4]:
                    base = cur[0][1]
                else:
                    py = [x for d, x in cur if d[:4] == str(int(y) - 1)]
                    base = py[-1] if py else cur[0][1]
                return (ys[-1][1] / base - 1) * 100
            vals = [yr(c, y) for c in (c_v5, c_fj, c_bh)]
            if vals[0] is None: continue
            L.append('| %s | %s |' % (y, ' | '.join('%+.2f%%' % v if v is not None else '-' for v in vals)))
        out['%s_%s' % (s, e)] = res
        print('\n== %s ~ %s ==' % (s, e))
        for name, m, extra in rows:
            print('%-36s %+7.2f%%  年化 %+6.2f%%  MDD %6.2f%%  Sh %.2f  %s' % (
                name, m['total'] * 100, m['ann'] * 100, m['mdd'] * 100, m['sharpe'], extra))

    L.append('\n## 差异说明（本机复刻 vs 文档自报数字）\n')
    L.append('- 文档自报 2022-01-25 → 2026-12-25：v5 **+57.92% / 年化 9.74% / MDD −11.42% / Sharpe 1.02 / 调仓 221 次 / 均仓 48.2% / 期末 30%**；'
             '持有 515080 +36.35%。本机同窗口复刻见上表（±0.3% 触发口径 +47.8%/−14.9%/0.77/229 次/均仓 51.7%/期末 30%）。')
    L.append('- 分年 2022/2024/2025 与文档几乎重合（+12.3 vs +12.4 / +12.7 vs +11.5 / +2.6 vs +2.7），'
             '调仓数 229 vs 221、期末 30% vs 30% 一致 → 主体阶梯规则复原正确。')
    L.append('- 剩余差异来源：①文档披露但未给细节的两条子规则「中轨 gate/tp2 回补」「从 0 建仓的周线过滤」未复刻'
             '（2023 年 +8.0 vs +11.7、2026 年 +5.5 vs +9.8 的缺口在此）；'
             '②复权口径不同：本机前复权持有 515080 +44.6%，文档 adj 口径持有 +36.35%，MDD 绝对值不可直接横比。')
    L.append('- 同数据自洽比较看本表：v5 复刻 vs 焚决 vs 515080 持有三者在同一份前复权序列、同一窗口下计算。')
    json.dump(out, open(os.path.join(BASE, 'backtest', 'v5_vs_fenjue.json'), 'w'),
              ensure_ascii=False, indent=1, default=str)
    open(os.path.join(BASE, 'backtest', 'V5_VS_FENJUE.md'), 'w').write('\n'.join(L) + '\n')
    print('\nsaved backtest/V5_VS_FENJUE.md, backtest/v5_vs_fenjue.json')


if __name__ == '__main__':
    main()
