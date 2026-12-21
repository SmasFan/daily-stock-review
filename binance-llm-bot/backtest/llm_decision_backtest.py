#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LLM 驱动回测（最近 3 个月真实币安 TradFi 永续行情，Mac 调模型，VPS 只供数据）。

- 数据：从 VPS 取回的 23 只币安 TradFi 永续 1d K 线（backtest/data_binance）
- 模型：本机 Magpie 的 CommandCode 路由组（auto/deepseek-v4-pro 等）
- 每 3 个自然交易日收盘后调用一次模型，模型输出下一交易日开盘的目标组合（多/空/权重）
- 费用：双边各 0.04%；按日收盘盯市；决策不使用未来数据

用法:
  python3 binance-llm-bot/backtest/llm_decision_backtest.py --model ollama/qwen3.5:9b --every 3
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DATA_DIR = os.path.join(HERE, 'data_binance')
OUT_DIR = os.path.join(ROOT, 'data')
MAGPIE_URL = 'http://127.0.0.1:3425/v1/chat/completions'
OLLAMA_URL = 'http://127.0.0.1:11434/api/chat'
MAGPIE_KEY = 'magpie'
FEE = 0.0004
ALL = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
       'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
       'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']

SYS = """你是纪律严明的系统化交易组合经理，交易币安 TradFi 股票永续（7x24，可多可空，5x 可用）。
只依据用户给出的历史行情指标做决策，不编造新闻，不讨论过程。只输出一个合法 JSON 对象。
组合约束（必须遵守）：
1) 最多同时持有 5 个不同标的；每个 weight 是占账户权益的名义比例，范围 0.05~0.50；
2) 总名义 gross <= 2.0；
3) side 只能是 long 或 short，不允许同一 symbol 重复；
4) 双边手续费各 0.04%，高换手会持续磨损收益；除非信号明显变化，尽量保持已有仓位，减少无谓交易；
5) 数据只到当日收盘，决策在下一交易日开盘执行；
6) 不确定性高时降低总仓位甚至空仓。
输出格式（严格 JSON，不要 markdown 代码块）：
{"targets":[{"symbol":"NVDA","side":"long","weight":0.25,"reason":"最多12字"}],"summary":"最多40字"}"""


def ema(vals, n):
    a = 2.0 / (n + 1)
    out = [vals[0]]
    for x in vals[1:]:
        out.append(a * x + (1 - a) * out[-1])
    return out


def rma(vals, n):
    out = [0.0] * len(vals)
    if len(vals) <= n:
        return out
    s = sum(vals[1:n + 1]); out[n] = s / n; a = 1.0 / n
    for i in range(n + 1, len(vals)):
        out[i] = a * vals[i] + (1 - a) * out[i - 1]
    return out


