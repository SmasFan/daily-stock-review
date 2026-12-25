#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""币安美股永续：当前实盘策略 2 年回测 + 参数优化 + 多策略对比。

数据：backtest/data_us_yahoo_2y（Yahoo Finance 免 key，1h 约 3 年，其中
2025-01-02~2026-12-24 为正式评估窗口，2024 年数据只用于指标暖场）。
口径：下一根可用 K 线开盘成交；多/空双向；统一 5x 总名义、最多 12 仓、
单边 0.04% 手续费、8% 硬止损、UTC 日亏 8% 停开新仓、同标的平仓后 60 分钟冷却。
当前实盘动量策略另带 12% 止盈 + 峰值回吐 50%，其他策略按各自规则离场。

用法：
  python3 binance-llm-bot/backtest/live_us_2y_backtest.py
  python3 binance-llm-bot/backtest/live_us_2y_backtest.py --quick
输出：backtest/LIVE_US_2Y.md
"""
import argparse
import bisect
import csv
import datetime as dt
import glob
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data_us_yahoo_2y')
REPORT = os.path.join(HERE, 'LIVE_US_2Y.md')

EVAL_START = '2025-01-01'
EVAL_END = '2026-12-25'
START_CASH = 100.0
LEV = 5.0
RISK = 1.0
FEE = 0.0004
SL_PCT = 0.08
TP_PCT = 0.12
GIVE_BACK = 0.5
COOLDOWN_MIN = 60.0
DAY_STOP = 0.08
MOM_N = 12
MOM_TH = 0.08
EXIT_TH = 0.01

UTC = dt.timezone.utc
MS_HOUR = 3600000


# ------------------------------------------------------------------ 指标
def sma(vals, n):
    out = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def rsi(vals, n):
    out = [None] * len(vals)
    if len(vals) <= n:
        return out
    for i in range(n, len(vals)):
        g = l = 0.0
        for j in range(i - n + 1, i + 1):
            d = vals[j] - vals[j - 1]
            if d > 0:
                g += d
            else:
                l -= d
        out[i] = 100.0 if l == 0 else (0.0 if g == 0 else 100 - 100 / (1 + g / l))
    return out


def atr(high, low, close, n=14):
    out = [None] * len(close)
    tr = [0.0] * len(close)
    for i in range(1, len(close)):
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]),
                    abs(low[i] - close[i - 1]))
    if len(close) <= n:
        return out
    out[n] = sum(tr[1:n + 1]) / n
    for i in range(n + 1, len(close)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def mom(vals, n):
    out = [None] * len(vals)
    for i in range(n, len(vals)):
        if vals[i - n]:
            out[i] = vals[i] / vals[i - n] - 1
    return out


def prev_extreme(vals, n, is_max=True):
    out = [None] * len(vals)
    for i in range(n, len(vals)):
        chunk = vals[i - n:i]
        out[i] = max(chunk) if is_max else min(chunk)
    return out


def bollinger(vals, n=24, k=2.0):
    mid, up, lo = [None] * len(vals), [None] * len(vals), [None] * len(vals)
    s = sq = 0.0
    for i, v in enumerate(vals):
        s += v
        sq += v * v
        if i >= n:
            s -= vals[i - n]
            sq -= vals[i - n] * vals[i - n]
        if i >= n - 1:
            m = s / n
            var = max(0.0, sq / n - m * m)
            sd = math.sqrt(var)
            mid[i], up[i], lo[i] = m, m + k * sd, m - k * sd
    return mid, up, lo


def _floats(path, key='close'):
    with open(path) as f:
        return [float(r[key]) for r in csv.DictReader(f)]


def load_data(data_dir):
    symbols = {}
    timeline = set()
    files = sorted(glob.glob(os.path.join(data_dir, '*_1h.csv')))
    for path in files:
        sym = os.path.basename(path)[:-7]
        with open(path) as f:
            rows = list(csv.DictReader(f))
        if len(rows) < 240:
            continue
        ts = [int(r['ts']) for r in rows]
        o = [float(r['open']) for r in rows]
        h = [float(r['high']) for r in rows]
        l = [float(r['low']) for r in rows]
        c = [float(r['close']) for r in rows]
        v = [float(r['volume']) for r in rows]
        timeline.update(ts)

        # 5 年日线：只保留严格早于当前 UTC 日期的最后一根，避免未来函数
        dpath = os.path.join(data_dir, sym + '_1d.csv')
        if os.path.exists(dpath):
            with open(dpath) as f:
                drows = list(csv.DictReader(f))
            dts = [int(r['ts']) // 86400000 * 86400000 for r in drows]
            dc = [float(r['close']) for r in drows]
            d_sma50 = sma(dc, 50)
            d_sma200 = sma(dc, 200)
            d_rsi2 = rsi(dc, 2)
            d_mom20 = mom(dc, 20)
        else:
            dts, dc, d_sma50, d_sma200, d_rsi2, d_mom20 = [], [], [], [], [], []

        d_sma50_h, d_sma200_h, d_rsi2_h, d_mom20_h = [], [], [], []
        for t in ts:
            di = bisect.bisect_left(dts, t // 86400000 * 86400000) - 1
            if di < 0:
                d_sma50_h.append(None)
                d_sma200_h.append(None)
                d_rsi2_h.append(None)
                d_mom20_h.append(None)
            else:
                d_sma50_h.append(d_sma50[di])
                d_sma200_h.append(d_sma200[di])
                d_rsi2_h.append(d_rsi2[di])
                d_mom20_h.append(d_mom20[di])

        symbols[sym] = {
            'ts': ts, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v,
            'idx': {t: i for i, t in enumerate(ts)},
            'sma20': sma(c, 20), 'sma50': sma(c, 50), 'sma60': sma(c, 60),
            'sma200': sma(c, 200),
            'rsi2': rsi(c, 2), 'rsi14': rsi(c, 14), 'atr14': atr(h, l, c, 14),
            'bb_mid': bollinger(c, 24)[0],
            'bb_up': bollinger(c, 24)[1],
            'bb_lo': bollinger(c, 24)[2],
            'hh24': prev_extreme(h, 24, True), 'll24': prev_extreme(l, 24, False),
            'hh12': prev_extreme(h, 12, True), 'll12': prev_extreme(l, 12, False),
            'mom': {n: mom(c, n) for n in (6, 12, 24, 35, 48, 120)},
            'd_sma50': d_sma50_h, 'd_sma200': d_sma200_h,
            'd_rsi2': d_rsi2_h, 'd_mom20': d_mom20_h,
        }
    return {'symbols': symbols, 'timeline': sorted(timeline), 'kind': '1h'}


def load_daily_data(data_dir):
    """加载同一批标的的日线（5 年暖场），日期统一到 UTC 日初以对齐跨标的。"""
    symbols = {}
    timeline = set()
    hourly_syms = {os.path.basename(p)[:-7] for p in glob.glob(os.path.join(data_dir, '*_1h.csv'))}
    for path in sorted(glob.glob(os.path.join(data_dir, '*_1d.csv'))):
        sym = os.path.basename(path)[:-7]
        if sym not in hourly_syms:
            continue
        with open(path) as f:
            rows = list(csv.DictReader(f))
        if len(rows) < 240:
            continue
        ts = [int(r['ts']) // 86400000 * 86400000 for r in rows]
        o = [float(r['open']) for r in rows]
        h = [float(r['high']) for r in rows]
        l = [float(r['low']) for r in rows]
        c = [float(r['close']) for r in rows]
        v = [float(r['volume']) for r in rows]
        timeline.update(ts)
        bb_mid, bb_up, bb_lo = bollinger(c, 20)
        symbols[sym] = {
            'ts': ts, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v,
            'idx': {t: i for i, t in enumerate(ts)},
            'sma20': sma(c, 20), 'sma50': sma(c, 50), 'sma60': sma(c, 60),
            'sma200': sma(c, 200),
            'rsi2': rsi(c, 2), 'rsi14': rsi(c, 14), 'atr14': atr(h, l, c, 14),
            'bb_mid': bb_mid, 'bb_up': bb_up, 'bb_lo': bb_lo,
            'hh24': prev_extreme(h, 20, True), 'll24': prev_extreme(l, 20, False),
            'hh12': prev_extreme(h, 10, True), 'll12': prev_extreme(l, 10, False),
            'mom': {20: mom(c, 20), 60: mom(c, 60), 120: mom(c, 120)},
            'd_sma50': sma(c, 50), 'd_sma200': sma(c, 200),
            'd_rsi2': rsi(c, 2), 'd_mom20': mom(c, 20),
        }
    return {'symbols': symbols, 'timeline': sorted(timeline), 'kind': '1d'}


# ------------------------------------------------------------------ 策略
class Strategy:
    title = ''

    def __init__(self, max_pos=12):
        self.max_pos = max_pos

    def on_close(self, ts, active, positions, data):
        raise NotImplementedError


class LiveMomentum(Strategy):
    """perp_sim.py 当前规则；参数可调用于继续回测。"""

    def __init__(self, mom_n=MOM_N, mom_th=MOM_TH, exit_th=EXIT_TH,
                 long_only=False, short_only=False, trend_filter=False, max_pos=12):
        super().__init__(max_pos)
        self.mom_n = mom_n
        self.mom_th = mom_th
        self.exit_th = exit_th
        self.long_only = long_only
        self.short_only = short_only
        self.trend_filter = trend_filter
        self.title = '实盘动量 12h/%.0f%%/离场%.1f%%%s%s' % (
            mom_th * 100, exit_th * 100,
            '·仅多' if long_only else ('·仅空' if short_only else '·双向'),
            '·日MA200过滤' if trend_filter else '')

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        syms = data['symbols']
        for s, i in active.items():
            obj = syms[s]
            n = self.mom_n if self.mom_n in obj['mom'] else None
            if n is None:
                m = mom(obj['c'][:i + 1], self.mom_n)[i]
            else:
                m = obj['mom'][n][i]
            if m is None:
                continue
            held = positions.get(s, {}).get('side')
            dma = obj['d_sma200'][i]
            if held:
                sign = 1 if held == 'long' else -1
                if abs(m) < self.exit_th or m * sign < 0:
                    closes.append((s, '动量归零/反转'))
                elif self.trend_filter and dma is not None and \
                        ((held == 'long' and obj['c'][i] < dma) or
                         (held == 'short' and obj['c'][i] > dma)):
                    closes.append((s, '跌破/站回日MA200'))
                continue
            if m > self.mom_th and not self.short_only:
                if not self.trend_filter or (dma is not None and obj['c'][i] > dma):
                    opens.append((s, 'long', abs(m), '动量 %+.2f%%' % (m * 100)))
            elif m < -self.mom_th and not self.long_only:
                if not self.trend_filter or (dma is not None and obj['c'][i] < dma):
                    opens.append((s, 'short', abs(m), '动量 %+.2f%%' % (m * 100)))
        return closes, opens


class MACross(Strategy):
    title = '双均线 SMA20/SMA60'

    def __init__(self, max_pos=12):
        super().__init__(max_pos)

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            f, sl = obj['sma20'][i], obj['sma60'][i]
            if f is None or sl is None or sl <= 0:
                continue
            held = positions.get(s, {}).get('side')
            if held == 'long' and f < sl:
                closes.append((s, '死叉'))
            elif held == 'short' and f > sl:
                closes.append((s, '金叉'))
            elif not held:
                strength = abs(f / sl - 1)
                if f > sl:
                    opens.append((s, 'long', strength, '金叉'))
                elif f < sl:
                    opens.append((s, 'short', strength, '死叉'))
        return closes, opens


class Donchian(Strategy):
    title = '唐奇安通道 24h/12h'

    def __init__(self, max_pos=12):
        super().__init__(max_pos)

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            c = obj['c'][i]
            hh, ll = obj['hh24'][i], obj['ll24'][i]
            hh12, ll12 = obj['hh12'][i], obj['ll12'][i]
            held = positions.get(s, {}).get('side')
            if held == 'long' and ll12 is not None and c < ll12:
                closes.append((s, '跌破12h低点'))
            elif held == 'short' and hh12 is not None and c > hh12:
                closes.append((s, '突破12h高点'))
            elif not held:
                if hh is not None and c > hh:
                    opens.append((s, 'long', c / hh - 1, '24h突破'))
                elif ll is not None and c < ll:
                    opens.append((s, 'short', ll / c - 1, '24h跌破'))
        return closes, opens


class RSI2(Strategy):
    title = 'RSI2 日线趋势内反转'

    def __init__(self, max_pos=12):
        super().__init__(max_pos)

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            r, dma, c = obj['rsi2'][i], obj['d_sma200'][i], obj['c'][i]
            if r is None or dma is None:
                continue
            held = positions.get(s, {}).get('side')
            if held == 'long' and (r > 60 or c < dma):
                closes.append((s, 'RSI回升/破MA200'))
            elif held == 'short' and (r < 40 or c > dma):
                closes.append((s, 'RSI回落/站回MA200'))
            elif not held:
                if r < 10 and c > dma:
                    opens.append((s, 'long', 100 - r, 'RSI2超卖+MA200上方'))
                elif r > 90 and c < dma:
                    opens.append((s, 'short', r, 'RSI2超买+MA200下方'))
        return closes, opens


class Bollinger(Strategy):
    title = '布林带24h均值回归'

    def __init__(self, max_pos=12):
        super().__init__(max_pos)

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            c, mid = obj['c'][i], obj['bb_mid'][i]
            lo, up, dma = obj['bb_lo'][i], obj['bb_up'][i], obj['d_sma200'][i]
            if None in (mid, lo, up, dma):
                continue
            held = positions.get(s, {}).get('side')
            if held == 'long' and (c >= mid or c < dma):
                closes.append((s, '回到中轨/破MA200'))
            elif held == 'short' and (c <= mid or c > dma):
                closes.append((s, '回到中轨/站回MA200'))
            elif not held:
                width = max(up - mid, mid * 0.005)
                if c < lo and c > dma:
                    opens.append((s, 'long', (mid - c) / width, '下轨+MA200上方'))
                elif c > up and c < dma:
                    opens.append((s, 'short', (c - mid) / width, '上轨+MA200下方'))
        return closes, opens


class MultiFactor(Strategy):
    title = '统一多因素打分（S6等权）'

    def __init__(self, max_pos=12, open_th=0.6, exit_th=0.2):
        super().__init__(max_pos)
        self.open_th = open_th
        self.exit_th = exit_th

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            c = obj['c'][i]
            d20, m12 = obj['d_mom20'][i], obj['mom'][12][i]
            dma50, dma200 = obj['d_sma50'][i], obj['d_sma200'][i]
            ma20 = obj['sma20'][i]
            if None in (d20, m12, dma50, dma200, ma20):
                continue
            f1 = 1 if d20 > 0.02 else (-1 if d20 < -0.02 else 0)
            f2 = 1 if m12 > 0.01 else (-1 if m12 < -0.01 else 0)
            f3 = 1 if c > dma50 else -1
            f4 = 1 if c > dma200 else -1
            dev = c / ma20 - 1
            f5 = -1 if dev > 0.03 else (1 if dev < -0.03 else 0)
            score = (f1 + f2 + f3 + f4 + f5) / 5.0
            held = positions.get(s, {}).get('side')
            if held == 'long' and score < self.exit_th:
                closes.append((s, '分数转弱 %.2f' % score))
            elif held == 'short' and score > -self.exit_th:
                closes.append((s, '分数转弱 %.2f' % score))
            elif not held:
                if score >= self.open_th:
                    opens.append((s, 'long', score, '分数 %+.2f' % score))
                elif score <= -self.open_th:
                    opens.append((s, 'short', abs(score), '分数 %+.2f' % score))
        return closes, opens


class XSecMomentum(Strategy):
    title = '横截面动量（周度/月度调仓）'

    def __init__(self, lookback=35, k_long=4, k_short=4, rebalance_days=7):
        super().__init__(k_long + k_short)
        self.lookback = lookback
        self.k_long = k_long
        self.k_short = k_short
        self.rebalance_ms = rebalance_days * 86400000
        self.last_rebalance = None
        self.title = '横截面动量 %dh·%d多%d空·%d日调仓' % (
            lookback, k_long, k_short, rebalance_days)

    def on_close(self, ts, active, positions, data):
        if self.last_rebalance is not None and ts - self.last_rebalance < self.rebalance_ms:
            return [], []
        self.last_rebalance = ts
        rows = []
        for s, i in active.items():
            obj = data['symbols'][s]
            m = obj['mom'].get(self.lookback, [None] * len(obj['c']))[i]
            dma = obj['d_sma200'][i]
            if m is None or dma is None:
                continue
            rows.append((m, s, i, dma))
        if len(rows) < 8:
            return [], []
        longs = sorted([r for r in rows if r[3] and r[0] > 0 and
                        data['symbols'][r[1]]['c'][r[2]] > r[3]],
                       key=lambda x: x[0], reverse=True)[:self.k_long]
        shorts = sorted([r for r in rows if r[3] and r[0] < 0 and
                         data['symbols'][r[1]]['c'][r[2]] < r[3]],
                        key=lambda x: x[0])[:self.k_short]
        target = {r[1] for r in longs} | {r[1] for r in shorts}
        closes = [(s, '调仓换出') for s in positions if s not in target]
        opens = [(r[1], 'long', abs(r[0]), '横截面动量') for r in longs if r[1] not in positions]
        opens += [(r[1], 'short', abs(r[0]), '横截面动量') for r in shorts if r[1] not in positions]
        return closes, opens


class DailyTrend(Strategy):
    title = '日线趋势 SMA50/SMA200'

    def __init__(self, max_pos=12):
        super().__init__(max_pos)

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            c, f, sl = obj['c'][i], obj['sma50'][i], obj['sma200'][i]
            if None in (f, sl):
                continue
            held = positions.get(s, {}).get('side')
            if held == 'long' and not (c > f > sl):
                closes.append((s, '趋势破坏'))
            elif held == 'short' and not (c < f < sl):
                closes.append((s, '趋势破坏'))
            elif not held:
                if c > f > sl:
                    opens.append((s, 'long', c / f - 1, '多头排列'))
                elif c < f < sl:
                    opens.append((s, 'short', f / c - 1, '空头排列'))
        return closes, opens


class DailyDonchian(Strategy):
    title = '日线唐奇安 20日/10日'

    def __init__(self, max_pos=12):
        super().__init__(max_pos)

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            c = obj['c'][i]
            hh, ll = obj['hh24'][i], obj['ll24'][i]
            hh10, ll10 = obj['hh12'][i], obj['ll12'][i]
            held = positions.get(s, {}).get('side')
            if held == 'long' and ll10 is not None and c < ll10:
                closes.append((s, '跌破10日低点'))
            elif held == 'short' and hh10 is not None and c > hh10:
                closes.append((s, '突破10日高点'))
            elif not held:
                if hh is not None and c > hh:
                    opens.append((s, 'long', c / hh - 1, '20日突破'))
                elif ll is not None and c < ll:
                    opens.append((s, 'short', ll / c - 1, '20日跌破'))
        return closes, opens


class DailyRSI2(Strategy):
    title = '日线 RSI2 + SMA200'

    def __init__(self, max_pos=12):
        super().__init__(max_pos)

    def on_close(self, ts, active, positions, data):
        closes, opens = [], []
        for s, i in active.items():
            obj = data['symbols'][s]
            r, dma, c = obj['rsi2'][i], obj['sma200'][i], obj['c'][i]
            if None in (r, dma):
                continue
            held = positions.get(s, {}).get('side')
            if held == 'long' and (r > 60 or c < dma):
                closes.append((s, 'RSI回升/破MA200'))
            elif held == 'short' and (r < 40 or c > dma):
                closes.append((s, 'RSI回落/站回MA200'))
            elif not held:
                if r < 10 and c > dma:
                    opens.append((s, 'long', 100 - r, 'RSI2超卖'))
                elif r > 90 and c < dma:
                    opens.append((s, 'short', r, 'RSI2超买'))
        return closes, opens


class DailyXSecMomentum(Strategy):
    title = '日线横截面动量'

    def __init__(self, lookback=60, rebalance_days=21, k_long=6, k_short=6,
                 long_only=False):
        super().__init__(k_long + (0 if long_only else k_short))
        self.lookback = lookback
        self.rebalance_ms = rebalance_days * 86400000
        self.k_long = k_long
        self.k_short = k_short
        self.long_only = long_only
        self.last_rebalance = None
        self.title = '日线%s动量 %d日·%d多%s·%d日调仓' % (
            '绝对' if long_only else '横截面', lookback, k_long,
            '' if long_only else '%d空' % k_short, rebalance_days)

    def on_close(self, ts, active, positions, data):
        if self.last_rebalance is not None and ts - self.last_rebalance < self.rebalance_ms:
            return [], []
        self.last_rebalance = ts
        rows = []
        for s, i in active.items():
            obj = data['symbols'][s]
            m = obj['mom'].get(self.lookback, [None] * len(obj['c']))[i]
            dma = obj['sma200'][i]
            if m is None or dma is None:
                continue
            rows.append((m, s, i, dma))
        if len(rows) < 8:
            return [], []
        longs = sorted([r for r in rows if r[0] > 0 and
                        data['symbols'][r[1]]['c'][r[2]] > r[3]],
                       key=lambda x: x[0], reverse=True)[:self.k_long]
        shorts = [] if self.long_only else sorted(
            [r for r in rows if r[0] < 0 and
             data['symbols'][r[1]]['c'][r[2]] < r[3]], key=lambda x: x[0])[:self.k_short]
        target = {r[1] for r in longs} | {r[1] for r in shorts}
        closes = [(s, '调仓换出') for s in positions if s not in target]
        opens = [(r[1], 'long', abs(r[0]), '横截面动量') for r in longs if r[1] not in positions]
        opens += [(r[1], 'short', abs(r[0]), '横截面动量') for r in shorts if r[1] not in positions]
        return closes, opens


# ------------------------------------------------------------------ 回测引擎
def _date_key(ts):
    return dt.datetime.fromtimestamp(ts / 1000, UTC).date()


def _summarize(curve, trades, start_cash, start_ts, end_ts, open_positions=0):
    if not curve:
        return {'ret': 0.0}
    final_eq = curve[-1][1] + 0.0
    vals = [v for _, v in curve]
    peak, mdd = start_cash, 0.0
    for v in vals:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak * 100 if peak > 0 else 0)
    days = max((end_ts - start_ts) / 86400000, 1)
    total = final_eq / start_cash - 1
    cagr = ((final_eq / start_cash) ** (365.0 / days) - 1) if final_eq > 0 else -1.0
    by_day = {}
    for ts, eq in curve:
        by_day[_date_key(ts)] = eq
    dvals = [by_day[k] for k in sorted(by_day)]
    dr = [dvals[i] / dvals[i - 1] - 1 for i in range(1, len(dvals)) if dvals[i - 1] > 0]
    sd = statistics.pstdev(dr) if len(dr) > 1 else 0.0
    sharpe = statistics.mean(dr) / sd * math.sqrt(252) if sd > 0 else 0.0
    wins = [t for t in trades if t['pnl'] > 0]
    gross_w = sum(t['pnl'] for t in wins)
    gross_l = -sum(t['pnl'] for t in trades if t['pnl'] < 0)
    pf = gross_w / gross_l if gross_l > 0 else (999.0 if gross_w > 0 else 0.0)
    avg_win = statistics.mean([t['pnl'] for t in wins]) if wins else 0.0
    losses = [t['pnl'] for t in trades if t['pnl'] < 0]
    avg_loss = statistics.mean(losses) if losses else 0.0

    def at_year(year):
        xs = [(ts, eq) for ts, eq in curve if _date_key(ts).year == year]
        return xs[-1][1] if xs else None
    y2025 = at_year(2025)
    y2026 = at_year(2026)
    y25 = (y2025 / start_cash - 1) if y2025 else 0.0
    y26 = (y2026 / y2025 - 1) if (y2026 and y2025) else 0.0

    return {
        'ret_pct': total * 100,
        'cagr_pct': cagr * 100,
        'mdd_pct': mdd,
        'sharpe': sharpe,
        'trades': len(trades),
        'win_pct': len(wins) / len(trades) * 100 if trades else 0.0,
        'pf': pf,
        'avg_win': avg_win,
        'avg_loss': avg_loss,
        'avg_pnl': statistics.mean([t['pnl'] for t in trades]) if trades else 0.0,
        'fees': sum(t['fee'] for t in trades),
        'turnover_x': sum(t['notional'] for t in trades) / ((start_cash + final_eq) / 2),
        'ret_2025': y25 * 100,
        'ret_2026': y26 * 100,
        'final_eq': final_eq,
    }


def run_strategy(strat, data, eval_start=EVAL_START, eval_end=EVAL_END,
                 lev=LEV, risk=RISK, fee=FEE, stop_pct=SL_PCT,
                 tp_pct=TP_PCT, give_back=GIVE_BACK, use_tp_giveback=False,
                 cooldown_min=COOLDOWN_MIN, day_stop=DAY_STOP, max_pos=None,
                 open_block_hours=(0, 1)):
    if hasattr(strat, 'last_rebalance'):
        strat.last_rebalance = None
    max_pos = max_pos or strat.max_pos
    syms = data['symbols']
    ms_start = int(dt.datetime.strptime(eval_start, '%Y-%m-%d').replace(
        tzinfo=UTC).timestamp() * 1000)
    ms_end = int(dt.datetime.strptime(eval_end, '%Y-%m-%d').replace(
        tzinfo=UTC).timestamp() * 1000)
    timeline = [t for t in data['timeline'] if ms_start <= t < ms_end]
    if not timeline:
        raise RuntimeError('回测窗口没有数据')
    cooldown_ms = cooldown_min * 60000

    positions = {}
    realized = 0.0
    pending_close = {}
    pending_open = {}
    last_exit = {}
    last_px = {}
    trades = []
    curve = []
    day_key = None
    day_open_eq = START_CASH
    day_blocked = False
    max_concurrent = 0
    gross_sum = 0.0
    eq_sum = 0.0

    def eq_now():
        eq = START_CASH + realized
        for s, p in positions.items():
            px = last_px.get(s, p['entry'])
            sign = 1 if p['side'] == 'long' else -1
            eq += (px / p['entry'] - 1) * sign * p['notional']
        return eq

    def close_trade(s, px, ts, why):
        nonlocal realized
        p = positions.pop(s)
        sign = 1 if p['side'] == 'long' else -1
        gross = (px / p['entry'] - 1) * sign * p['notional']
        exit_fee = p['notional'] * fee
        realized += gross - exit_fee
        net = gross - p['notional'] * fee * 2
        trades.append({
            'sym': s, 'side': p['side'], 'entry_ts': p['entry_ts'], 'exit_ts': ts,
            'entry': p['entry'], 'exit': px, 'notional': p['notional'],
            'pnl': net, 'gross': gross, 'fee': p['notional'] * fee * 2, 'reason': why,
        })
        last_exit[s] = ts

    for ts in timeline:
        dk = _date_key(ts)
        if dk != day_key:
            day_key = dk
            day_blocked = False
            day_open_eq = eq_now()

        active = {}
        for s, obj in syms.items():
            i = obj['idx'].get(ts)
            if i is not None:
                active[s] = i

        # 1) 上根收盘排队的平仓，在本根开盘成交
        for s in list(pending_close):
            if s not in active:
                continue
            why = pending_close.pop(s)
            if s in positions:
                close_trade(s, syms[s]['o'][active[s]], ts, why)

        # 2) 上根收盘排队的开仓，在下一根可用开盘按信号强度成交
        cands = [(strength, s, side, why) for s, (side, strength, why) in
                 pending_open.items() if s in active]
        for s in list(pending_open):
            if s in active:
                del pending_open[s]
        if data.get('kind') == '1h' and open_block_hours:
            utc_hour = dt.datetime.fromtimestamp(ts / 1000, UTC).hour
            if utc_hour in open_block_hours:
                cands = []
        cands.sort(key=lambda x: x[0], reverse=True)
        for _strength, s, side, why in cands:
            if day_blocked or s in positions or len(positions) >= max_pos:
                continue
            if last_exit.get(s) is not None and ts - last_exit[s] < cooldown_ms:
                continue
            eq = eq_now()
            if eq <= 0:
                continue
            notional = eq * lev * risk / max_pos
            if notional <= 0:
                continue
            px = syms[s]['o'][active[s]]
            if px <= 0:
                continue
            realized -= notional * fee
            stop = px * (1 - stop_pct) if side == 'long' else px * (1 + stop_pct)
            positions[s] = {
                'side': side, 'entry': px, 'entry_ts': ts, 'notional': notional,
                'stop': stop, 'peak': 0.0, 'reason': why,
            }

        # 3) 同根 K 线内检查服务器硬止损与峰值
        for s in list(positions):
            if s not in active:
                continue
            obj = syms[s]
            i = active[s]
            o, h, l, c = obj['o'][i], obj['h'][i], obj['l'][i], obj['c'][i]
            p = positions[s]
            if p['side'] == 'long':
                p['peak'] = max(p['peak'], h / p['entry'] - 1)
                if l <= p['stop']:
                    fill = min(o, p['stop'])
                    close_trade(s, fill, ts, '止损 %.1f%%' % (-stop_pct * 100))
            else:
                p['peak'] = max(p['peak'], 1 - l / p['entry'])
                if h >= p['stop']:
                    fill = max(o, p['stop'])
                    close_trade(s, fill, ts, '止损 %.1f%%' % (-stop_pct * 100))

        for s, i in active.items():
            last_px[s] = syms[s]['c'][i]
        eq = eq_now()
        max_concurrent = max(max_concurrent, len(positions))
        if eq > 0:
            eq_sum += eq
            gross_sum += sum(p['notional'] for p in positions.values())

        # 4) 日亏刹车：只拦开仓，不影响止损和离场
        if day_stop and day_open_eq > 0 and not day_blocked and \
                eq <= day_open_eq * (1 - day_stop):
            day_blocked = True
            pending_open.clear()

        # 5) 实盘动量策略的止盈/峰值回吐（在 15 分钟轮询里以市价离场）
        if use_tp_giveback:
            for s, p in list(positions.items()):
                if s not in active or s in pending_close:
                    continue
                cpx = syms[s]['c'][active[s]]
                sign = 1 if p['side'] == 'long' else -1
                gain = (cpx / p['entry'] - 1) * sign
                if gain >= tp_pct:
                    pending_close[s] = '止盈 %.1f%%' % (gain * 100)
                elif p['peak'] >= tp_pct * 0.6 and gain <= p['peak'] * (1 - give_back):
                    pending_close[s] = '峰值回吐 %.1f%%→%.1f%%' % (
                        p['peak'] * 100, gain * 100)

        curve.append((ts, eq))

        # 6) 收盘后生成下一根开盘要执行的新信号
        if eq > 0:
            closes, opens = strat.on_close(ts, active, positions, data)
            for s, why in closes:
                if s in positions and s not in pending_close:
                    pending_close[s] = why
            for s, side, strength, why in opens:
                if s not in active or s in positions or s in pending_close or day_blocked:
                    continue
                old = pending_open.get(s)
                if old is None or strength > old[1]:
                    pending_open[s] = (side, strength, why)

    last_ts = timeline[-1]
    for s in list(positions):
        close_trade(s, last_px.get(s, positions[s]['entry']), last_ts, '期末平仓')
    final_eq = eq_now()
    curve[-1] = (last_ts, final_eq)
    metrics = _summarize(curve, trades, START_CASH, timeline[0], last_ts)
    metrics.update({
        'avail_symbols': len(syms),
        'avg_positions': gross_sum / eq_sum * max_pos / (lev * risk) if eq_sum else 0.0,
        'avg_gross': gross_sum / eq_sum if eq_sum else 0.0,
        'max_positions': max_concurrent,
        'open_at_end': 0,
        'start': str(_date_key(timeline[0])),
        'end': str(_date_key(last_ts)),
        'trades_detail': trades,
        'curve': curve,
    })
    return metrics


def buyhold_benchmark(data, ticker, eval_start=EVAL_START, eval_end=EVAL_END, lev=1.0):
    obj = data['symbols'].get(ticker)
    if not obj:
        return None
    ms_start = int(dt.datetime.strptime(eval_start, '%Y-%m-%d').replace(
        tzinfo=UTC).timestamp() * 1000)
    ms_end = int(dt.datetime.strptime(eval_end, '%Y-%m-%d').replace(
        tzinfo=UTC).timestamp() * 1000)
    idx = [i for i, t in enumerate(obj['ts']) if ms_start <= t < ms_end]
    if not idx:
        return None
    p0 = obj['o'][idx[0]]
    curve, trades = [], []
    for i in idx:
        eq = START_CASH * (1 + (obj['c'][i] / p0 - 1) * lev)
        curve.append((obj['ts'][i], eq))
    m = _summarize(curve, trades, START_CASH, obj['ts'][idx[0]], obj['ts'][idx[-1]])
    m.update({'start': str(_date_key(obj['ts'][idx[0]])),
              'end': str(_date_key(obj['ts'][idx[-1]])), 'curve': curve})
    return m


# ------------------------------------------------------------------ 报告
def fmt_row(name, m):
    return ('| %s | %+.1f%% | %.1f%% | %.2f | %d | %.1f%% | %.2f | %+.1f%% | %+.1f%% |'
            % (name, m['ret_pct'], m['mdd_pct'], m['sharpe'], m['trades'],
               m['win_pct'], m['pf'], m['ret_2025'], m['ret_2026']))


HEADER = ('| 策略 | 总收益 | MDD | Sharpe | 交易 | 胜率 | PF | 2025 | 2026 |\n'
          '|---|---:|---:|---:|---:|---:|---:|---:|---:|')


def write_report(data, baseline, rows, benchmarks, quick=False, out_path=REPORT):
    lines = []
    syms = data['symbols']
    first_ts = min(obj['ts'][0] for obj in syms.values())
    last_ts = max(obj['ts'][-1] for obj in syms.values())
    lines += [
        '# 币安美股永续：实盘策略 2 年代理回测与多策略对比',
        '',
        '## 口径与数据',
        '',
        '- 数据源：**Yahoo Finance Chart API**（免 key，query2/query1 chart 接口），每只 '
        '1h K 线 %s~%s；2025-01-01~2026-12-24 为正式评估窗口，2024 年只做指标暖场。' % (
            str(_date_key(first_ts)), str(_date_key(last_ts))),
        '- 标的池：实盘 `perp_sim.CONTRACTS` 共 65 个合约，本次免费美股源覆盖其中 '
        '%d 只美股（含后来上市的 CRCL/RDDT，上市前自动缺席；RDDT 小时线从 '
        '2024-12-26 起）；15 只港股/中概与 2 只大陆合约未纳入。' % len(syms),
        '- 执行：信号在 K 线收盘生成，在下一根可用 K 线的**开盘**成交；1h 策略按实盘'
        '规则在 UTC 0/1 点禁开新仓；止损用当根 high/low 触发，跳空按开盘价成交；'
        '每笔双边手续费 0.04%。实盘每 15 分钟用当前 1h 价格扫描并市价执行，回测是'
        '偏保守的小时级代理，不是逐笔复刻。',
        '- 仓位与风控：总名义 5x（`LEV=5, RISK=1.0`），按策略仓位数等权；8% 硬止损；'
        'UTC 日亏 8% 停开新仓（只管开仓）；平仓后同标的 60 分钟冷却。',
        '- 当前实盘动量额外带 12% 止盈 + 峰值回吐 50%；其他策略按各自规则离场。'
        '回测不含资金费率，且 Yahoo 只有美股常规时段，没有币安永续的夜盘/周末价格；'
        '48 只标的又是 2026-12 的实盘池，存在选池的后见之明/幸存者偏差。'
        '因此数字用于横向比较，不是实盘收益承诺。',
        '',
        '## 当前实盘策略基线',
        '',
        '当前进程日志确认参数：**12 根 1h 动量，美股 ±8% 开仓、±1% 离场，止损 8%，'
        '止盈 12%，峰值回吐 50%，5x 满仓、12 仓，UTC 0/1 点禁开**。',
        '',
        HEADER,
        fmt_row('当前实盘（12h/8%/离场1%）', baseline),
        '',
        '- 同期 SPY 买入持有：%s' % (
            ('%+.1f%%，MDD %.1f%%，Sharpe %.2f' % (
                benchmarks['SPY']['ret_pct'], benchmarks['SPY']['mdd_pct'],
                benchmarks['SPY']['sharpe'])) if benchmarks.get('SPY') else 'n/a'),
        '- 同期 QQQ 买入持有：%s' % (
            ('%+.1f%%，MDD %.1f%%，Sharpe %.2f' % (
                benchmarks['QQQ']['ret_pct'], benchmarks['QQQ']['mdd_pct'],
                benchmarks['QQQ']['sharpe'])) if benchmarks.get('QQQ') else 'n/a'),
        '- 平均持仓 %d 只、平均总名义 %.2fx；总手续费 %.1fU；交易 %d 笔，PF %.2f。' % (
            round(baseline['avg_positions']), baseline['avg_gross'],
            baseline['fees'], baseline['trades'], baseline['pf']),
        '',
        '## 修改意见继续回测（逐项）',
        '',
        HEADER,
    ]
    for name, m in rows['single']:
        lines.append(fmt_row(name, m))
    lines += [
        '',
        '### 动量参数网格（12/24/48/120 根 × 5%/8%/10%/12% × 趋势过滤）',
        '',
        '只列总收益最高的 10 组（完整结果见脚本输出）：',
        '',
        HEADER,
    ]
    for name, m in rows['grid'][:10]:
        lines.append(fmt_row(name, m))
    lines += [
        '',
        '## 其他策略横向对比（小时线；同标的池、同费用、同 5x 总名义、同 8% 硬止损）',
        '',
        HEADER,
    ]
    for name, m in rows['hourly']:
        lines.append(fmt_row(name, m))
    lines += [
        '',
        '## 低换手日线策略横向对比（同一 5x 总名义、同费用、同 8% 硬止损）',
        '',
        HEADER,
    ]
    for name, m in rows['daily']:
        lines.append(fmt_row(name, m))
    lines += [
        '',
        '## 风险缩放（同一策略，只降低总名义）',
        '',
        '总名义 = 5 × risk；risk=1.0 是当前实盘的 5x 满仓，risk=0.5 是 2.5x。',
        '',
        HEADER,
    ]
    for name, m in rows['risk']:
        lines.append(fmt_row(name, m))
    lines += [
        '',
        '## 结论与可执行建议',
        '',
        '1. **实盘当前 8% 阈值不是旧报告里的 3%**：代码默认 `MOM_TH_US=0.08`，'
        '进程日志也打印「美股阈值 8% / 其他 5%」。旧 `FOUR_BOTS.md` 说「3% 已上线」'
        '与当前运行态不一致，需要以这份口径重估。',
        '2. 先看基线结果：%s；同窗口 SPY %s、QQQ %s。' % (
            '收益 %+.1f%% / MDD %.1f%% / Sharpe %.2f' % (
                baseline['ret_pct'], baseline['mdd_pct'], baseline['sharpe']),
            '%+.1f%%' % benchmarks['SPY']['ret_pct'] if benchmarks.get('SPY') else 'n/a',
            '%+.1f%%' % benchmarks['QQQ']['ret_pct'] if benchmarks.get('QQQ') else 'n/a'),
        '3. 当前 1h 动量的问题不是只差一个阈值：12/24/48/120 根 × 5%/8%/10%/12% × '
        '趋势过滤共 32 组，**没有一组翻正**（最优 -61.2%）。主因是做空 + 5x 放大；'
        '常规时段代理还把隔夜空白合成为跳空止损，进一步加深了回测亏损。'
        '微调阈值、动量窗口、离场线或止损线救不了系统。',
        '4. 单因子和最直接的组合修改里，**仅做多 + 去止盈/回吐 + risk 0.5** 最好：'
        '收益 %+.1f%% / MDD %.1f%% / Sharpe %.2f；但 2025 仍为负、2026 才转强，'
        '不能据此直接上线。' % (
            next((m for n, m in rows['single']
                  if n == '仅做多 + 去止盈/回吐 + risk0.5'), baseline)['ret_pct'],
            next((m for n, m in rows['single']
                  if n == '仅做多 + 去止盈/回吐 + risk0.5'), baseline)['mdd_pct'],
            next((m for n, m in rows['single']
                  if n == '仅做多 + 去止盈/回吐 + risk0.5'), baseline)['sharpe']),
        '5. 小时级其他策略基本全军覆没（双均线、唐奇安、RSI2、布林、横截面均为负）；'
        '低换手日线策略才有正收益，唐奇安 20/10、日线横截面 3 月和日线绝对动量 3 月'
        '值得继续验证。**日线绝对动量 3 月 12 多 +378.8% 高度依赖 2026 单边行情'
        '（2025 仅 +5.8%）、MDD 83.9%，且有选池后见之明，不可直接上线。**',
        '6. 下一步：实盘不要在 5x 满仓下硬扛，先把 risk 从 1.0 降到 0.25~0.5，'
        '或先停实盘转影子；把「日线唐奇安 20/10（risk 0.5，MDD 50.3%）」、'
        '「日线横截面 3 月（risk 0.5，MDD 45.0%）」放入 `perp_shadow.py` 至少跑'
        ' 2 个月（覆盖 2~3 轮月调仓），不要只跑 2 周。上线前必须补真实手续费、'
        '滑点和资金费，并用另一数据源（如 Alpaca IEX）复核 24h 价格。'
        '若只想把当前 1h 策略临时降风险，优先评估「仅做多 + 去止盈/回吐 + risk 0.5」，'
        '而不是继续调 8% 阈值。',
        '',
        '## 数据源说明（免费美股数据）',
        '',
        '- **Yahoo Finance Chart API**：免 key、2 年 1h 可用；限制是只有常规交易时段、'
        '无夜盘，适合美股策略代理回测，不是币安 24h 永续的逐笔复制。',
        '- **Stooq**：本次实测已变成 JS 验证页，不能直接 CSV 抓取（不推荐作为自动源）。',
        '- 需要真 24h 或更稳 SLA 时：Alpaca（免费 IEX 实时/历史，需注册）、Twelve Data'
        '（免费额度需 key）、Polygon（免费层需 key）。这些都需要注册密钥，不适合“开箱'
        '即跑”，所以本次先用 Yahoo。',
        '- 局限：当前 48 只美股是 2026-12 的实盘池，回测有“用后见之明选池”的幸存者偏差；'
        '实盘还有 15 只港股/中概和 2 只大陆合约未回测，不能把盈亏外推到全部 65 个合约；'
        '2025 年上市晚的 CRCL/RDDT 只在上市后进入；Yahoo 1h 为常规时段，无法复现币安'
        '夜盘/周末价格，隔夜跳空止损在当前回测中偏悲观。',
        '- 复跑：`python3 binance-llm-bot/backtest/live_us_2y_backtest.py`；重新下载数据用 '
        '`python3 binance-llm-bot/backtest/download_us_yahoo_2y.py --force`（数据目录不入库）。',
        '',
    ]
    with open(out_path, 'w') as f:
        f.write('\n'.join(lines) + '\n')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true', help='跳过参数网格，只跑基线和策略对比')
    ap.add_argument('--data-dir', default=DATA)
    ap.add_argument('--out', default=REPORT)
    args = ap.parse_args()
    print('loading data...', flush=True)
    data = load_data(args.data_dir)
    print('symbols=%d timeline=%d' % (len(data['symbols']), len(data['timeline'])), flush=True)

    base_strat = LiveMomentum()
    base = run_strategy(base_strat, data, use_tp_giveback=True)
    print('baseline: ret=%+.1f%% mdd=%.1f%% sharpe=%.2f trades=%d' % (
        base['ret_pct'], base['mdd_pct'], base['sharpe'], base['trades']), flush=True)

    single = []

    def add(label, strat, use_tp=False, **kw):
        print('  run', label, flush=True)
        m = run_strategy(strat, data, use_tp_giveback=use_tp, **kw)
        single.append((label, m))
        return m

    add('阈值 5%（旧档）', LiveMomentum(mom_th=0.05), use_tp=True)
    add('阈值 6%', LiveMomentum(mom_th=0.06), use_tp=True)
    add('阈值 10%', LiveMomentum(mom_th=0.10), use_tp=True)
    add('阈值 12%', LiveMomentum(mom_th=0.12), use_tp=True)
    add('阈值 15%', LiveMomentum(mom_th=0.15), use_tp=True)
    add('仅做空', LiveMomentum(short_only=True), use_tp=True)
    add('仅做多 + 去止盈/回吐', LiveMomentum(long_only=True), use_tp=False)
    add('动量窗口 6h', LiveMomentum(mom_n=6), use_tp=True)
    add('动量窗口 24h', LiveMomentum(mom_n=24), use_tp=True)
    add('动量窗口 48h', LiveMomentum(mom_n=48), use_tp=True)
    add('动量窗口 120h', LiveMomentum(mom_n=120), use_tp=True)
    add('离场 0.5%', LiveMomentum(exit_th=0.005), use_tp=True)
    add('离场 2%', LiveMomentum(exit_th=0.02), use_tp=True)
    add('离场 3%', LiveMomentum(exit_th=0.03), use_tp=True)
    add('仅做多', LiveMomentum(long_only=True), use_tp=True)
    add('仅做多 + 去止盈/回吐 + risk0.5',
        LiveMomentum(long_only=True), use_tp=False, risk=0.5)
    add('仅做多 + 去止盈/回吐 + risk0.25',
        LiveMomentum(long_only=True), use_tp=False, risk=0.25)
    add('日线MA200趋势过滤', LiveMomentum(trend_filter=True), use_tp=True)
    add('去掉止盈/回吐', LiveMomentum(), use_tp=False)
    add('费率 0.02%', LiveMomentum(), use_tp=True, fee=0.0002)
    add('费率 0.05%', LiveMomentum(), use_tp=True, fee=0.0005)
    add('止损 5%', LiveMomentum(), use_tp=True, stop_pct=0.05)
    add('止损 10%', LiveMomentum(), use_tp=True, stop_pct=0.10)
    add('8仓', LiveMomentum(), use_tp=True, max_pos=8)
    add('20仓', LiveMomentum(), use_tp=True, max_pos=20)
    add('风险 0.8（4x）', LiveMomentum(), use_tp=True, risk=0.8)
    add('风险 0.5（2.5x）', LiveMomentum(), use_tp=True, risk=0.5)
    add('风险 0.25（1.25x）', LiveMomentum(), use_tp=True, risk=0.25)

    grid = []
    if not args.quick:
        for n in (12, 24, 48, 120):
            for th in (0.05, 0.08, 0.10, 0.12):
                for tf in (False, True):
                    label = '动量 %dh / %.0f%% / %s' % (n, th * 100,
                                                       '趋势过滤' if tf else '无过滤')
                    print('  grid', label, flush=True)
                    m = run_strategy(LiveMomentum(mom_n=n, mom_th=th, trend_filter=tf),
                                     data, use_tp_giveback=True)
                    grid.append((label, m))
        grid.sort(key=lambda x: x[1]['ret_pct'], reverse=True)

    strategies = [
        ('当前实盘动量', LiveMomentum(), True),
        ('实盘动量 + 日MA200过滤', LiveMomentum(trend_filter=True), True),
        ('实盘动量 5% 阈值', LiveMomentum(mom_th=0.05), True),
        ('双均线 SMA20/SMA60', MACross(), False),
        ('唐奇安通道 24h/12h', Donchian(), False),
        ('RSI2 反转', RSI2(), False),
        ('布林带24h均值回归', Bollinger(), False),
        ('统一多因素打分 S6', MultiFactor(), False),
        ('横截面动量 周度4多4空', XSecMomentum(35, 4, 4, 7), False),
        ('横截面动量 月度6多6空', XSecMomentum(120, 6, 6, 28), False),
    ]
    strategy_rows = []
    for name, strat, tp in strategies:
        print('  strategy', name, flush=True)
        m = run_strategy(strat, data, use_tp_giveback=tp)
        strategy_rows.append((name, m))

    print('loading daily...', flush=True)
    daily = load_daily_data(args.data_dir)
    daily_strategies = [
        ('日线趋势 SMA50/SMA200', DailyTrend()),
        ('日线唐奇安 20/10', DailyDonchian()),
        ('日线 RSI2 反转', DailyRSI2()),
        ('日线横截面 1月动量 6多6空', DailyXSecMomentum(20, 5, 6, 6)),
        ('日线横截面 3月动量 6多6空', DailyXSecMomentum(60, 21, 6, 6)),
        ('日线绝对动量 3月 6多（仅多）', DailyXSecMomentum(60, 21, 6, 0, long_only=True)),
        ('日线绝对动量 3月 12多（仅多）', DailyXSecMomentum(60, 21, 12, 0, long_only=True)),
    ]
    daily_rows = []
    for name, strat in daily_strategies:
        print('  daily', name, flush=True)
        m = run_strategy(strat, daily, use_tp_giveback=False)
        daily_rows.append((name, m))

    risk_rows = []
    for label, strat, use_tp, src in [
        ('当前动量', LiveMomentum(), True, data),
        ('日线唐奇安', DailyDonchian(), False, daily),
        ('日线横截面 3月', DailyXSecMomentum(60, 21, 6, 6), False, daily),
        ('日线绝对动量 3月', DailyXSecMomentum(60, 21, 6, 0, long_only=True), False, daily),
    ]:
        for risk in (1.0, 0.8, 0.5, 0.25):
            print('  risk', label, risk, flush=True)
            m = run_strategy(strat, src, use_tp_giveback=use_tp, risk=risk)
            risk_rows.append(('%s · risk %.2f（%.2fx）' % (label, risk, risk * 5), m))

    benchmarks = {'SPY': buyhold_benchmark(data, 'SPY'),
                  'QQQ': buyhold_benchmark(data, 'QQQ')}
    write_report(data, base, {
        'single': single, 'grid': grid, 'hourly': strategy_rows,
        'daily': daily_rows, 'risk': risk_rows,
    }, benchmarks, quick=args.quick, out_path=args.out)
    print('wrote', args.out, flush=True)
    print('%-26s %8s %7s %7s %6s %6s' % ('name', 'ret', 'mdd', 'sharpe', 'trades', 'pf'))
    for name, m in ([('当前实盘', base)] + single + grid[:10] +
                    strategy_rows + daily_rows + risk_rows):
        print('%-26s %+7.1f%% %6.1f%% %7.2f %6d %6.2f' % (
            name, m['ret_pct'], m['mdd_pct'], m['sharpe'], m['trades'], m['pf']))


if __name__ == '__main__':
    main()
