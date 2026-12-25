#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载美股 2 年 1h + 5 年日线（Yahoo Finance Chart API，免 key）。

只用于回测；数据写入 backtest/data_us_yahoo_2y/，按项目约定不入库。
实盘池取 perp_sim.CONTRACTS 中美股组，额外保留 SPY/QQQ 作为市场状态基准。
"""
import argparse
import csv
import datetime as dt
import json
import os
import shutil
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, BASE)

import perp_sim as P  # noqa: E402

OUT = os.path.join(HERE, 'data_us_yahoo_2y')
APIS = ('https://query2.finance.yahoo.com/v8/finance/chart/%s',
        'https://query1.finance.yahoo.com/v8/finance/chart/%s')
# Yahoo 对带完整 Chrome UA 的 chart 请求会返回 429，简单 UA 正常
UA = 'Mozilla/5.0'

EXTRA = [('SPY', 'us'), ('QQQ', 'us')]


def symbols():
    seen, out = set(), []
    for sym, _name, group in P.CONTRACTS:
        if group != 'us':
            continue
        ticker = sym[:-4]
        if ticker not in seen:
            seen.add(ticker)
            out.append(ticker)
    for ticker, _group in EXTRA:
        if ticker not in seen:
            seen.add(ticker)
            out.append(ticker)
    return out


def fetch(ticker, interval, period1=None, period2=None, rng=None, retry=4,
          prepost=False):
    params = {'interval': interval, 'includePrePost': 'true' if prepost else 'false'}
    if rng:
        params['range'] = rng
    else:
        params['period1'] = str(period1)
        params['period2'] = str(period2)
    last = None
    for i in range(retry + 1):
        url = (APIS[i % len(APIS)] % urllib.parse.quote(ticker) +
               '?' + urllib.parse.urlencode(params))
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                payload = json.load(r)
            chart = payload.get('chart') or {}
            if chart.get('error'):
                raise RuntimeError(str(chart['error'])[:160])
            result = (chart.get('result') or [None])[0]
            if not result or not result.get('timestamp'):
                return []
            q = (result.get('indicators') or {}).get('quote', [{}])[0]
            rows = []
            for i, ts in enumerate(result['timestamp']):
                o, h, l, c, v = (q.get(k, [None] * (i + 1))[i]
                                 for k in ('open', 'high', 'low', 'close', 'volume'))
                if None in (o, h, l, c):
                    continue
                ms = int(ts)
                if ms < 100000000000:   # Yahoo chart 返回秒，本地 CSV 统一毫秒
                    ms *= 1000
                rows.append([ms, float(o), float(h), float(l), float(c), float(v or 0)])
            return rows
        except Exception as e:
            last = e
            time.sleep(1.5 + 2.5 * i)
    raise RuntimeError('%s %s: %s' % (ticker, interval, str(last)[:160]))


def write_csv(path, rows):
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['ts', 'open', 'high', 'low', 'close', 'volume'])
        w.writerows(rows)


def clip_rows(rows, start, end):
    ms_start = int(dt.datetime.strptime(start, '%Y-%m-%d').replace(
        tzinfo=dt.timezone.utc).timestamp() * 1000)
    ms_end = int(dt.datetime.strptime(end, '%Y-%m-%d').replace(
        tzinfo=dt.timezone.utc).timestamp() * 1000)
    return [r for r in rows if ms_start <= int(r[0]) < ms_end]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='2024-01-01')
    ap.add_argument('--end', default='2026-12-26')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--prepost', action='store_true', help='包含盘前盘后（1h 约 16 根/日）')
    ap.add_argument('--out', default=OUT)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    syms = symbols()
    print('symbols=%d -> %s (prepost=%s)' % (len(syms), args.out, args.prepost), flush=True)
    meta = {}
    for i, ticker in enumerate(syms, 1):
        p_h = os.path.join(args.out, ticker + '_1h.csv')
        p_d = os.path.join(args.out, ticker + '_1d.csv')
        try:
            if args.force or not os.path.exists(p_h) or os.path.getsize(p_h) < 100:
                try:
                    rows_h = fetch(ticker, '1h', rng='730d', prepost=args.prepost)
                except Exception:
                    # 晚上市标的（如 RDDT）不足 730 个交易日，退回 2 个日历年
                    rows_h = fetch(ticker, '1h', rng='2y', prepost=args.prepost)
                rows_h = clip_rows(rows_h, args.start, args.end)
                if rows_h:
                    write_csv(p_h, rows_h)
            else:
                with open(p_h) as f:
                    rows_h = list(csv.DictReader(f))
            if args.force or not os.path.exists(p_d) or os.path.getsize(p_d) < 100:
                copied_d = False
                src_d = os.path.join(OUT, ticker + '_1d.csv')
                if args.prepost and os.path.exists(src_d) and os.path.getsize(src_d) > 100:
                    shutil.copyfile(src_d, p_d)
                    with open(p_d) as f:
                        rows_d = list(csv.DictReader(f))
                    copied_d = True
                else:
                    rows_d = fetch(ticker, '1d', rng='5y')
                if rows_d and not copied_d:
                    write_csv(p_d, rows_d)
            else:
                with open(p_d) as f:
                    rows_d = list(csv.DictReader(f))
            def _ts(row):
                return int(row['ts']) if isinstance(row, dict) else int(row[0])
            d0 = dt.datetime.fromtimestamp(_ts(rows_h[0]) / 1000, dt.timezone.utc).date() \
                if rows_h else None
            d1 = dt.datetime.fromtimestamp(_ts(rows_h[-1]) / 1000, dt.timezone.utc).date() \
                if rows_h else None
            meta[ticker] = {'bars_1h': len(rows_h), 'bars_1d': len(rows_d),
                            'first': str(d0), 'last': str(d1)}
            print('[%02d/%02d] %-6s 1h=%4d %s~%s 1d=%4d' % (
                i, len(syms), ticker, len(rows_h), d0, d1, len(rows_d)), flush=True)
        except Exception as e:
            meta[ticker] = {'error': str(e)[:200]}
            print('[%02d/%02d] %-6s FAIL %s' % (i, len(syms), ticker, str(e)[:140]), flush=True)
        time.sleep(0.25)
    with open(os.path.join(args.out, '_meta.json'), 'w') as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