def day_of(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime('%Y-%m-%d')


def load_symbol(sym):
    rows = []
    with open(os.path.join(DATA_DIR, sym + '_1d.csv')) as f:
        for r in csv.DictReader(f):
            rows.append((int(r['ts']), float(r['open']), float(r['high']), float(r['low']),
                         float(r['close']), float(r['volume'])))
    d = {'dates': [], 'o': [], 'h': [], 'l': [], 'c': [], 'v': []}
    for t, o, h, l, c, v in rows:
        d['dates'].append(day_of(t)); d['o'].append(o); d['h'].append(h)
        d['l'].append(l); d['c'].append(c); d['v'].append(v)
    d['idx'] = {dt: i for i, dt in enumerate(d['dates'])}
    c = d['c']; n = len(c)
    # 指标（只用历史至当日）
    e12, e26 = ema(c, 12), ema(c, 26)
    dif = [e12[i] - e26[i] for i in range(n)]
    dea = ema(dif, 9)
    hist = [(dif[i] - dea[i]) * 2 for i in range(n)]
    k = [50.0] * n; dd = [50.0] * n; j = [50.0] * n
    for i in range(n):
        lo = min(d['l'][max(0, i - 8):i + 1]); hi = max(d['h'][max(0, i - 8):i + 1])
        rsv = (c[i] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        if i:
            k[i] = k[i - 1] * 2 / 3 + rsv / 3
            dd[i] = dd[i - 1] * 2 / 3 + k[i] / 3
        j[i] = 3 * k[i] - 2 * dd[i]
    tr = [0.0] * n
    for i in range(1, n):
        tr[i] = max(d['h'][i] - d['l'][i], abs(d['h'][i] - c[i - 1]), abs(d['l'][i] - c[i - 1]))
    atr = rma(tr, 14)
    def sma(arr, w):
        out = [None] * len(arr); s = 0.0
        for i, v in enumerate(arr):
            s += v
            if i >= w: s -= arr[i - w]
            if i >= w - 1: out[i] = s / w
        return out
    sma20, sma50, sma200 = sma(c, 20), sma(c, 50), sma(c, 200)
    d.update(dif=dif, dea=dea, hist=hist, k=k, d=dd, j=j, atr=atr,
             sma20=sma20, sma50=sma50, sma200=sma200)
    return d


def feature_line(sym, d, i):
    c = d['c']; n = len(c)
    def ret(k):
        return (c[i] / c[i - k] - 1) * 100 if i >= k and c[i - k] else 0.0
    rets = [(c[x] / c[x - 1] - 1) for x in range(max(1, i - 19), i + 1) if c[x - 1]]
    vol20 = (sum(r * r for r in rets) / max(len(rets) - 1, 1)) ** 0.5 * math.sqrt(252) * 100 if len(rets) > 2 else 0.0
    ma20 = (c[i] / d['sma20'][i] - 1) * 100 if d['sma20'][i] else 0.0
    ma50 = (c[i] / d['sma50'][i] - 1) * 100 if d['sma50'][i] else 0.0
    atrp = d['atr'][i] / c[i] * 100 if c[i] else 0.0
    return '%-7s 收=%7.2f r1=%+5.1f%% r5=%+6.1f%% r20=%+6.1f%% 波动20=%4.1f%% RSI14=%4.1f MACD柱=%+.3f KDJ=%4.1f/%4.1f/%5.1f vsSMA20=%+5.1f%% vsSMA50=%+5.1f%% ATR%%=%.1f' % (
        sym, c[i], ret(1), ret(5), ret(20), vol20, rsi14(c, i), d['hist'][i],
        d['k'][i], d['d'][i], d['j'][i], ma20, ma50, atrp)


def rsi14(c, i, n=14):
    if i < n:
        return 50.0
    gains = losses = 0.0
    for x in range(i - n + 1, i + 1):
        dlt = c[x] - c[x - 1]
        if dlt > 0: gains += dlt
        else: losses -= dlt
    if losses == 0:
        return 100.0
    rs = (gains / n) / (losses / n)
    return 100.0 - 100.0 / (1 + rs)


def call_llm(model, sys_msg, user_msg, timeout=120, max_tokens=900):
    local = model.removeprefix('ollama/')
    is_local = model.startswith('ollama/')
    body = json.dumps({'model': local if is_local else model, 'stream': False,
                       'think': False,
                       'messages': [{'role': 'system', 'content': sys_msg},
                                    {'role': 'user', 'content': user_msg}],
                       'temperature': 0.0,
                       'max_tokens': max_tokens,
                       'options': {'num_predict': max_tokens, 'num_ctx': 16384},
                       'reasoning_effort': 'none'}).encode()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if is_local:
        req = urllib.request.Request(OLLAMA_URL, data=body, headers={
            'Content-Type': 'application/json'})
    else:
        req = urllib.request.Request(MAGPIE_URL, data=body, headers={
            'Authorization': 'Bearer ' + MAGPIE_KEY, 'Content-Type': 'application/json'})
    t0 = time.time()
    with op.open(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    dt = time.time() - t0
    if is_local:
        content = (d.get('message') or {}).get('content', '').strip()
    else:
        content = d['choices'][0]['message']['content'].strip()
    usage = d.get('usage') or {}
    return content, dt, usage


def parse_targets(text, cur_weights):
    t = text.strip()
    if '```' in t:
        import re
        m = re.search(r'```(?:json)?\s*([\s\S]*?)```', t)
        if m:
            t = m.group(1).strip()
    i, j = t.find('{'), t.rfind('}')
    if i < 0 or j <= i:
        raise ValueError('无 JSON')
    raw = t[i:j + 1]
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        # 本地模型偶尔在数组/对象末尾多一个逗号；修复格式噪声，不改变字段内容。
        import re
        obj = json.loads(re.sub(r",(\s*[}\]])", r"\1", raw))
    rows = obj.get('targets')
    if not isinstance(rows, list):
        raise ValueError('缺少 targets 列表')
    best = {}
    for x in rows:
        if not isinstance(x, dict):
            continue
        s = str(x.get('symbol', '')).upper()
        side = x.get('side')
        if s not in ALL or side not in ('long', 'short'):
            continue
        try:
            w = float(x.get('weight', 0))
        except Exception:
            continue
        if w <= 0:
            continue
        w = min(w, 0.5)
        if s not in best or w > best[s][0]:
            best[s] = (w, side, str(x.get('reason', ''))[:30])
    items = sorted(best.items(), key=lambda kv: -kv[1][0])[:5]
    out = {}
    for s, (w, side, why) in items:
        out[s] = w if side == 'long' else -w
    gross = sum(abs(v) for v in out.values())
    if gross > 2.0:
        k = 2.0 / gross
        out = {s: round(v * k, 4) for s, v in out.items()}
    return out, obj.get('summary', '')


def metrics(curve):
    vals = [v for _, v in curve]
    if len(vals) < 3:
        return dict(total=0.0, mdd=0.0, sharpe=0.0)
    total = vals[-1] / vals[0] - 1
    peak = vals[0]; mdd = 0.0
    for v in vals:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    rets = [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals))]
    mu = sum(rets) / len(rets)
    sd = (sum((x - mu) ** 2 for x in rets) / max(len(rets) - 1, 1)) ** 0.5
    sharpe = (mu / sd * math.sqrt(252)) if sd else 0.0
    return dict(total=total, mdd=abs(mdd), sharpe=sharpe)


def main():
    ap = argparse.ArgumentParser()
    # 交易决策固定以 9B 为默认；27B 只在 macro/stock_news/bn_review 等辅助分析路由使用。
    ap.add_argument('--model', default='ollama/qwen3.5:9b')
    ap.add_argument('--every', type=int, default=3)
    ap.add_argument('--start', default='2026-09-18')
    ap.add_argument('--end', default='2026-12-17')
    ap.add_argument('--out', default='')
    a = ap.parse_args()
    all_syms = {}
    for s in ALL:
        p = os.path.join(DATA_DIR, s + '_1d.csv')
        if os.path.exists(p):
            all_syms[s] = load_symbol(s)
    dates = sorted({d for s in all_syms.values() for d in s['dates']})
    dates = [d for d in dates if '2026-06-01' <= d <= a.end]
    start_i = next(i for i, d in enumerate(dates) if d >= a.start)
    # initial prev closes from date before start
    prev_close = {}
    for s, d in all_syms.items():
        j = d['idx'].get(dates[start_i - 1]) if start_i > 0 else None
        if j is not None:
            prev_close[s] = d['c'][j]
    eq = 100.0
    weights = {}
    pending = None
    curve = []
    decisions = []
    fees_total = 0.0
    gross_days = []
    fail_calls = 0
    last_dec_i = -10 ** 9
    total_lat = 0.0
    tok_in = tok_out = 0
    for ii in range(start_i, len(dates)):
        d = dates[ii]
        bars = {}
        for s, obj in all_syms.items():
            j = obj['idx'].get(d)
            if j is None:
                continue
            bars[s] = (j, obj['o'][j], obj['h'][j], obj['l'][j], obj['c'][j])
        if pending is not None:
            r_on = 0.0
            for s, w in weights.items():
                if s in bars and s in prev_close and prev_close[s]:
                    r_on += w * (bars[s][1] / prev_close[s] - 1)
            eq *= (1 + r_on)
            drift = {}
            for s, w in weights.items():
                if s in bars and s in prev_close and prev_close[s]:
                    drift[s] = w * (bars[s][1] / prev_close[s]) / (1 + r_on)
                else:
                    drift[s] = w
            turnover = sum(abs(pending.get(s, 0) - drift.get(s, 0)) for s in ALL)
            fee = eq * turnover * FEE
            eq -= fee
            fees_total += fee
            weights = pending
            pending = None
            r_id = 0.0
            for s, w in weights.items():
                if s in bars and bars[s][1]:
                    r_id += w * (bars[s][4] / bars[s][1] - 1)
            eq *= (1 + r_id)
        else:
            r = 0.0
            for s, w in weights.items():
                if s in bars and s in prev_close and prev_close[s]:
                    r += w * (bars[s][4] / prev_close[s] - 1)
            eq *= (1 + r)
        for s, b in bars.items():
            prev_close[s] = b[4]
        curve.append((d, eq))
        gross_days.append(sum(abs(x) for x in weights.values()))
        # decision after close, every N trading days
        if (ii - start_i) % a.every == 0 and ii < len(dates) - 1:
            lines = []
            for s in ALL:
                obj = all_syms.get(s)
                if not obj: continue
                j = obj['idx'].get(d)
                if j is None or j < 30: continue
                lines.append(feature_line(s, obj, j))
            cur = ', '.join('%s %s %.2f' % (s, '多' if w > 0 else '空', abs(w)) for s, w in sorted(weights.items())) or '空仓'
            user = ('日期：%s（UTC 日线收盘）\n当前权益：%.2fU\n当前目标组合：%s\n\n'
                    '以下是 23 只标的截至今日收盘的日线指标：\n%s\n\n'
                    '请输出下一交易日开盘的目标组合 JSON（最多5个标的、单标的 weight 0.05~0.50、总 gross<=2.0；可空仓）。') % (
                d, eq, cur, '\n'.join(lines))
            targets = None; note = ''; ok = False
            for attempt in range(2):
                try:
                    text, lat, usage = call_llm(a.model, SYS, user, max_tokens=900)
                    total_lat += lat; tok_in += int(usage.get('prompt_tokens') or 0); tok_out += int(usage.get('completion_tokens') or 0)
                    targets, note = parse_targets(text, weights)
                    ok = True
                    break
                except Exception as e:
                    note = '%s: %s' % (type(e).__name__, str(e)[:120])
                    time.sleep(1)
            if ok:
                pending = targets
                decisions.append({'date': d, 'equity': round(eq, 4), 'targets': targets, 'summary': note})
                print('[%s] equity=%.2f targets=%s %s' % (
                    d, eq, ','.join('%s:%+.2f' % (s, w) for s, w in sorted(targets.items())) or '空仓', note[:60]), flush=True)
            else:
                fail_calls += 1
                decisions.append({'date': d, 'equity': round(eq, 4), 'error': note})
                print('[%s] LLM失败(保持仓位): %s' % (d, note), flush=True)
    m = metrics(curve)
    m.update(model=a.model, start=dates[start_i], end=dates[-1], days=len(curve),
             decisions=len(decisions), failed_calls=fail_calls,
             avg_gross=round(sum(gross_days) / max(len(gross_days), 1), 3),
             fees=round(fees_total, 3), avg_latency=round(total_lat / max(len(decisions), 1), 2),
             tokens_in=tok_in, tokens_out=tok_out, curve=[(d, round(v, 4)) for d, v in curve],
             decision_log=decisions)
    out = a.out or os.path.join(OUT_DIR, 'llm_bt_%s.json' % a.model.replace('/', '_').replace('.', '_'))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(m, open(out, 'w'), ensure_ascii=False, indent=1)
    print('\nRESULT %s %s→%s days=%d 收益%+.1f%% MDD%.1f%% 日Sharpe%.2f 决策%d 失败%d 均gross%.2f 费用%.2fU 均延迟%.1fs' % (
        a.model, m['start'], m['end'], m['days'], m['total'] * 100, m['mdd'] * 100,
        m['sharpe'], m['decisions'], m['failed_calls'], m['avg_gross'], m['fees'], m['avg_latency']))
    print('saved:', out)


if __name__ == '__main__':
    main()
