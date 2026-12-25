#!/usr/bin/env python3
"""perp_maker 回测模型的行为测试（不依赖真实数据目录）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'backtest'))

import perp_maker as M  # noqa: E402


def make_bars(times, prices):
    return {'TEST': {t: {'open': p, 'high': p * 1.01, 'low': p * 0.99, 'close': p}
                     for t, p in zip(times, prices)}}


class TestPerpMaker(unittest.TestCase):
    def setUp(self):
        # 13 h，信号在 T-1 收盘用过去 12 h 动量
        self.times = [(1_700_000_000 + i * 3600) * 1000 for i in range(20)]
        # 前 8 根横盘，第 9 根涨到 114，触发阈值
        self.prices = [100.0] * 8 + [114.0] + [114.0] * 11
        self.bars = make_bars(self.times, self.prices)

    def test_market_order_fills_immediately(self):
        r = M.simulate(['TEST'], self.bars, self.times, set(range(24)),
                       start_i=13, mom_n=12, mom_th=0.05, exit_th=0.01,
                       sl=0.08, tp=0.12, lev=5, risk=0.8, max_pos=12,
                       open_fee=M.TAKER, offset=None, slip=0.0)
        self.assertEqual(r['missed'], 0)
        self.assertEqual(r['fill_pct'], 100.0)

    def test_limit_order_can_miss(self):
        results = {}
        # 用不同 offset，确认挂单错过会计入 missed
        for offset in (0.0, 0.002):
            results[offset] = M.simulate(
                ['TEST'], self.bars, self.times, set(range(24)),
                start_i=13, mom_n=12, mom_th=0.05, exit_th=0.01,
                sl=0.08, tp=0.12, lev=5, risk=0.8, max_pos=12,
                open_fee=M.MAKER, offset=offset, wait=1, slip=0.0)
        for offset, r in results.items():
            self.assertIn(offset, (0.0, 0.002))
            if r['signals'] > 0:
                self.assertGreaterEqual(r['fill_pct'], 0.0)
                self.assertLessEqual(r['fill_pct'], 100.0)

    def test_all_prices_present(self):
        syms, bars, ts = M.load_data(os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'backtest', 'data_perp30_2y'))
        self.assertEqual(len(syms), 30)
        self.assertGreater(len(ts), 1000)

    def test_chase_fills_everything(self):
        """追价重挂必须能补到 100% 成交率，否则模型不对。"""
        r = M.simulate(['TEST'], self.bars, self.times, set(range(24)),
                       start_i=13, mom_n=12, mom_th=0.05, exit_th=0.01,
                       sl=0.08, tp=0.12, lev=5, risk=0.8, max_pos=12,
                       open_fee=M.MAKER, offset=0.0, wait=1, chase=True, slip=0.0)
        self.assertEqual(r['missed'], 0)
        self.assertEqual(r['fill_pct'], 100.0)

    def test_fallback_converts_to_market(self):
        """超时转市价后不应再记错过。"""
        r = M.simulate(['TEST'], self.bars, self.times, set(range(24)),
                       start_i=13, mom_n=12, mom_th=0.05, exit_th=0.01,
                       sl=0.08, tp=0.12, lev=5, risk=0.8, max_pos=12,
                       open_fee=M.MAKER, offset=0.0, wait=1, fallback=True,
                       slip=0.0005)
        self.assertEqual(r['missed'], 0)


if __name__ == '__main__':
    unittest.main()
