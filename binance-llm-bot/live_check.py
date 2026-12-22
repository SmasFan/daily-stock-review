#!/usr/bin/env python3
"""实盘前置检查（只读）：不下单、不改账户配置，只报告能否安全跑 arena_engine。

用法：python3 live_check.py
退出码 0 = 全部通过；1 = 有阻断项。
"""
import os
import sys
import json

import ccxt
from dotenv import load_dotenv

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, '.env'))
sys.path.insert(0, BASE)

import arena_engine as A  # noqa: E402


def main():
    ex = ccxt.binance({
        'apiKey': os.environ.get('BN_API_KEY', ''),
        'secret': os.environ.get('BN_SECRET', ''),
        'enableRateLimit': True,
        'timeout': 20000,
        'proxies': {'http': os.environ.get('PROXY', ''), 'https': os.environ.get('PROXY', '')},
        'options': {'defaultType': 'future', 'adjustForTimeDifference': True,
                    'fetchMarkets': ['linear']},
    })
    ex.load_markets(['linear'])
    probs, warns, snap = A.live_preflight(ex)
    print(json.dumps(snap, ensure_ascii=False, indent=2))
    for w in warns:
        print('! 提醒:', w)
    for p in probs:
        print('x 阻断:', p)
    print('\n结论:', '可通过，可以进入交易循环' if not probs else '不可进入（%d 项待修）' % len(probs))
    return 1 if probs else 0


if __name__ == '__main__':
    sys.exit(main())
