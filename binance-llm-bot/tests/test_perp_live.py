#!/usr/bin/env python3
"""perp_live 单元测试：对账键映射（2026-12-22 曾把 NVDAUSDT 当成 NVDA → 重复开仓）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import perp_live as L  # noqa: E402


def pos(sym_id, side='short', qty=0.5, entry=100.0, notional=50.0):
    return {'symbol': sym_id[:-4] + '/USDT:USDT', 'side': side, 'contracts': qty,
            'entryPrice': entry, 'notional': notional, 'info': {'symbol': sym_id}}


class FakeEx:
    def __init__(self, positions):
        self._p = positions

    def fetch_positions(self):
        return self._p


class TestReconcile(unittest.TestCase):
    def test_ex_positions_keys_are_contract_ids(self):
        out = L.ex_positions(FakeEx([pos('NVDAUSDT')]))
        self.assertIn('NVDAUSDT', out)
        self.assertNotIn('NVDA', out)

    def test_adopt_does_not_duplicate(self):
        st = {'positions': {}, 'trades': []}
        L.reconcile(FakeEx([pos('NVDAUSDT')]), st)
        self.assertEqual(list(st['positions']), ['NVDAUSDT'])
        # 第二次对账：仍是同一笔，不能重复记录，也不能误判为已平仓
        L.reconcile(FakeEx([pos('NVDAUSDT')]), st)
        self.assertEqual(len(st['positions']), 1)
        self.assertEqual([t for t in st['trades'] if t['action'] == 'close'], [])

    def test_external_symbol_ignored(self):
        st = {'positions': {}, 'trades': []}
        L.reconcile(FakeEx([pos('BTCUSDT')]), st)
        self.assertEqual(st['positions'], {})

    def test_missing_position_is_recorded_once(self):
        st = {'positions': {'NVDAUSDT': {'side': 'short', 'entry': 100.0, 'qty': 0.5,
                                         'notional': 50.0, 'last_px': 96.0}},
              'trades': [], 'realized': 0.0}
        L.reconcile(FakeEx([]), st)
        self.assertEqual(st['positions'], {})
        closes = [t for t in st['trades'] if t['action'] == 'close']
        self.assertEqual(len(closes), 1)
        # 空头 100→96，名义 50U：毛利 +2U，扣双边 0.04% 手续费
        self.assertGreater(closes[0]['pnl'], 1.9)
        self.assertLess(closes[0]['pnl'], 2.0)
        L.reconcile(FakeEx([]), st)
        self.assertEqual(len(st['trades']), 1)


if __name__ == '__main__':
    unittest.main()
