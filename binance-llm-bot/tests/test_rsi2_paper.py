#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""候选 C（日线 RSI2 均值回归）PAPER 观察策略单测。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rsi2_paper as R

DAY = R.DAY_MS


class FakeEx:
    def __init__(self, rows_by, now_ms):
        self.rows_by = rows_by
        self.now_ms = now_ms

    def fetch_ohlcv(self, sym, tf, limit=None):
        return [list(r) for r in self.rows_by.get(sym.split('/')[0], [])]

    def milliseconds(self):
        return self.now_ms


def make_rows(n_closed, closes, start_ts):
    rows = []
    for i, c in enumerate(closes):
        ts = start_ts + i * DAY
        rows.append([ts, c, c, c, c, 1.0])
    return rows


class TestIndicators(unittest.TestCase):
    def test_rsi2_two_down_days_is_zero(self):
        self.assertEqual(R.rsi2_list([10, 10, 9, 8])[-1], 0.0)

    def test_rsi2_two_up_days_is_100(self):
        self.assertEqual(R.rsi2_list([10, 9, 10, 11])[-1], 100.0)

    def test_rsi2_mixed(self):
        # 涨 2、跌 1 -> gains/2=1, losses/2=0.5 -> 100-100/(1+2)=66.67
        self.assertAlmostEqual(R.rsi2_list([10, 10, 12, 11])[-1], 100 - 100 / 3)

    def test_atr_rma(self):
        closes = [100.0] * 20
        h = [101.0] * 20
        l = [99.0] * 20
        atr = R.atr_list(h, l, closes, 14)
        self.assertAlmostEqual(atr[-1], 2.0, places=6)

    def test_sma200(self):
        xs = list(range(1, 201))
        s = R.sma_list(xs, 200)
        self.assertIsNone(s[198])
        self.assertAlmostEqual(s[199], 100.5)


class TestSignals(unittest.TestCase):
    def _ind_for(self, closes):
        rows = [[i * DAY, c, c, c, c, 1.0] for i, c in enumerate(closes)]
        ind, c = R.indicators(rows)
        return ind, c

    def test_long_signal_oversold_above_sma200(self):
        # 长牛后两天小跌：RSI2=0，但仍在 SMA200 上方
        closes = [50 + i * 0.75 for i in range(200)] + [196, 192]
        ind, c = self._ind_for(closes)
        i = len(c) - 1
        sig = R.entry_signal(ind, c, i)
        self.assertIsNotNone(sig)
        self.assertEqual(sig[0], 'long')

    def test_short_signal_overbought_below_sma200(self):
        closes = [200 - i * 0.75 for i in range(200)] + [54, 58]
        ind, c = self._ind_for(closes)
        i = len(c) - 1
        sig = R.entry_signal(ind, c, i)
        self.assertIsNotNone(sig)
        self.assertEqual(sig[0], 'short')

    def test_no_signal_when_not_extreme(self):
        closes = [50 + i * 0.75 for i in range(200)] + [199.0, 199.1]
        ind, c = self._ind_for(closes)
        self.assertIsNone(R.entry_signal(ind, c, len(c) - 1))

    def test_exit_signal(self):
        self.assertTrue(R.exit_signal('long', 60.1))
        self.assertFalse(R.exit_signal('long', 59.9))
        self.assertTrue(R.exit_signal('short', 39.9))
        self.assertFalse(R.exit_signal('short', 40.1))


class TestStep(unittest.TestCase):
    def _boom_rows(self, now_ms, drop_tail=True):
        closes = [50 + i * 0.75 for i in range(200)]
        if drop_tail:
            closes += [196, 192]
        # 再加一根当日正在形成的 K 线（开盘价 = 最新收盘价）
        forming_open = closes[-1]
        closes += [forming_open]
        rows = []
        for i, c in enumerate(closes):
            ts = now_ms - (len(closes) - i - 1) * DAY
            o = forming_open if i == len(closes) - 1 else c
            rows.append([ts, o, max(o, c), min(o, c), c, 1.0])
        return rows

    def test_opens_long_position_at_next_open(self):
        import tempfile
        now_ms = 1_800_000_000_000
        rows = {s: self._boom_rows(now_ms) for s in R.SYMBOLS}
        ex = FakeEx(rows, now_ms)
        st = R.load_state()
        st['positions'] = {}
        st['last_bar_ts'] = 0
        st['last_exit'] = {}
        # 避免改写真实 state/输出
        orig_state, orig_out = R.STATE, R.OUT
        d = tempfile.mkdtemp()
        R.STATE, R.OUT = os.path.join(d, 'st.json'), os.path.join(d, 'out.json')
        try:
            p = R.step(ex, st)
        finally:
            R.STATE, R.OUT = orig_state, orig_out
        self.assertEqual(len(st['positions']), R.MAX_POS)
        eq = st['start_cash'] + st.get('realized', 0.0)
        for sym, pos in st['positions'].items():
            self.assertEqual(pos['side'], 'long')
            self.assertAlmostEqual(pos['entry'], 192.0)
            self.assertEqual(pos['notional'], round(eq * R.LEV * R.RISK / R.MAX_POS, 2))
            self.assertLess(pos['sl'], pos['entry'])
            self.assertEqual(p['lev'], 2.0)
            self.assertEqual(p['params']['timeframe'], '1d')

    def test_stop_loss_closes_position(self):
        import tempfile
        now_ms = 1_800_000_000_000
        rows = {s: self._boom_rows(now_ms, drop_tail=False) for s in R.SYMBOLS}
        ex = FakeEx(rows, now_ms)
        st = R.load_state()
        st['positions'] = {
            'TSLA': {'side': 'long', 'entry': 200.0, 'notional': 20.0, 'qty': 0.1,
                     'sl': 190.0, 'ts_in': now_ms - 3600000}}
        st['last_bar_ts'] = 0
        st['last_exit'] = {}
        rows['TSLA'][-1][4] = 185.0  # 最新价跌破 3ATR 止损
        orig_state, orig_out = R.STATE, R.OUT
        d = tempfile.mkdtemp()
        R.STATE, R.OUT = os.path.join(d, 'st.json'), os.path.join(d, 'out.json')
        try:
            R.step(ex, st)
        finally:
            R.STATE, R.OUT = orig_state, orig_out
        self.assertNotIn('TSLA', st['positions'])
        self.assertTrue(any(t['symbol'] == 'TSLA' and '止损' in t['why'] for t in st['trades']))


if __name__ == '__main__':
    unittest.main()
