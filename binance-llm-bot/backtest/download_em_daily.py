#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载过去约 4 年美股/ETF 日线（东方财富美股接口，经本机代理）。

用于 2 年策略对比中 warmup / 日线策略；1h 数据用 download_yahoo_2y.py 的 Yahoo 1h。
输出 backtest/data/{NAME}_1d.csv（短名映射与币安池/原美股池一致）。
"""
import csv
import json
import os
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
UA = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131 Safari/537.36'}

# name -> (etype, eastmoney code)   v 代表美股/ETF 通过 105/106/107 前缀探测
US = {
    'AMZN': 'AMZN', 'COIN': 'COIN', 'CRCL': 'CRCL', 'EWJ': 'EWJ', 'GOOGL': 'GOOGL',
    'HOOD': 'HOOD', 'INTC': 'INTC', 'META': 'META', 'MSTR': 'MSTR', 'MU': 'MU',
    'NVDA': 'NVDA', 'PAYP': 'PYPL', 'PLTR': 'PLTR', 'QQQ': 'QQQ',
    'SOXL': 'SOXL', 'SOXS': 'SOXS', 'SPY': 'SPY', 'TSLA': 'TSLA',
    'AAPL': 'AAPL', 'MSFT': 'MSFT', 'AMD': 'AMD', 'NFLX': 'NFLX',
    # 金属永续的 ETF 代理（GLD/SLV/PPLT）
    'XAU': 'GLD', 'XAG': 'SLV', 'XPT': 'PPLT',
}


def get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', errors='ignore')


def fetch_secid(secid):
    url = ('https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%s'
           '&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56'
           '&klt=101&fqt=1&end=20500101&lmt=1000' % secid)
    d = json.loads(get(url))
    data = d.get('data') or {}
    ks = data.get('klines') or []
    if not ks:
        return None
    out = []
    for row in ks:
        p = row.split(',')
        if len(p) < 6:
            continue
        date = p[0]
        if date < '2023-12-01':
            continue
        ts = int(datetime.strptime(date, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp() * 1000)
        out.append((ts, float(p[1]), float(p[3]), float(p[4]), float(p[2]), float(p[5])))
    return out


def main():
    os.makedirs(DATA, exist_ok=True)
    for i, (name, code) in enumerate(US.items(), 1):
        path = os.path.join(DATA, '%s_1d.csv' % name)
        if os.path.exists(path) and os.path.getsize(path) > 1000:
            print('[%d/%d] %s skip' % (i, len(US), name), flush=True)
            continue
        rows = None
        for pref in ('105', '106', '107'):
            try:
                rows = fetch_secid('%s.%s' % (pref, code))
                if rows:
                    break
            except Exception as e:
                time.sleep(1.0)
            time.sleep(0.4)
        if not rows:
            print('[%d/%d] %s FAIL' % (i, len(US), name), flush=True)
            continue
        tmp = path + '.tmp'
        with open(tmp, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['ts', 'open', 'high', 'low', 'close', 'volume'])
            w.writerows(rows)
        os.replace(tmp, path)
        print('[%d/%d] %s %d rows' % (i, len(US), name, len(rows)), flush=True)
        time.sleep(0.8)
    print('daily done', flush=True)


if __name__ == '__main__':
    main()
