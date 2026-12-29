#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载股票永续资金费率历史（币安主网 /fapi/v1/fundingRate），写入 backtest/data_perp30_funding/。"""
import argparse
import csv
import glob
import json
import os
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'data_perp30_funding')
API = os.environ.get('PERP_BT_API', 'https://fapi.binance.com')


def fetch(symbol, start_ms, end_ms, opener):
    url_tpl = API + '/fapi/v1/fundingRate?symbol=%s&startTime=%d&endTime=%d&limit=1000'
    cursor, rows = start_ms, []
    while cursor < end_ms:
        raw = None
        for attempt in range(6):
            try:
                raw = json.load(opener.open(url_tpl % (symbol, cursor, end_ms), timeout=30))
                break
            except Exception:
                time.sleep(1 + attempt)
        if raw is None:
            raise RuntimeError('network retries exhausted')
        if not raw:
            break
        rows.extend(raw)
        nxt = int(raw[-1]['fundingTime']) + 1
        if nxt <= cursor:
            break
        cursor = nxt
        time.sleep(0.12)
    seen = {int(r['fundingTime']): r for r in rows}
    return [seen[k] for k in sorted(seen)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data-dir', default=os.path.join(HERE, 'data_perp_us'))
    ap.add_argument('--out', default=OUT)
    ap.add_argument('--proxy', default='http://127.0.0.1:7890')
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args()
    start_ms, end_ms = 1767225600000, 1798761600000  # 2027-01-01；endTime 太远币安会只回最近 500 条
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler(
        {'http': args.proxy, 'https': args.proxy})) if args.proxy
        else urllib.request.build_opener())
    os.makedirs(args.out, exist_ok=True)
    keys = sorted(os.path.basename(f)[:-7] for f in glob.glob(os.path.join(args.data_dir, '*_1h.csv')))
    for i, key in enumerate(keys, 1):
        path = os.path.join(args.out, '%s_funding.csv' % key)
        if os.path.exists(path) and os.path.getsize(path) > 50 and not args.force:
            continue
        symbol = key + 'USDT'
        try:
            rows = fetch(symbol, start_ms, end_ms, opener)
        except Exception as e:
            print('[fail] %-10s %s' % (symbol, str(e)[:120]), flush=True)
            continue
        with open(path, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['fundingTime', 'fundingRate', 'markPrice'])
            for r in rows:
                w.writerow([int(r['fundingTime']), r['fundingRate'], r['markPrice']])
        print('[%02d/%02d] %-10s %4d rows' % (i, len(keys), symbol, len(rows)), flush=True)


if __name__ == '__main__':
    main()
