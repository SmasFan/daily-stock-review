#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""候选 C · 日线 RSI(2) 均值回归（独立 PAPER 观察，不占主账户，不真实下单）。

规则与 backtest/compare_3m_strategies.py::run_rsi2 同口径：
  - 周期：日线（UTC 00:00 收线）
  - 指标：RSI(2)（近 2 日平均涨跌）、SMA200、ATR(14)
  - 做多：收盘 > SMA200 且 RSI(2) < 10；做空：收盘 < SMA200 且 RSI(2) > 90
  - 离场：多 RSI(2) > 60 / 空 RSI(2) < 40；或反向 3×ATR 止损（无固定止盈）
  - 组合：最多 5 仓，单笔名义 = 权益 × 2x × 0.5 / 5（= 0.2×权益），双边 0.04%
  - 冷却：离场后 2 个交易日；日线收盘出信号，下一交易日开盘成交

数据：币安主网公开日线（fapi），虚拟记账。
输出：data/binance_rsi2.json；状态：state_rsi2.json；日志 rsi2.log。
用法：python3 rsi2_paper.py [--once]
"""
import datetime
import json
import logging
import os
import sys
import time

import ccxt
from dotenv import load_dotenv

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, '.env'))
ROOT = os.path.dirname(BASE)
PROXY = os.environ.get('PROXY', '')
STATE = os.path.join(BASE, 'state_rsi2.json')
OUT = os.path.join(ROOT, 'data', 'binance_rsi2.json')
LOG = os.path.join(BASE, 'rsi2.log')

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('rsi2')

START = 100.0
LEV = 2.0
RISK = 0.5
MAX_POS = 5
FEE = 0.0004
RSI_LO = 10.0
RSI_HI = 90.0
SMA_N = 200
ATR_N = 14
STOP_ATR = 3.0
COOLDOWN_BARS = 2
LOOP_SEC = 300
MIN_BARS = SMA_N + 1
DAY_MS = 86400000

SYMBOLS = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
           'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
           'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']
CN_NAME = {'AMZN': '亚马逊', 'COIN': 'Coinbase', 'CRCL': 'Circle', 'EWJ': '日本ETF',
           'GOOGL': '谷歌', 'HOOD': 'Robinhood', 'INTC': '英特尔', 'META': 'Meta',
           'MSTR': '微策略', 'MU': '美光', 'NVDA': '英伟达', 'PAYP': 'PayPal',
           'PLTR': 'Palantir', 'QQQ': '纳指ETF', 'SAMSUNG': '三星', 'SKHYNIX': 'SK海力士',
           'SOXL': '半导体3倍多', 'SOXS': '半导体3倍空', 'SPY': '标普ETF',
           'TSLA': '特斯拉', 'XAG': '白银', 'XAU': '黄金', 'XPT': '铂金'}


def now_ts():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def make_ex():
    cfg = {'enableRateLimit': True, 'timeout': 30000,
           'options': {'defaultType': 'future', 'fetchMarkets': ['linear']}}
    if PROXY:
        cfg['proxies'] = {'http': PROXY, 'https': PROXY}
    ex = ccxt.binance(cfg)
    ex.session.headers['Connection'] = 'close'
    return ex


def load_state():
    if os.path.exists(STATE):
        try:
            st = json.load(open(STATE, encoding='utf-8'))
            for k, v in (('positions', {}), ('trades', []), ('last_exit', {}),
                         ('equity_curve', []), ('log', [])):
                st.setdefault(k, v)
            st.setdefault('start_cash', START); st.setdefault('realized', 0.0)
            return st
        except Exception as e:
            log.warning('state 损坏重建: %s', e)
    return {'start_cash': START, 'realized': 0.0, 'positions': {}, 'trades': [],
            'last_exit': {}, 'equity_curve': [], 'last_bar_ts': 0, 'log': [],
            'last_candidates': [], 'last_curve_bar': 0, 'paper_px': {},
            'created': now_ts()}


def save_state(st):
    tmp = STATE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def note(st, msg):
    log.info(msg)
    st['log'].append('%s · %s' % (now_ts(), msg))
    del st['log'][:-100]


# ---------------------------------------------------------------- 指标（与回测同口径）
def rsi2_list(c):
    n = len(c)
    out = [50.0] * n
    for i in range(2, n):
        gains = losses = 0.0
        for j in (i - 1, i):
            dlt = c[j] - c[j - 1]
            if dlt > 0:
                gains += dlt
            else:
                losses -= dlt
        out[i] = 100.0 if losses == 0 else 100.0 - 100.0 / (1 + (gains / 2) / (losses / 2))
    return out


def sma_list(x, n):
    out = [None] * len(x)
    s = 0.0
    for i in range(len(x)):
        s += x[i]
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def atr_list(h, l, c, n=ATR_N):
    n_c = len(c)
    tr = [0.0] * n_c
    for i in range(1, n_c):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    out = [0.0] * n_c
    if n_c <= n:
        return out
    s = sum(tr[1:n + 1])
    out[n] = s / n
    a = 1.0 / n
    for i in range(n + 1, n_c):
        out[i] = a * tr[i] + (1 - a) * out[i - 1]
    return out


def indicators(rows):
    h = [float(r[2]) for r in rows]
    l = [float(r[3]) for r in rows]
    c = [float(r[4]) for r in rows]
    return dict(rsi=rsi2_list(c), sma200=sma_list(c, SMA_N),
                atr=atr_list(h, l, c)), c


def entry_signal(ind, c, i):
    """返回 (side, score) 或 None；口径同 run_rsi2。"""
    if i < SMA_N or ind['sma200'][i] is None:
        return None
    r = ind['rsi'][i]
    m = ind['sma200'][i]
    if c[i] > m and r < RSI_LO:
        return 'long', 20 - r
    if c[i] < m and r > RSI_HI:
        return 'short', r - 80
    return None


def exit_signal(side, rsi):
    if side == 'long':
        return rsi > 60
    return rsi < 40


def close_pos(st, sym, px, why, bar_ts=None, live=False):
    p = st['positions'].pop(sym, None)
    if not p:
        return
    sign = 1 if p['side'] == 'long' else -1
    gross = (px / p['entry'] - 1) * sign * p['notional']
    fee = (p['entry'] + px) * p['qty'] * FEE
    net = gross - fee
    st['realized'] += net
    st['last_exit'][sym] = int(bar_ts or int(time.time() * 1000))
    st['trades'].append({
        'ts_in': p.get('ts_in', 0), 'ts_out': int(time.time() * 1000),
        'symbol': sym, 'name': sym, 'cn': CN_NAME.get(sym, ''),
        'strategy': 'RSI2', 'side': p['side'], 'entry': round(p['entry'], 6),
        'exit': round(px, 6), 'amt': round(p['qty'], 8), 'notional': round(p['notional'], 2),
        'pnl_usd': round(net, 4), 'pnl_pct': round((px / p['entry'] - 1) * 100 * sign, 2),
        'why': why})
    note(st, '平%s RSI2 %s @%.4f 盈亏 %+.2fU (%+.2f%%) ｜%s%s' % (
        '多' if p['side'] == 'long' else '空', sym, px, net,
        (px / p['entry'] - 1) * 100 * sign, why, '（盘中止损）' if live else ''))


def mark_equity(st, px_map):
    eq = st['start_cash'] + st['realized']
    for sym, p in st['positions'].items():
        px = px_map.get(sym, p['entry'])
        sign = 1 if p['side'] == 'long' else -1
        eq += (px / p['entry'] - 1) * sign * p['notional']
    return round(eq, 4)


def step(ex, st):
    now_ms = ex.milliseconds()
    closed_by = {}
    live_px = {}
    exec_px = {}
    ind_by = {}
    close_by = {}
    bar_ts_by = {}
    for sym in SYMBOLS:
        k = sym + '/USDT:USDT'
        try:
            rows = ex.fetch_ohlcv(k, '1d', limit=300)
        except Exception as e:
            log.warning('拉 %s 1d 失败: %s', sym, str(e)[:100])
            continue
        if not rows:
            continue
        live_px[sym] = float(rows[-1][4])
        closed = [r for r in rows if float(r[0]) + DAY_MS <= now_ms]
        if len(closed) < MIN_BARS:
            continue
        closed_by[sym] = closed
        # 下一交易日开盘成交：用正在形成的当日 K 线开盘价（与回测 next-open 一致）
        forming = [r for r in rows if float(r[0]) + DAY_MS > now_ms]
        if forming:
            exec_px[sym] = float(forming[-1][1])
            bar_ts_by[sym] = int(float(forming[-1][0]))
        else:
            exec_px[sym] = float(closed[-1][4])
            bar_ts_by[sym] = int(float(closed[-1][0]))
        ind, c = indicators(closed)
        ind_by[sym] = ind
        close_by[sym] = c

    # 1) 盘中止损：每轮用最新价检查 3×ATR 固定止损
    for sym in list(st['positions'].keys()):
        px = live_px.get(sym)
        if not px:
            continue
        p = st['positions'][sym]
        sl = p.get('sl')
        if not sl:
            continue
        if p['side'] == 'long' and px <= sl:
            close_pos(st, sym, px, '止损 3ATR %.2f%%' % ((p['entry'] - sl) / p['entry'] * 100),
                      bar_ts=bar_ts_by.get(sym, now_ms), live=True)
        elif p['side'] == 'short' and px >= sl:
            close_pos(st, sym, px, '止损 3ATR %.2f%%' % ((sl - p['entry']) / p['entry'] * 100),
                      bar_ts=bar_ts_by.get(sym, now_ms), live=True)

    # 2) 新日线收盘：RSI(2) 信号离场 / 开仓，按当日开盘价成交
    max_closed_ts = max((int(float(cl[-1][0])) for cl in closed_by.values()), default=0)
    if max_closed_ts > int(st.get('last_bar_ts') or 0) and closed_by:
        # 2a) 信号离场
        for sym in list(st['positions'].keys()):
            if sym not in ind_by or sym not in exec_px:
                continue
            p = st['positions'][sym]
            ind = ind_by[sym]
            i = len(close_by[sym]) - 1
            r = ind['rsi'][i]
            if exit_signal(p['side'], r):
                close_pos(st, sym, exec_px[sym], 'RSI 离场 %.1f' % r,
                          bar_ts=bar_ts_by.get(sym, now_ms))
        # 2b) 扫描入场候选
        cands = []
        for sym, closed in closed_by.items():
            if sym in st['positions']:
                continue
            ind = ind_by[sym]
            c = close_by[sym]
            i = len(c) - 1
            sig = entry_signal(ind, c, i)
            if not sig:
                continue
            side, score = sig
            le_bar = int(st['last_exit'].get(sym) or 0)
            # 冷却 2 个交易日（按执行 bar 时间差判断）
            if le_bar and bar_ts_by.get(sym, 0) - le_bar < COOLDOWN_BARS * DAY_MS:
                continue
            cands.append({
                'symbol': sym, 'side': side, 'score': round(score, 3),
                'rsi': round(ind['rsi'][i], 1),
                'sma200': round(ind['sma200'][i], 4),
                'close': round(c[i], 4), 'price': round(exec_px.get(sym, c[i]), 4),
                'atr': round(ind['atr'][i], 6)})
        cands.sort(key=lambda x: -x['score'])
        st['last_candidates'] = cands[:8]
        slots = MAX_POS - len(st['positions'])
        eq_now = mark_equity(st, live_px)
        for cand in cands:
            if slots <= 0:
                break
            sym = cand['symbol']
            if sym in st['positions']:
                continue
            px = exec_px.get(sym, live_px.get(sym))
            if not px:
                continue
            notional = eq_now * LEV * RISK / MAX_POS
            if notional < 1:
                continue
            atr = cand['atr']
            sl = px - STOP_ATR * atr if cand['side'] == 'long' else px + STOP_ATR * atr
            entry_fee = notional * FEE
            st['realized'] -= entry_fee
            st['positions'][sym] = {
                'side': cand['side'], 'entry': round(px, 6), 'notional': round(notional, 2),
                'qty': round(notional / px, 8), 'sl': round(sl, 6),
                'ts_in': int(time.time() * 1000), 'opened': now_ts(),
                'rsi': cand['rsi'], 'atr': round(atr, 6)}
            slots -= 1
            note(st, '开%s RSI2 %s @%.4f 名义~%.0fU RSI%.1f 止损%.4f(3ATR)' % (
                '多' if cand['side'] == 'long' else '空', sym, px, notional, cand['rsi'], sl))
        st['last_bar_ts'] = max_closed_ts

    eq = mark_equity(st, live_px)
    cur_bar = now_ms // (30 * 60 * 1000)
    if cur_bar != (st.get('last_curve_bar') or 0):
        st['equity_curve'].append({'ts': now_ms, 'equity': eq})
        st['equity_curve'] = st['equity_curve'][-2000:]
        st['last_curve_bar'] = cur_bar
    save_state(st)

    positions = []
    for sym, p in st['positions'].items():
        px = live_px.get(sym, p['entry'])
        sign = 1 if p['side'] == 'long' else -1
        positions.append({
            'symbol': sym, 'cn': CN_NAME.get(sym, ''), 'side': p['side'], 'strategy': 'RSI2',
            'entry': p['entry'], 'price': px, 'notional': p['notional'], 'qty': p['qty'],
            'sl': p['sl'], 'tp': None,
            'pnl': round((px / p['entry'] - 1) * sign * p['notional'], 4),
            'pnlPct': round((px / p['entry'] - 1) * 100 * sign, 2),
            'rsi': p.get('rsi'), 'atr': p.get('atr'), 'opened': p.get('opened'),
            'holdHours': round((now_ms - int(p.get('ts_in') or now_ms)) / 3600000, 2)})
    positions.sort(key=lambda x: -abs(x['pnl']))
    st['paper_px'] = live_px
    payload = {
        'generatedAt': now_ts(), 'mode': 'paper', 'paper': True,
        'strategy': '候选C · 日线RSI2均值回归（SMA200方向 + 3ATR止损）',
        'start': START, 'lev': LEV, 'equity': eq, 'realized': round(st['realized'], 4),
        'returnPct': round((eq / START - 1) * 100, 2), 'positions': positions,
        'trades': len(st['trades']), 'tradeList': st['trades'][-30:][::-1],
        'candidates': st.get('last_candidates') or [],
        'params': {'rsi_lo': RSI_LO, 'rsi_hi': RSI_HI, 'rsi_exit': 60, 'sma_n': SMA_N,
                   'stop_atr': STOP_ATR, 'cooldown_bars': COOLDOWN_BARS,
                   'max_pos': MAX_POS, 'lev': LEV, 'risk': RISK, 'fee': FEE,
                   'timeframe': '1d'},
        'symbols': len(SYMBOLS), 'log': st['log'][-30:][::-1],
        'equityCurve': st['equity_curve'][-200:], 'errors': [],
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    return payload


def main():
    ex = make_ex()
    markets = None
    for i in range(8):
        try:
            markets = ex.load_markets()
            break
        except Exception as e:
            log.warning('load_markets 失败第%d次: %s', i + 1, str(e)[:120])
            time.sleep(5 * (i + 1))
    if not markets:
        log.error('load_markets 失败，退出')
        return
    st = load_state()
    once = '--once' in sys.argv
    log.info('候选C RSI2 PAPER 观察启动：不占主账户，不真实下单；%d 标的', len(SYMBOLS))
    while True:
        try:
            ex.options['adjustForTimeDifference'] = True
            p = step(ex, st)
            log.info('RSI2 权益 %.2fU (%+.2f%%) 持仓 %d 笔 成交 %d 笔 候选 %d 个',
                     p['equity'], p['returnPct'], len(p['positions']), p['trades'], len(p['candidates']))
            if once:
                break
        except Exception as e:
            log.exception('本轮异常: %s', str(e)[:200])
            if once:
                break
        time.sleep(LOOP_SEC)


if __name__ == '__main__':
    main()
