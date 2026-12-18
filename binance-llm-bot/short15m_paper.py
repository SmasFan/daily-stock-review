#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""15m 短线独立观察策略（PAPER，不占主账户 100U，不真实下单）。

规则（回测选出的较优版本，独立观察用，不是收益保证）：
  - 15m K 线：MACD(12,26,9) + KDJ(9,3,3) 判趋势
    * 多头状态：DIF > DEA 且 K > D（J < 85）；空头状态：DIF < DEA 且 K < D（J > 15）
  - AI 过滤层（回测用可复现代理，8 项检查 ≥7 项 = 0.875）：
    趋势(EMA50) / MACD 柱方向与扩张 / KDJ 方向 / 量能 > 20均量 / ATR 波动区间
  - 开仓：状态成立 + AI 通过 + 标的在冷却外；按评分排序，最多 5 个持仓
  - 离场：只靠固定止损 1.5% / 固定止盈 3.0%（不做信号翻转离场；平仓后冷却 24h=96根）
  - 虚拟资金 100U，5x，单笔名义 = 权益 × 5 × 0.5 / 5，双边手续费各 0.04%

输出：data/binance_short15m.json；状态：state_short15m.json；日志 stdout（systemd 追加 short15m.log）。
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
STATE = os.path.join(BASE, 'state_short15m.json')
OUT = os.path.join(ROOT, 'data', 'binance_short15m.json')

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('short15m')

