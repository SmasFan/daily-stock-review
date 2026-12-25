#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载实盘 30 标的 1h 主网历史，写入 backtest/data_perp30_2y/。"""
import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, BASE)

import perp_live as live  # noqa: E402

OUT = os.path.join(HERE, 'data_perp30_2y')
API = os.environ.get('PERP_BT_API', 'https://fapi.binance.com')


def fetch(symbol, start_ms, end_ms, proxy):
    url_tpl = (API + '/fapi/v1/klines?symbol=%s&interval=1h&limit=1000'
               '&startTime=%d&endTime=%d')
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({'http': proxy, 'https': proxy})) if proxy else \
        urllib.request.build_opener()
    cursor, rows, last = start_ms, [], 0
    while cursor < end_ms:
        # Binance klines 在 startTime 早于上线时间时返回空；先用 startTime=0 定位首根 K，
        # 再从合约上线日向后翻页。
        if not rows:
            origin_url = (API + '/fapi/v1/klines?symbol=%s&interval=1h&limit=1000'
                          '&startTime=0')
            raw = None
            for attempt in range(6):
                try:
                    raw = json.load(opener.open(origin_url % symbol, timeout=30))
                    break
                except Exception:
                    time.sleep(1 + attempt)
            if raw is None:
                raise RuntimeError('network retries exhausted')
            if not raw:
                break
            cursor = int(raw[0][0])
        url = url_tpl % (symbol, cursor, min(cursor + 359999999, end_ms))
        raw = None
        for attempt in range(6):
            try:
                raw = json.load(opener.open(url, timeout=30))
                break
            except Exception:
                time.sleep(1 + attempt)
        if raw is None:
            raise RuntimeError('network retries exhausted')
        if not raw:
            break
        rows.extend(raw)
        nxt = int(raw[-1][0]) + 3600000
        if nxt <= cursor:
            break
        cursor = nxt
        last = int(raw[-1][0])
        time.sleep(0.12)
    seen = {int(r[0]): r for r in rows}
    return [seen[k] for k in sorted(seen)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='2024-12-22')
    ap.add_argument('--end', default='2026-12-22')
    ap.add_argument('--proxy', default='http://127.0.0.1:7890')
    args = ap.parse_args()
    start = int(dt.datetime.fromisoformat(args.start).replace(
        tzinfo=dt.timezone.utc).timestamp() * 1000)
    end = int(dt.datetime.fromisoformat(args.end).replace(
        tzinfo=dt.timezone.utc).timestamp() * 1000)
    os.makedirs(OUT, exist_ok=True)
    for i, sym in enumerate(live.SYMS, 1):
        path = os.path.join(OUT, '%s_1h.csv' % sym[:-4])
        if os.path.exists(path) and os.path.getsize(path) > 100:
            print('[skip]', sym, flush=True)
            continue
        try:
            rows = fetch(sym, start, end, args.proxy)
        except Exception as e:
            print('[fail]', sym, str(e)[:120], flush=True)
            continue
        last = int(rows[-1][0]) if rows else 0
        with open(path, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['ts', 'open', 'high', 'low', 'close', 'volume'])
            for r in rows:
                w.writerow([int(r[0]), r[1], r[2], r[3], r[4], r[5]])
        d0 = dt.datetime.fromtimestamp(int(rows[0][0]) / 1000, dt.timezone.utc).date() \
            if rows else None
        d1 = dt.datetime.fromtimestamp(last / 1000, dt.timezone.utc).date() \
            if rows else None
        print('[%02d/30] %-14s %5d bars %s~%s' % (i, sym, len(rows), d0, d1), flush=True)


if __name__ == '__main__':
    main()
