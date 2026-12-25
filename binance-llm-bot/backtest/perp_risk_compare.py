#!/usr/bin/env python3
"""Offline old/new rules comparison using hourly or 15-minute futures candles."""
import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))

import perp_sim as P
import perp_shadow as SH


HOUR_MS = 3_600_000
QUARTER_MS = HOUR_MS // 4


def load(path, interval="1h"):
    groups = {sym: group for sym, _, group in P.CONTRACTS}
    candles = {}
    for file in sorted(path.glob(f'*_{interval}.csv')):
        symbol = file.stem.removesuffix(f'_{interval}') + 'USDT'
        if symbol not in groups:
            continue
        with file.open(newline='') as source:
            rows = csv.DictReader(source)
            if interval == "15m":
                candles[symbol] = {
                    int(row['ts']): tuple(float(row[key]) for key in ('open', 'high', 'low', 'close'))
                    for row in rows
                }
            else:
                candles[symbol] = {int(row['ts']): float(row['close']) for row in rows}
    if not candles:
        raise ValueError(f'No strategy candles in {path}')
    return candles, groups


def decision_tick(candles, groups, stamp, interval):
    prices, signals, stop_bars = {}, {}, {}
    hour_start = stamp - stamp % HOUR_MS
    step = QUARTER_MS if interval == "15m" else HOUR_MS
    for sym, series in candles.items():
        if stamp not in series:
            continue
        row = series[stamp]
        if interval == "15m":
            prices[sym] = row[3]
            stop_bars[sym] = row[:3]
            # The last quarter of each earlier hour supplies that hour's close.
            window = [series.get(hour_start - (hour - 1) * HOUR_MS - step)
                      for hour in range(P.MOM_N + 1, 0, -1)]
            if not all(window):
                continue
            closes = [bar[3] for bar in window] + [prices[sym]]
        else:
            prices[sym] = row
            closes = [series.get(stamp - hour * HOUR_MS)
                      for hour in range(P.MOM_N + 1, -1, -1)]
            if not all(closes):
                continue
        threshold = P.MOM_TH_US if groups[sym] == 'us' else P.MOM_TH
        signals[sym] = P.calc_signal(closes, threshold)
    return prices, signals, stop_bars


def compare(candles, groups, start, end, capital, interval="1h"):
    step = QUARTER_MS if interval == "15m" else HOUR_MS
    cutoff_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    results = {}
    states = {'old_entry_rules': None, 'new_entry_rules': None}
    stats = {key: {'peak': capital, 'mdd_pct': 0, 'locked_ticks': 0} for key in states}
    axis = sorted(set().union(*(series.keys() for series in candles.values())))
    first = last = None
    for stamp in axis:
        if stamp + step > cutoff_ms:
            break
        # Represent the snapshot just before the next bar opens, including its close.
        now = dt.datetime.fromtimestamp((stamp + step - 1) / 1000, dt.timezone.utc)
        if (start and now.date() < start) or (end and now.date() > end):
            continue
        price, sigs, stop_bars = decision_tick(candles, groups, stamp, interval)
        for key, state in states.items():
            states[key] = state = SH.advance(
                state, {}, capital, price, sigs, groups, {}, '', now,
                allow_open=P.can_open_now(now), revised=(key == 'new_entry_rules'),
                stop_bars=stop_bars)
            eq = SH.equity(state, price)
            row = stats[key]
            row['peak'] = max(row['peak'], eq)
            row['mdd_pct'] = max(row['mdd_pct'], (1 - eq / row['peak']) * 100)
            day = state['day']
            locked = day.get('locked', eq <= day['open_equity'] * (1 - SH.DAY_STOP))
            row['locked_ticks'] += bool(locked)
        first = first or now.isoformat()
        last = now.isoformat()
    if first is None:
        raise ValueError('No candles within the requested interval')
    for key, st in states.items():
        eq = st['_last_equity']
        closes = [t for t in st['trades'] if t['action'] == 'close']
        results[key] = {'equity': round(eq, 4), 'return_pct': round((eq / capital - 1) * 100, 2),
                        'mdd_pct': round(stats[key]['mdd_pct'], 2),
                        'closed': len(closes), 'open_at_end': len(st['positions']),
                        'fees': round(sum(t['fee'] for t in st['trades']), 4),
                        'locked_hours': stats[key]['locked_ticks'] * step / HOUR_MS}
    return {'start_utc': first, 'end_utc': last, 'start_equity': capital,
            'symbols': sorted(candles), 'interval': interval,
            'assumptions': {
                'boundary': 'UTC inclusive dates, decisions at candle end minus 1 ms; completed input bars only',
                'signal': ('current partial hourly close from the latest 15m close, earlier hourly closes '
                           'from their final quarters' if interval == "15m" else 'hourly closes'),
                'server_stop': ('15m high/low; stop price or worse bar open on gaps; reconciled at decision'
                                if interval == "15m" else 'hourly close proxy only'),
                'costs': 'fees included; no funding, mark-price history or additional slippage',
            },
            'leverage': SH.LEV, 'risk': SH.RISK, 'max_positions': SH.MAX_POS, **results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--interval', choices=('1h', '15m'), default='1h')
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--start', type=dt.date.fromisoformat)
    parser.add_argument('--end', type=dt.date.fromisoformat)
    parser.add_argument('--capital', type=float, default=100)
    args = parser.parse_args()
    if args.capital <= 0:
        parser.error('--capital must be positive')
    data_dir = args.data_dir or BASE / ('data_perp30_15m' if args.interval == '15m' else 'data_perp30')
    candles, groups = load(data_dir, args.interval)
    print(json.dumps(compare(candles, groups, args.start, args.end, args.capital, args.interval), indent=2))


if __name__ == '__main__':
    main()