START = 100.0
LEV = 5.0
RISK = 0.5
MAX_POS = 5
FEE = 0.0004
AI_TH = 0.875
SL_PCT = 0.015
TP_PCT = 0.03
COOLDOWN_MS = 96 * 15 * 60 * 1000     # 24h（96 根 15m）
LOOP_SEC = 60
MIN_BARS = 210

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
            for k, v in (('positions', {}), ('trades', []), ('cooldowns', {}), ('equity_curve', []), ('log', [])):
                st.setdefault(k, v)
            st.setdefault('start_cash', START); st.setdefault('realized', 0.0)
            return st
        except Exception as e:
            log.warning('state 损坏重建: %s', e)
    return {'start_cash': START, 'realized': 0.0, 'positions': {}, 'trades': [],
            'cooldowns': {}, 'equity_curve': [], 'last_bar_ts': 0, 'log': [],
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


def ema_list(x, n):
    a = 2.0 / (n + 1)
    out = [x[0]]
    for i in range(1, len(x)):
        out.append(a * x[i] + (1 - a) * out[-1])
    return out


def rma_list(x, n):
    out = [0.0] * len(x)
    if len(x) <= n:
        return out
    s = sum(x[1:n + 1])
    out[n] = s / n
    a = 1.0 / n
    for i in range(n + 1, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def indicators(o, h, l, c, v):
    n = len(c)
    e12, e26 = ema_list(c, 12), ema_list(c, 26)
    dif = [e12[i] - e26[i] for i in range(n)]
    dea = ema_list(dif, 9)
    hist = [(dif[i] - dea[i]) * 2 for i in range(n)]
    k = [50.0] * n; dd = [50.0] * n; j = [50.0] * n
    for i in range(n):
        lo = min(l[max(0, i - 8):i + 1]); hi = max(h[max(0, i - 8):i + 1])
        rsv = (c[i] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        if i:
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
        vma[i] = s / min(i + 1, 20)
    return dict(dif=dif, dea=dea, hist=hist, k=k, d=dd, j=j, atr=atr,
                atr_pct=[atr[i] / c[i] if c[i] else 0 for i in range(n)], e50=e50, vma=vma)


def ai_score(ind, c, v, i, side):
    if i < 1:
        return 0.0
    if side == 'long':
        checks = [c[i] > ind['e50'][i], ind['hist'][i] > 0, ind['hist'][i] > ind['hist'][i - 1],
                  ind['dif'][i] > ind['dea'][i], ind['k'][i] > ind['d'][i], v[i] > ind['vma'][i],
                  15 <= ind['j'][i] <= 85, 0.0005 <= ind['atr_pct'][i] <= 0.012]
    else:
        checks = [c[i] < ind['e50'][i], ind['hist'][i] < 0, ind['hist'][i] < ind['hist'][i - 1],
                  ind['dif'][i] < ind['dea'][i], ind['k'][i] < ind['d'][i], v[i] > ind['vma'][i],
                  15 <= ind['j'][i] <= 85, 0.0005 <= ind['atr_pct'][i] <= 0.012]
    return sum(1 for x in checks if x) / len(checks)


def close_pos(st, sym, px, why):
    p = st['positions'].pop(sym, None)
    if not p:
        return
    sign = 1 if p['side'] == 'long' else -1
    gross = (px / p['entry'] - 1) * sign * p['notional']
    fee = (p['entry'] + px) * p['qty'] * FEE
    net = gross - fee
    st['realized'] += net
    st['trades'].append({
        'ts_in': p.get('ts_in', 0), 'ts_out': int(time.time() * 1000),
        'symbol': sym, 'name': sym, 'cn': CN_NAME.get(sym, ''),
        'strategy': '15m', 'side': p['side'], 'entry': round(p['entry'], 6),
        'exit': round(px, 6), 'amt': round(p['qty'], 8), 'notional': round(p['notional'], 2),
        'pnl_usd': round(net, 4), 'pnl_pct': round((px / p['entry'] - 1) * 100 * sign, 2),
        'why': why})
    st['cooldowns'][sym] = int(time.time() * 1000)
    note(st, '平%s 15m %s @%.4f 盈亏 %+.2fU (%+.2f%%) ｜%s' % (
        '多' if p['side'] == 'long' else '空', sym, px, net,
        (px / p['entry'] - 1) * 100 * sign, why))


def mark_equity(st, px_map):
    eq = st['start_cash'] + st['realized']
    for sym, p in st['positions'].items():
        px = px_map.get(sym, p['entry'])
        sign = 1 if p['side'] == 'long' else -1
        eq += (px / p['entry'] - 1) * sign * p['notional']
    return round(eq, 4)


def step(ex, st, markets):
    now_ms = ex.milliseconds()
    rows_by = {}
    live_px = {}
    ind_by = {}
    closed_by = {}
    for sym in SYMBOLS:
        k = sym + '/USDT:USDT'
        if k not in markets:
            continue
        try:
            rows = ex.fetch_ohlcv(k, '15m', limit=300)
        except Exception as e:
            log.warning('拉 %s 15m 失败: %s', sym, str(e)[:100])
            continue
        if not rows:
            continue
        live_px[sym] = float(rows[-1][4])
        closed = [r for r in rows if r[0] + 15 * 60 * 1000 <= now_ms]
        if len(closed) < MIN_BARS:
            continue
        closed_by[sym] = closed
        o = [float(r[1]) for r in closed]; h = [float(r[2]) for r in closed]
        l = [float(r[3]) for r in closed]; c = [float(r[4]) for r in closed]
        v = [float(r[5]) for r in closed]
        ind_by[sym] = (indicators(o, h, l, c, v), c, v)

    # 1) 先检查已有持仓的止损/止盈（每个循环 60s 都查）
    for sym in list(st['positions'].keys()):
        px = live_px.get(sym)
        if not px:
            continue
        p = st['positions'][sym]
        if p['side'] == 'long':
            if px <= p['sl']:
                close_pos(st, sym, px, '止损 %.1f%%' % (SL_PCT * 100)); continue
            if px >= p['tp']:
                close_pos(st, sym, px, '止盈 %.1f%%' % (TP_PCT * 100)); continue
        else:
            if px >= p['sl']:
                close_pos(st, sym, px, '止损 %.1f%%' % (SL_PCT * 100)); continue
            if px <= p['tp']:
                close_pos(st, sym, px, '止盈 %.1f%%' % (TP_PCT * 100)); continue

    # 2) 15m 新收盘 bar 才做开仓决策
    max_ts = max((closed[-1][0] for closed in closed_by.values()), default=0)
    if max_ts > int(st.get('last_bar_ts') or 0) and closed_by:
        cands = []
        for sym, closed in closed_by.items():
            if sym in st['positions']:
                continue
            last_exit = int(st['cooldowns'].get(sym) or 0)
            if last_exit and now_ms - last_exit < COOLDOWN_MS:
                continue
            ind, c, v = ind_by[sym]
            i = len(c) - 1
            long_state = ind['dif'][i] > ind['dea'][i] and ind['k'][i] > ind['d'][i]
            short_state = ind['dif'][i] < ind['dea'][i] and ind['k'][i] < ind['d'][i]
            side = 'long' if long_state else ('short' if short_state else None)
            if not side:
                continue
            if side == 'long' and ind['j'][i] >= 85:
                continue
            if side == 'short' and ind['j'][i] <= 15:
                continue
            sc = ai_score(ind, c, v, i, side)
            if sc < AI_TH:
                continue
            tech = abs(ind['hist'][i]) / max(c[i], 1e-9) * 100 + abs(ind['k'][i] - ind['d'][i]) / 100
            cands.append({'symbol': sym, 'side': side, 'ai': round(sc, 3), 'score': round(sc * 10 + tech, 4),
                          'price': round(live_px.get(sym, c[i]), 6), 'j': round(ind['j'][i], 1),
                          'k': round(ind['k'][i], 1), 'd': round(ind['d'][i], 1)})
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
            px = live_px.get(sym)
            if not px:
                continue
            notional = eq_now * LEV * RISK / MAX_POS
            if notional < 1:
                continue
            entry_fee = notional * FEE
            st['realized'] -= entry_fee
            st['positions'][sym] = {
                'side': cand['side'], 'entry': round(px, 6), 'notional': round(notional, 2),
                'qty': round(notional / px, 8),
                'sl': round(px * (1 - SL_PCT) if cand['side'] == 'long' else px * (1 + SL_PCT), 6),
                'tp': round(px * (1 + TP_PCT) if cand['side'] == 'long' else px * (1 - TP_PCT), 6),
                'ts_in': int(time.time() * 1000), 'opened': now_ts(), 'ai': cand['ai']}
            slots -= 1
            note(st, '开%s 15m %s @%.4f 名义~%.0fU AI%.3f 止损%.1f%% 止盈%.1f%%' % (
                '多' if cand['side'] == 'long' else '空', sym, px, notional, cand['ai'],
                SL_PCT * 100, TP_PCT * 100))
        st['last_bar_ts'] = max_ts

    eq = mark_equity(st, live_px)
    # 每 5 分钟/每次决策记录净值点，避免文件膨胀
    cur_bar = max_ts // (5 * 60 * 1000)
    last_bar = (st.get('last_curve_bar') or 0)
    if cur_bar != last_bar:
        st['equity_curve'].append({'ts': now_ms, 'equity': eq})
        st['equity_curve'] = st['equity_curve'][-2000:]
        st['last_curve_bar'] = cur_bar
    save_state(st)

    # 3) 写给前端/页面
    positions = []
    for sym, p in st['positions'].items():
        px = live_px.get(sym, p['entry'])
        sign = 1 if p['side'] == 'long' else -1
        positions.append({
            'symbol': sym, 'cn': CN_NAME.get(sym, ''), 'side': p['side'], 'strategy': '15m',
            'entry': p['entry'], 'price': px, 'notional': p['notional'], 'qty': p['qty'],
            'sl': p['sl'], 'tp': p['tp'],
            'pnl': round((px / p['entry'] - 1) * sign * p['notional'], 4),
            'pnlPct': round((px / p['entry'] - 1) * 100 * sign, 2),
            'ai': p.get('ai'), 'opened': p.get('opened'),
            'holdHours': round((now_ms - int(p.get('ts_in') or now_ms)) / 3600000, 2)})
    positions.sort(key=lambda x: -abs(x['pnl']))
    st['paper_px'] = live_px
    payload = {
        'generatedAt': now_ts(), 'mode': 'paper', 'paper': True, 'strategy': '15m短线 · MACD+KDJ+AI代理',
        'start': START, 'lev': LEV, 'equity': eq, 'realized': round(st['realized'], 4),
        'returnPct': round((eq / START - 1) * 100, 2), 'positions': positions,
        'trades': len(st['trades']), 'tradeList': st['trades'][-30:][::-1],
        'candidates': st.get('last_candidates') or [],
        'params': {'ai_th': AI_TH, 'sl': SL_PCT, 'tp': TP_PCT, 'cooldown_h': 24,
                   'max_pos': MAX_POS, 'lev': LEV, 'risk': RISK, 'fee': FEE, 'timeframe': '15m'},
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
    for i in range(8):
        try:
            markets = ex.load_markets()
            break
        except Exception as e:
            log.warning('load_markets 失败第%d次: %s', i + 1, str(e)[:120])
            time.sleep(5 * (i + 1))
            markets = None
    if not markets:
        log.error('load_markets 失败，退出')
        return
    st = load_state()
    log.info('15m 短线独立观察启动：PAPER，不占主账户，不真实下单；%d 标的', len(SYMBOLS))
    while True:
        try:
            ex.options['adjustForTimeDifference'] = True
            p = step(ex, st, markets)
            log.info('15m观察 权益 %.2fU (%+.2f%%) 持仓 %d 笔 成交 %d 笔 候选 %d 个',
                     p['equity'], p['returnPct'], len(p['positions']), p['trades'], len(p['candidates']))
        except Exception as e:
            log.exception('本轮异常: %s', str(e)[:200])
        time.sleep(LOOP_SEC)


if __name__ == '__main__':
    main()
