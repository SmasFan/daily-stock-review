#!/usr/bin/env python3
"""perp_live 单元测试：对账键映射（2026-12-22 曾把 NVDAUSDT 当成 NVDA → 重复开仓）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import perp_live as L  # noqa: E402
import perp_sim as P  # noqa: E402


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


class TestUsPriority(unittest.TestCase):
    def test_pool_counts(self):
        groups = [c[2] for c in P.CONTRACTS]
        self.assertEqual(len(groups), 65)
        self.assertEqual(groups.count('us'), 48)
        self.assertEqual(groups.count('cn'), 2)
        self.assertEqual(groups.count('hk'), 15)

    def test_us_candidates_rank_first(self):
        sigs = {
            'TSLAUSDT': ('long', 0.09, ''),
            'HK0700USDT': ('long', 0.35, ''),
            'NVDAUSDT': ('short', -0.12, ''),
        }
        groups = {'TSLAUSDT': 'us', 'HK0700USDT': 'hk', 'NVDAUSDT': 'us'}
        ranked = P.rank_candidates(list(sigs), sigs, groups)
        self.assertEqual(ranked, ['NVDAUSDT', 'TSLAUSDT', 'HK0700USDT'])


class TestPrincipal(unittest.TestCase):
    def test_deposit_is_not_counted_as_profit(self):
        st = {'base_equity': 43.436, 'net_deposit': 0.0, 'start_equity': 43.436,
              'day': {'date': '2026-12-23', 'open_equity': 43.9595}}
        st['net_deposit'] = 3.8133
        flow = L.sync_principal(st, 47.2139)
        self.assertAlmostEqual(flow, 3.8133, places=3)
        self.assertAlmostEqual(st['start_equity'], 47.2493, places=3)
        self.assertAlmostEqual(st['day']['open_equity'], 47.7728, places=3)

    def test_trading_profit_does_not_change_principal(self):
        st = {'base_equity': 43.436, 'net_deposit': 3.8133, 'start_equity': 47.2493,
              'day': {'open_equity': 47.7728}}
        flow = L.sync_principal(st, 47.7493)
        self.assertEqual(flow, 0.0)
        self.assertAlmostEqual(st['start_equity'], 47.2493, places=3)

    def test_server_stop_loss_is_not_treated_as_withdrawal(self):
        """服务器止损亏损不能把本金当出金改小（2026-12-23 实际发生过）。"""
        st = {'base_equity': 43.436, 'net_deposit': 3.8133, 'start_equity': 47.2493,
              'day': {'open_equity': 47.7728}}
        flow = L.sync_principal(st, 46.5493)
        self.assertEqual(flow, 0.0)
        self.assertAlmostEqual(st['start_equity'], 47.2493, places=3)
        self.assertAlmostEqual(st['day']['open_equity'], 47.7728, places=3)


class FakeIncomeEx:
    created = None

    def __init__(self, income, trades=None):
        self._income = income
        self._trades = trades or []

    def fapiPrivateGetIncome(self, params):
        return [r for r in self._income
                if r['incomeType'] == params['incomeType']
                and int(r['time']) >= int(params['startTime'])]

    def fapiPrivateGetUserTrades(self, params):
        return [r for r in self._trades if int(r['time']) >= int(params['startTime'])]


class TestExchangeRealized(unittest.TestCase):
    def test_net_realized_includes_fees_and_funding(self):
        ex = FakeIncomeEx([
            {'incomeType': 'REALIZED_PNL', 'income': '-1.0', 'time': 1000},
            {'incomeType': 'COMMISSION', 'income': '-0.2', 'time': 1000},
            {'incomeType': 'FUNDING_FEE', 'income': '0.05', 'time': 1000},
            {'incomeType': 'TRANSFER', 'income': '3.8', 'time': 1000},
        ])
        self.assertAlmostEqual(L.exchange_net_realized(ex, 0), -1.15, places=6)

    def test_fees_use_exchange_commission_records(self):
        ex = FakeIncomeEx([
            {'incomeType': 'COMMISSION', 'income': '-0.2', 'time': 1000},
            {'incomeType': 'COMMISSION', 'income': '-0.1', 'time': 2000},
        ])
        self.assertAlmostEqual(L.exchange_fees(ex, 0), -0.3, places=6)

    def test_principal_uses_exchange_income_not_live_estimate(self):
        ts = 1797934557000  # 2026-12-22T18:15:57 本地
        ex = FakeIncomeEx([{'incomeType': 'TRANSFER', 'income': '3.0', 'time': ts}])
        st = {'created': '2026-12-22T18:15:57', 'base_equity': 44.0,
              'start_equity': 44.0, 'day': {'open_equity': 44.0}}
        L.sync_principal(st, 46.8, ex)
        self.assertAlmostEqual(st['net_deposit'], 3.0, places=6)
        self.assertAlmostEqual(st['start_equity'], 47.0, places=3)
        self.assertAlmostEqual(st['day']['open_equity'], 47.0, places=3)


if __name__ == '__main__':
    unittest.main()
