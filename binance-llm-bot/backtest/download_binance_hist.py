#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载币安 TradFi 永续实际可得历史（主网公开行情，1d+1h）到 backtest/data/。

用于回测现有 6 策略真实可用样本（这些合约 2026-01~06 才上线，历史不足 2 年；
2 年长期对比用 download_yahoo_2y.py 的美股代理数据）。
"""
import csv
import os
import time
import datetime

import ccxt

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
ALL = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
       'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
       'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']


def fetch_all(ex, sym, tf, since_ms):
    ms_per = ex.parse_timeframe(tf) * 1000
    cursor = since_ms
    now = ex.milliseconds()
    out = []
    while cursor < now:
        chunk = None
        for attempt in range(4):
            try:
                chunk = ex.fetch_ohlcv(sym, tf, since=cursor, limit=1000)
                break
            except Exception as e:
                time.sleep(1 + attempt)
        if not chunk:
            break
        out.extend(chunk)
        nxt = chunk[-1][0] + ms_per
        if nxt <= cursor:
            break
        cursor = nxt
        time.sleep(ex.rateLimit / 1000.0)
    seen = {}
    for r in out:
        seen[int(r[0])] = r
    return [seen[k] for k in sorted(seen)]


def main():
    os.makedirs(DATA, exist_ok=True)
    ex = ccxt.binance({'enableRateLimit': True, 'timeout': 30000,
                       'options': {'defaultType': 'future', 'fetchMarkets': ['linear']}})
    ex.load_markets()
    since = int(datetime.datetime(2024, 11, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000)
    for i, name in enumerate(ALL, 1):
        sym = name + '/USDT:USDT'
        if sym not in ex.markets:
            print('[%d/%d] %s no market' % (i, len(ALL), name), flush=True)
            continue
        for tf in ('1d', '1h'):
            path = os.path.join(DATA, '%s_%s.csv' % (name, tf))
            if os.path.exists(path) and os.path.getsize(path) > 1000:
                continue
            try:
                rows = fetch_all(ex, sym, tf, since)
            except Exception as e:
                print('[%d/%d] %s %s ERR %s' % (i, len(ALL), name, tf, str(e)[:120]), flush=True)
                continue
            with open(path, 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['ts', 'open', 'high', 'low', 'close', 'volume'])
                for r in rows:
                    w.writerow([int(r[0]), r[1], r[2], r[3], r[4], r[5]])
            if rows:
                d0 = datetime.datetime.fromtimestamp(rows[0][0] / 1000, datetime.timezone.utc).date()
                d1 = datetime.datetime.fromtimestamp(rows[-1][0] / 1000, datetime.timezone.utc).date()
                print('[%d/%d] %s %s %d bars %s~%s' % (i, len(ALL), name, tf, len(rows), d0, d1), flush=True)
            time.sleep(0.2)
    print('binance hist done', flush=True)


if __name__ == '__main__':
    main()
