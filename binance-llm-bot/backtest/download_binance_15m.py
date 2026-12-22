#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载币安 TradFi 永续 15m K线（主网公开行情）到 /opt/dsr-bot/bn15m/。

币安这些合约 2025-12~2026-07 才陆续上线，15m 数据只能覆盖上线以来。
输出 CSV 列 ts,open,high,low,close,volume。
"""
import csv
import datetime as dt
import os
import time

import ccxt

OUT = os.environ.get('BN15M_DIR', '/opt/dsr-bot/bn15m')
ALL = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
       'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
       'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']
SINCE = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)


def fetch_all(ex, sym, since_ms):
    step = 15 * 60 * 1000
    now = ex.milliseconds()
    cursor = since_ms
    out = []
    while cursor < now:
        chunk = None
        for attempt in range(4):
            try:
                chunk = ex.fetch_ohlcv(sym, '15m', since=cursor, limit=1500)
                break
            except Exception as e:
                time.sleep(1 + attempt)
        if not chunk:
            break
        out.extend(chunk)
        nxt = chunk[-1][0] + step
        if nxt <= cursor:
            break
        cursor = nxt
        time.sleep(ex.rateLimit / 1000.0)
    seen = {int(r[0]): r for r in out}
    return [seen[k] for k in sorted(seen)]


def main():
    os.makedirs(OUT, exist_ok=True)
    opt = {'enableRateLimit': True, 'timeout': 30000,
           'options': {'defaultType': 'future', 'fetchMarkets': ['linear']}}
    proxy = os.environ.get('BN_PROXY')
    if proxy:
        opt['httpsProxy'] = proxy
    ex = ccxt.binance(opt)
    ex.load_markets()
    since_ms = int(SINCE.timestamp() * 1000)
    for i, name in enumerate(ALL, 1):
        sym = name + '/USDT:USDT'
        path = os.path.join(OUT, name + '_15m.csv')
        if os.path.exists(path) and os.path.getsize(path) > 1000:
            print('[%d/%d] %s skip' % (i, len(ALL), name), flush=True)
            continue
        if sym not in ex.markets:
            print('[%d/%d] %s no market' % (i, len(ALL), name), flush=True)
            continue
        try:
            rows = fetch_all(ex, sym, since_ms)
        except Exception as e:
            print('[%d/%d] %s ERR %s' % (i, len(ALL), name, str(e)[:120]), flush=True)
            continue
        if not rows:
            print('[%d/%d] %s empty' % (i, len(ALL), name), flush=True)
            continue
        with open(path, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['ts', 'open', 'high', 'low', 'close', 'volume'])
            for r in rows:
                w.writerow([int(r[0]), r[1], r[2], r[3], r[4], r[5]])
        d0 = dt.datetime.fromtimestamp(rows[0][0] / 1000, dt.timezone.utc).date()
        d1 = dt.datetime.fromtimestamp(rows[-1][0] / 1000, dt.timezone.utc).date()
        print('[%d/%d] %s %d bars %s~%s' % (i, len(ALL), name, len(rows), d0, d1), flush=True)
        time.sleep(0.15)
    print('15m done', flush=True)


if __name__ == '__main__':
    main()
