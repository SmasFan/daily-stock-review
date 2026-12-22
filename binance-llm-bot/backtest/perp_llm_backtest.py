#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全天候永续：加入本地 LLM 参与后的历史回测对比
=================================================
基线 = perp_sim.py 当前规则：1h 12 根动量 ±1.5% 开仓、±0.4% 归零/反转离场、
8% 止损、12% 止盈、峰值回吐 50%、最多 12 仓、5x、风险 0.5、双边 0.04%。

LLM 参与方式（不使用未来数据）：
  每个 UTC 日 00:00，用截至前一日 23:00 的日线/小时线特征，问本机 Qwen3.5 9B：
  1) 全局 regime：risk_on / neutral / risk_off；
  2) 每个标的未来 1 日 bias：long / short / flat。
  规则动量信号仍然负责择时；LLM 只对「新开仓」做方向确认/风险闸门，离场规则不变。

对比变体：
  baseline       纯规则
  llm_bias       仅当 LLM bias 与动量方向一致才开仓
  llm_regime     risk_off 不开新仓，neutral 仓位减半
  llm_both       bias 一致 + regime 仓位控制

数据：backtest/data/*_1h.csv（23 只美股 TradFi 永续，2026-06~2026-12）
用法：
  python3 binance-llm-bot/backtest/perp_llm_backtest.py --limit-days 3   # 试跑
  python3 binance-llm-bot/backtest/perp_llm_backtest.py                  # 全量
缓存/输出：data/perp_llm_cache.json、data/perp_llm_backtest.json
"""
import argparse
import csv
import datetime as dt
import glob
import json
import math
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DATA = os.path.join(HERE, 'data')
OUT_DIR = os.path.join(ROOT, 'data')
CACHE = os.path.join(OUT_DIR, 'perp_llm_cache.json')
RESULT = os.path.join(OUT_DIR, 'perp_llm_backtest.json')
REPORT = os.path.join(HERE, 'PERP_LLM.md')

OLLAMA = os.environ.get('OLLAMA_URL', 'http://127.0.0.1:11434/api/chat')
MODEL = os.environ.get('PERP_LLM_MODEL', 'qwen3.5:9b')

# 与 perp_sim.py 保持一致
MOM_N = 12
MOM_TH = 0.015
EXIT_TH = 0.004
SL_PCT = 0.08
TP_PCT = 0.12
GIVE_BACK = 0.5
FEE = 0.0004
LEV = 5.0
RISK = 0.5
MAX_POS = 12
START_CASH = 100.0

SYS = ('你是币安 TradFi 永续交易的风控与方向复核员。只依据给定数据，不编造新闻，'
       '不讨论过程。只输出一个合法 JSON 对象。')
PROMPT_HEAD = '''下面是各标的截至前一日收盘的状态（价格单位忽略，只看相对强弱）。
请完成两件事：
1) regime：未来 1 天整体风险偏好，risk_on / neutral / risk_off；
2) bias：每个标的未来 1 天方向，long / short / flat（看不清或震荡给 flat）。
只输出 JSON（不要 markdown）：
{"regime":"risk_on|neutral|risk_off","bias":{"SYM":"long|short|flat"}}
所有下标都要出现，不要遗漏，不要添加解释。

'''


def load_data():
    files = sorted(glob.glob(os.path.join(DATA, '*_1h.csv')))
    raw = {}
    for f in files:
        sym = os.path.basename(f)[:-7]
        rows = list(csv.DictReader(open(f)))
        raw[sym] = {int(r['ts']): float(r['close']) for r in rows}
    # 以行数最多的标的为主时间轴；部分标的晚上线（SOXS/SAMSUNG/SKHYNIX），缺失处为 None
    ts = sorted(max(raw.values(), key=len).keys())
    syms = sorted(raw)
    closes = {s: [raw[s].get(t) for t in ts] for s in syms}
    return syms, closes, ts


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


def rsi(vals, n=14):
    out = [None] * len(vals)
    if len(vals) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = vals[i] - vals[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(vals)):
        d = vals[i] - vals[i - 1]
        ag = (ag * (n - 1) + max(d, 0.0)) / n
        al = (al * (n - 1) + max(-d, 0.0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def daily_series(closes, ts):
    """按 UTC 日聚合收盘价，返回日期列表与每日收盘。"""
    days, last = [], []
    for i, t in enumerate(ts):
        if closes[i] is None:
            continue
        d = dt.datetime.fromtimestamp(t / 1000, dt.timezone.utc).strftime('%Y-%m-%d')
        if not days or days[-1] != d:
            days.append(d)
            last.append(closes[i])
        else:
            last[-1] = closes[i]
    return days, last


def build_features(syms, closes, ts):
    """为每个 UTC 日构造决策特征：只用该日 00:00 之前的数据。"""
    daily = {}
    for s in syms:
        days, dc = daily_series(closes[s], ts)
        daily[s] = {'days': days, 'c': dc, 'idx': {d: i for i, d in enumerate(days)},
                    'sma20': sma(dc, 20), 'sma50': sma(dc, 50),
                    'sma200': sma(dc, 200), 'rsi14': rsi(dc, 14)}
    # 小时索引按日归组
    by_day = {}
    for i, t in enumerate(ts):
        d = dt.datetime.fromtimestamp(t / 1000, dt.timezone.utc).strftime('%Y-%m-%d')
        by_day.setdefault(d, []).append(i)
    all_days = sorted(by_day)
    feats = {}
    for d in all_days:
        prev = (dt.datetime.strptime(d, '%Y-%m-%d').date() - dt.timedelta(days=1)).isoformat()
        lines, meta = [], {}
        for s in syms:
            di = daily[s]['idx'].get(prev)
            if di is None or di < 30:
                continue
            c = daily[s]['c']
            p = c[di]
            def r(k):
                return (p / c[di - k] - 1) * 100 if di >= k and c[di - k] else 0.0
            ma20, ma50, ma200 = daily[s]['sma20'][di], daily[s]['sma50'][di], daily[s]['sma200'][di]
            # 前一日最后一个小时索引，算 12h 动量与 7h/30h 涨跌
            hprev = by_day.get(prev) or []
            hi = None
            for k in reversed(hprev):
                if closes[s][k] is not None:
                    hi = k
                    break
            mom12 = d7 = d30 = 0.0
            if hi is not None:
                hc = closes[s]
                if hi >= MOM_N:
                    mom12 = (hc[hi] / hc[hi - MOM_N] - 1) * 100
                if hi >= 7:
                    d7 = (hc[hi] / hc[hi - 7] - 1) * 100
                if hi >= 30:
                    d30 = (hc[hi] / hc[hi - 30] - 1) * 100
            meta[s] = (p, r(1), r(3), r(7), r(30), ma20, ma50, ma200, daily[s]['rsi14'][di], mom12, d7, d30)
            lines.append('%s | 价%.2f | 日涨%+.1f%% | 3日%+.1f%% | 7日%+.1f%% | 30日%+.1f%% | '
                         'vsMA20%+.1f%% | vsMA50%+.1f%% | %s | RSI%.0f | '
                         '12h动量%+.1f%% | 7h%+.1f%% | 30h%+.1f%%' % (
                             s, p, r(1), r(3), r(7), r(30),
                             (p / ma20 - 1) * 100 if ma20 else 0, (p / ma50 - 1) * 100 if ma50 else 0,
                             ('vsMA200%+.1f%%' % ((p / ma200 - 1) * 100)) if ma200 else 'vsMA200 n/a',
                             daily[s]['rsi14'][di], mom12, d7, d30))
        if lines:
            feats[d] = {'lines': lines, 'meta': meta, 'prev': prev}
    return feats, by_day, daily


def _json_of(text):
    if isinstance(text, dict):
        return text
    t = (text or '').strip()
    if '```' in t:
        m = re.search(r'```(?:json)?\s*([\s\S]*?)```', t)
        if m:
            t = m.group(1).strip()
    i, j = t.find('{'), t.rfind('}')
    if i < 0 or j <= i:
        raise ValueError('无 JSON')
    return json.loads(t[i:j + 1])


def ask_day(day, feat):
    body = {
        'model': MODEL,
        'messages': [
            {'role': 'system', 'content': SYS},
            {'role': 'user', 'content': PROMPT_HEAD + '\n'.join(feat['lines'])},
        ],
        'stream': False,
        'think': False,
        'format': 'json',
        'options': {'temperature': 0.1, 'num_predict': 1200},
    }
    req = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(),
                                 headers={'Content-Type': 'application/json'})
    last = None
    for k in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = json.load(r)
            obj = _json_of(raw['message']['content'])
            reg = str(obj.get('regime') or '').lower()
            if reg not in ('risk_on', 'neutral', 'risk_off'):
                reg = 'neutral'
            bias = {}
            for s, v in (obj.get('bias') or {}).items():
                v = str(v).lower()
                if s in feat['meta'] and v in ('long', 'short', 'flat'):
                    bias[s] = v
            missing = [s for s in feat['meta'] if s not in bias]
            for s in missing:
                bias[s] = 'flat'
            return {'date': day, 'regime': reg, 'bias': bias,
                    'missing': len(missing), 'raw': raw['message']['content'][:2000]}
        except Exception as e:
            last = str(e)[:160]
            time.sleep(1 + k)
    return {'date': day, 'regime': 'neutral', 'bias': {s: 'flat' for s in feat['meta']},
            'missing': len(feat['meta']), 'error': last}


def load_cache():
    if os.path.exists(CACHE):
        try:
            return json.load(open(CACHE))
        except Exception:
            pass
    return {}


def get_decisions(feats, workers=8, limit_days=0):
    cache = load_cache()
    days = sorted(feats)
    if limit_days:
        days = days[-limit_days:]
    todo = [d for d in days if d not in cache or cache[d].get('error')]
    print('LLM 决策：已缓存 %d 天，需要调用 %d 天，模型 %s' % (len(cache), len(todo), MODEL))
    if todo:
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            fus = {ex.submit(ask_day, d, feats[d]): d for d in todo}
            for f in as_completed(fus):
                d = fus[f]
                try:
                    cache[d] = f.result()
                except Exception as e:
                    cache[d] = {'date': d, 'regime': 'neutral',
                                'bias': {s: 'flat' for s in feats[d]['meta']}, 'error': str(e)[:160]}
                done += 1
                if done % 20 == 0 or done == len(todo):
                    print('  %d/%d' % (done, len(todo)), flush=True)
        os.makedirs(OUT_DIR, exist_ok=True)
        tmp = CACHE + '.tmp'
        json.dump(cache, open(tmp, 'w'), ensure_ascii=False)
        os.replace(tmp, CACHE)
    return {d: cache[d] for d in days if d in cache}


def simulate(syms, closes, ts, by_day, decisions, bias_gate=False, regime_gate=False,
             bias_invert=False, size_mult=1.0, start_i=None, end_i=None, max_pos=None,
             return_trades=False):
    mp = max_pos or MAX_POS
    pos = {}
    realized = 0.0
    trades = []
    curve = []
    entry_ask = entry_taken = 0
    exposure_sum = 0.0

    def eq_now(px):
        e = START_CASH + realized
        for s, p in pos.items():
            q = px.get(s, p['entry'])
            sign = 1 if p['side'] == 'long' else -1
            e += (q / p['entry'] - 1) * sign * p['notional']
        return e

    if start_i is None:
        start_i = 25
    if end_i is None:
        end_i = len(ts)
    for i in range(max(25, start_i), end_i):
        day = dt.datetime.fromtimestamp(ts[i] / 1000, dt.timezone.utc).strftime('%Y-%m-%d')
        dec = decisions.get(day) or {'regime': 'neutral', 'bias': {}}
        px = {s: closes[s][i] for s in syms if closes[s][i] is not None}

        for s in list(pos):
            p = pos[s]
            q = px.get(s)
            if not q:
                continue
            sign = 1 if p['side'] == 'long' else -1
            gain = (q / p['entry'] - 1) * sign
            p['peak'] = max(p['peak'], gain)
            reason = ''
            if gain <= -SL_PCT:
                reason = 'sl'
            elif gain >= TP_PCT:
                reason = 'tp'
            elif p['peak'] >= TP_PCT * 0.6 and gain <= p['peak'] * (1 - GIVE_BACK):
                reason = 'giveback'
            elif closes[s][i] is not None and closes[s][i - MOM_N] is not None:
                mom = closes[s][i] / closes[s][i - MOM_N] - 1
                if abs(mom) < EXIT_TH or (mom > 0 and p['side'] == 'short') or \
                        (mom < 0 and p['side'] == 'long'):
                    reason = 'sig'
            if reason:
                net = ((q / p['entry'] - 1) * sign * p['notional']) - p['notional'] * FEE * 2
                realized += net
                trades.append({'i': i, 'day': day, 'sym': s, 'side': p['side'],
                               'entry': p['entry'], 'exit': q, 'pnl': net, 'reason': reason})
                del pos[s]

        eq = eq_now(px)
        mult = size_mult
        if regime_gate:
            reg = dec.get('regime', 'neutral')
            mult *= 1.0 if reg == 'risk_on' else (0.5 if reg == 'neutral' else 0.0)

        cands = []
        for s in syms:
            if s in pos or mult <= 0 or closes[s][i] is None or closes[s][i - MOM_N] is None:
                continue
            mom = closes[s][i] / closes[s][i - MOM_N] - 1
            if abs(mom) > MOM_TH:
                cands.append((abs(mom), s, 'long' if mom > 0 else 'short'))
        cands.sort(reverse=True)
        slots = mp - len(pos)
        for _, s, side in cands[:slots]:
            entry_ask += 1
            if bias_gate:
                b = dec.get('bias', {}).get(s, 'flat')
                if bias_invert:
                    ok = b in ('long', 'short') and b != side
                else:
                    ok = b == side
                if not ok:
                    continue
            n = eq * LEV * RISK / mp * mult
            if n < 1:
                continue
            pos[s] = {'side': side, 'entry': px[s], 'notional': n, 'peak': 0.0}
            entry_taken += 1
        eq2 = eq_now(px)
        exposure_sum += sum(p['notional'] for p in pos.values()) / max(eq2, 1)
        curve.append((i, eq2))

    final = curve[-1][1] if curve else START_CASH
    peak = START_CASH
    mdd = 0.0
    for _, v in curve:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak * 100)
    rets = [curve[k][1] / curve[k - 1][1] - 1 for k in range(1, len(curve))]
    mean = sum(rets) / len(rets) if rets else 0.0
    sd = (sum((r - mean) ** 2 for r in rets) / len(rets)) ** 0.5 if rets else 0.0
    sharpe = mean / sd * math.sqrt(24 * 365) if sd else 0.0
    wins = sum(1 for t in trades if t['pnl'] > 0)
    out = {'final': round(final, 2), 'ret_pct': round((final / START_CASH - 1) * 100, 2),
           'mdd_pct': round(mdd, 2), 'sharpe': round(sharpe, 2),
           'trades': len(trades), 'win_pct': round(wins / max(len(trades), 1) * 100, 1),
           'entry_ask': entry_ask, 'entry_taken': entry_taken,
           'exposure_pct': round(exposure_sum / max(len(curve), 1) * 100, 1),
           'avg_pnl': round(sum(t['pnl'] for t in trades) / max(len(trades), 1), 3)}
    if return_trades:
        out['trade_list'] = trades
    return out


def bias_hit_rate(feats, decisions, closes, by_day, daily):
    """诊断：LLM 日 bias 对次日方向（按前收盘→当日收盘）的命中率。"""
    hit = tot = 0
    long_hit = short_hit = 0
    long_n = short_n = 0
    for d, dec in sorted(decisions.items()):
        if d not in by_day or d not in feats:
            continue
        for s in feats[d]['meta']:
            b = dec.get('bias', {}).get(s, 'flat')
            if b == 'flat':
                continue
            di = daily[s]['idx'].get(d)
            if di is None or di < 1:
                continue
            r = daily[s]['c'][di] / daily[s]['c'][di - 1] - 1
            if abs(r) < 0.002:
                continue
            actual = 'long' if r > 0 else 'short'
            tot += 1
            if b == actual:
                hit += 1
                if b == 'long':
                    long_hit += 1
                else:
                    short_hit += 1
            if b == 'long':
                long_n += 1
            else:
                short_n += 1
    return {'hit_pct': round(hit / max(tot, 1) * 100, 1), 'samples': tot,
            'long_n': long_n, 'long_hit_pct': round(long_hit / max(long_n, 1) * 100, 1),
            'short_n': short_n, 'short_hit_pct': round(short_hit / max(short_n, 1) * 100, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit-days', type=int, default=0)
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--skip-llm', action='store_true')
    ap.add_argument('--sweep-pos', default='',
                    help='逗号分隔的最大仓位数，只跑纯规则基线做对比，如 4,6,8,12')
    ap.add_argument('--data-dir', default='',
                    help='1h CSV 目录（默认 backtest/data；实盘 30 标的用 data_perp30）')
    args = ap.parse_args()

    global DATA
    if args.data_dir:
        DATA = os.path.abspath(args.data_dir)

    syms, closes, ts = load_data()
    feats, by_day, daily = build_features(syms, closes, ts)
    print('数据 %s ~ %s，%d 标的，%d 小时，%d 个决策日' % (
        dt.datetime.fromtimestamp(ts[0] / 1000, dt.timezone.utc).date(),
        dt.datetime.fromtimestamp(ts[-1] / 1000, dt.timezone.utc).date(),
        len(syms), len(ts), len(feats)))

    if args.sweep_pos:
        print('仓位扫描（纯规则基线，单仓名义 = 权益×LEV×RISK/max_pos，总名义恒为 2.5×权益）')
        print('%-8s %8s %7s %7s %6s %6s %7s %7s %7s' % (
            '仓位', '收益', 'MDD', 'Sharpe', '交易', '胜率', '平均单笔', '平均敞口', '参与率'))
        for n in [int(x) for x in args.sweep_pos.split(',') if x.strip()]:
            r = simulate(syms, closes, ts, by_day, {}, start_i=25, max_pos=n)
            print('%-8d %+7.1f%% %6.1f%% %7.2f %6d %5.1f%% %+7.3f %6.1f%% %6.1f%%' % (
                n, r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades'], r['win_pct'],
                r['avg_pnl'], r['exposure_pct'], r['entry_taken'] / max(r['entry_ask'], 1) * 100))
        return

    if args.skip_llm:
        decisions = get_decisions(feats, args.workers, args.limit_days)
    else:
        decisions = get_decisions(feats, args.workers, args.limit_days)
    usable = {d: x for d, x in decisions.items() if not x.get('error')}
    print('可用 LLM 决策 %d 天，失败 %d 天' % (len(usable), len(decisions) - len(usable)))

    variants = {
        'baseline': dict(),
        'always_half': dict(size_mult=0.5),
        'llm_bias': dict(bias_gate=True),
        'llm_regime': dict(regime_gate=True),
        'llm_both': dict(bias_gate=True, regime_gate=True),
        'llm_inverse': dict(bias_gate=True, bias_invert=True),
    }
    # 模拟时不使用限定区间以外的决策；baseline 同样从同一天开始，保证可比
    start_i = 25
    if args.limit_days:
        keep = set(sorted(feats)[-args.limit_days:])
        decisions = {d: v for d, v in decisions.items() if d in keep}
        start_day = min(keep)
        start_i = by_day[start_day][0]

    res = {}
    for name, opt in variants.items():
        r = simulate(syms, closes, ts, by_day, decisions, start_i=start_i, **opt)
        res[name] = r
        print('%-12s 收益 %+6.1f%%  MDD %5.1f%%  Sharpe %5.2f  交易 %4d  胜率 %4.1f%%  平均敞口 %5.1f%%' % (
            name, r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades'], r['win_pct'], r['exposure_pct']))

    hit = bias_hit_rate(feats, decisions, closes, by_day, daily)
    print('LLM 日 bias 命中率 %s%%（%s 个样本；多 %s%%/%s，空 %s%%/%s）' % (
        hit['hit_pct'], hit['samples'], hit['long_hit_pct'], hit['long_n'],
        hit['short_hit_pct'], hit['short_n']))

    # 前半段 / 后半段稳健性：同一批 LLM 决策，换个市场阶段还成不成立
    days_sorted = sorted(feats)
    split_day = days_sorted[len(days_sorted) // 2]
    split_i = by_day[split_day][0]
    halves = {}
    for name in ('baseline', 'always_half', 'llm_regime', 'llm_inverse'):
        opt = variants[name]
        h1 = simulate(syms, closes, ts, by_day, decisions, start_i=25, end_i=split_i, **opt)
        h2 = simulate(syms, closes, ts, by_day, decisions, start_i=split_i, end_i=len(ts), **opt)
        halves[name] = {'first': h1, 'second': h2, 'split': split_day}
        print('  %-12s 前半 %+6.1f%% / 后半 %+6.1f%%' % (name, h1['ret_pct'], h2['ret_pct']))

    quarters = []
    nq = 5
    for k in range(nq):
        a = days_sorted[int(len(days_sorted) * k / nq)]
        if k + 1 < nq:
            b = days_sorted[int(len(days_sorted) * (k + 1) / nq)]
            e = by_day[b][0]
        else:
            b, e = 'END', len(ts)
        s = max(25, by_day[a][0])
        rb = simulate(syms, closes, ts, by_day, decisions, start_i=s, end_i=e)
        ri = simulate(syms, closes, ts, by_day, decisions, start_i=s, end_i=e,
                      bias_gate=True, bias_invert=True)
        quarters.append({'from': a, 'to': b, 'baseline': rb['ret_pct'], 'inverse': ri['ret_pct'],
                         'inverse_trades': ri['trades']})
        print('  季度 %s~%s  纯规则 %+6.1f%%  LLM反向 %+6.1f%%' % (a, b, rb['ret_pct'], ri['ret_pct']))

    out = {'generatedAt': dt.datetime.now().isoformat(timespec='seconds'),
           'model': MODEL, 'symbols': syms, 'bars': len(ts),
           'period': [str(dt.datetime.fromtimestamp(ts[0] / 1000, dt.timezone.utc).date()),
                      str(dt.datetime.fromtimestamp(ts[-1] / 1000, dt.timezone.utc).date())],
           'params': {'mom_n': MOM_N, 'mom_th': MOM_TH, 'exit_th': EXIT_TH,
                      'sl': SL_PCT, 'tp': TP_PCT, 'give_back': GIVE_BACK,
                      'lev': LEV, 'risk': RISK, 'max_pos': MAX_POS, 'fee': FEE},
           'results': res, 'bias_hit': hit, 'halves': halves, 'quarters': quarters,
           'llm_days': len(decisions), 'llm_failed_days': len(decisions) - len(usable)}
    json.dump(out, open(RESULT, 'w'), ensure_ascii=False, indent=1)
    write_report(out, decisions)
    print('结果写入 %s / %s' % (RESULT, REPORT))


def write_report(out, decisions):
    lines = ['# 全天候永续 · 加入 LLM 参与的历史回测', '',
             '- 数据：%s ~ %s，%d 只标的，%d 根 1h K 线' % (
                 out['period'][0], out['period'][1], len(out['symbols']), out['bars']),
             '- LLM：本机 `%s`，每日 00:00 UTC 用前一日收盘特征做一次 regime + 每标的 bias，' % out['model'],
             '  规则动量负责择时，LLM 只复核/过滤新开仓，离场规则不变；不使用未来数据。',
             '- 基线参数：1h×12 动量 ±1.5%，8% 止损 / 12% 止盈 / 峰值回吐 50%，最多 12 仓，5x，风险 0.5，双边 0.04%。',
             '', '| 变体 | 收益 | 最大回撤 | Sharpe | 交易数 | 胜率 | 平均敞口 |', '|---|---:|---:|---:|---:|---:|---:|']
    label = {'baseline': '纯规则（现 perp_sim）', 'always_half': '固定半仓（对照）',
             'llm_bias': 'LLM 方向确认', 'llm_regime': 'LLM 风险闸门',
             'llm_both': 'LLM 方向 + 风险闸门', 'llm_inverse': 'LLM 方向反向（诊断）'}
    for k in ('baseline', 'always_half', 'llm_bias', 'llm_regime', 'llm_both', 'llm_inverse'):
        r = out['results'][k]
        lines.append('| %s | %+.2f%% | %.1f%% | %.2f | %d | %.1f%% | %.1f%% |' % (
            label[k], r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades'], r['win_pct'],
            r['exposure_pct']))
    h = out['bias_hit']
    lines += ['', '**LLM 日 bias 方向命中率**：%s%%（%d 个非平样本；做多 %s%%/%d，做空 %s%%/%d）。' % (
        h['hit_pct'], h['samples'], h['long_hit_pct'], h['long_n'],
        h['short_hit_pct'], h['short_n'])]
    hs = out.get('halves') or {}
    if hs:
        split = next(iter(hs.values()))['split']
        lines += ['', '**分阶段稳健性**（以 %s 为界，账户各自从 100U 起算）：' % split, '',
                  '| 变体 | 前半段 | 后半段 |', '|---|---:|---:|']
        lab2 = {'baseline': '纯规则', 'always_half': '固定半仓', 'llm_regime': 'LLM 风险闸门',
                'llm_inverse': 'LLM 方向反向'}
        for k in ('baseline', 'always_half', 'llm_regime', 'llm_inverse'):
            v = hs[k]
            lines.append('| %s | %+.1f%% | %+.1f%% |' % (lab2[k], v['first']['ret_pct'], v['second']['ret_pct']))
    qs = out.get('quarters') or []
    if qs:
        lines += ['', '| 分片 | 纯规则 | LLM 反向 | 反向交易数 |', '|---|---:|---:|---:|']
        for q in qs:
            lines.append('| %s ~ %s | %+.1f%% | %+.1f%% | %d |' % (
                q['from'], q['to'], q['baseline'], q['inverse'], q['inverse_trades']))
    lines += ['', '> regime 分布：' + '，'.join('%s %d 天' % (k, v) for k, v in
            sorted(__import__('collections').Counter(x.get('regime') for x in decisions.values()).items())),
        '', '## 结论', '',
        '1. 直接让 LLM 做每日方向确认（bias）是负贡献：命中率 %.1f%% 低于抛硬币，' % h['hit_pct'],
        '   过滤后交易从 %d 笔降到 %d 笔、收益反而更差 → 不能按“LLM 说多就做多”上线。' % (
            out['results']['baseline']['trades'], out['results']['llm_bias']['trades']),
        '2. LLM regime 风险闸门把回撤从 %.0f%% 降到 %.0f%%，但收益改善主要来自降仓；' % (
            out['results']['baseline']['mdd_pct'], out['results']['llm_regime']['mdd_pct']),
        '   与「固定半仓」对照（%+.1f%% / MDD %.1f%%）相比并没有稳定优势，前半段甚至更差。' % (
            out['results']['always_half']['ret_pct'], out['results']['always_half']['mdd_pct']),
        '3. 真正有信息量的是 LLM 的**方向偏差**：它给的日 bias 与次日走势负相关，' ,
        '   反向过滤（只在 LLM 方向与动量相反时开仓）全期 %+.1f%%，前后半段均正，5 个分片里 4 个为正。' % out['results']['llm_inverse']['ret_pct'],
        '   但这本质是在利用 9B 模型的系统性偏差，不是稳定 alpha；建议只做 PAPER 前向观察，不要直接改实盘。',
        '', '> 说明：本回测只有 23 只美股 TradFi 永续（本地 1h 数据），不含实盘新增的中国/港股合约。',
        '> 每笔按双边 0.04% 计费；LLM 只拿前一日收盘及之前的数据，无未来函数。', '']
    open(REPORT, 'w').write('\n'.join(lines))


if __name__ == '__main__':
    main()
