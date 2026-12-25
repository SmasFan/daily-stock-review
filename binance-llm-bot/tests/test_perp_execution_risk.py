"""Offline regressions for the live execution and shadow accounting."""
import datetime as dt
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import perp_live as L
import perp_risk as R
import perp_shadow as S

SYM = 'NVDAUSDT'


def exchange_position(qty):
    return {'symbol': L.CSYM[SYM], 'contracts': qty, 'entryPrice': 100,
            'side': 'long', 'notional': qty * 100, 'info': {'symbol': SYM}}


def state():
    return {'positions': {SYM: {'side': 'long', 'qty': 2., 'entry': 100.,
                                'notional': 200., 'entry_fee': .08,
                                'opened': dt.datetime.now().isoformat(), 'algoId': 1}},
            'trades': []}


def stop(qty=2., trigger=92., side='SELL', algo_id=1):
    return {'symbol': SYM, 'orderType': 'STOP_MARKET', 'algoStatus': 'NEW',
            'side': side, 'quantity': qty, 'triggerPrice': trigger,
            'reduceOnly': True, 'algoId': algo_id}


class TestProtection(unittest.TestCase):
    def setUp(self):
        self.ex = Mock()
        self.ex.price_to_precision.return_value = '92'
        self.ex.amount_to_precision.side_effect = lambda _, qty: str(qty)

    def test_require_direction_quantity_and_price(self):
        st = state()
        bad = [stop(side='BUY'), stop(qty=1), stop(trigger=91)]
        with patch.object(L.algo_tools, 'open_algo_orders', return_value=bad), \
                patch.object(L.algo_tools, 'place_stop_market'), \
                patch.object(L.algo_tools, 'cancel_algo') as cancel:
            L.update_protection(self.ex, st, {SYM: st['positions'][SYM]})
        cancel.assert_not_called()
        self.assertEqual(st['unprotected'], [SYM])
        self.assertIsNone(st['positions'][SYM]['stop'])
        self.assertFalse(L.open_position(self.ex, st, 'TSLAUSDT', 'long', 20, 'test'))
        self.ex.create_order.assert_not_called()

    def test_replace_only_after_verification(self):
        st = state()
        st['positions'][SYM]['qty'] = 1.
        with patch.object(L, 'algo_tools') as algo:
            algo.open_algo_orders.side_effect = [[stop()], [stop(), stop(qty=1, algo_id=2)]]
            self.assertTrue(L.verify_stop(self.ex, SYM, st['positions'][SYM]))
            self.assertEqual([c[0] for c in algo.mock_calls],
                             ['open_algo_orders', 'place_stop_market', 'open_algo_orders', 'cancel_algo'])
        self.assertEqual(st['positions'][SYM]['algoId'], 2)

    def test_zero_fill_close_preserves_stop_and_without_cooldown(self):
        st = state()
        self.ex.fetch_positions.return_value = [exchange_position(2)]
        self.ex.fapiPrivateGetOrder.return_value = {'status': 'EXPIRED', 'executedQty': 0}
        with patch.object(L, 'save_state'), patch.object(L, 'algo_tools') as algo:
            algo.open_algo_orders.return_value = [stop()]
            L.close_position(self.ex, st, SYM, 95., 'test')
            algo.cancel_algo.assert_not_called()
            algo.cancel_all_algo.assert_not_called()
        self.assertEqual(st['positions'][SYM]['qty'], 2)
        self.assertFalse(st['pending'])
        self.assertFalse(st.get('last_exit'))
        self.assertEqual(st['trades'], [])

    def test_partial_open_uses_observed_quantity_and_protects_it(self):
        st = {'positions': {}, 'trades': []}
        self.ex.fetch_positions.return_value = [exchange_position(1)]
        self.ex.fapiPrivateGetOrder.return_value = {'status': 'EXPIRED', 'executedQty': 1}
        with patch.object(L, 'save_state'), patch.object(L, 'algo_tools') as algo:
            algo.open_algo_orders.side_effect = [[], [stop(qty=1)]]
            L.market_order(self.ex, st, SYM, 'long', 2, 'test')
            algo.place_stop_market.assert_called_once_with(L.CSYM[SYM], 'SELL', '1.0', 92.)
        self.assertFalse(st['pending'])
        self.assertEqual(st['positions'][SYM]['qty'], 1)
        self.assertEqual(st['trades'][0]['notional'], 100)

    def test_zero_fill_open_never_creates_position(self):
        st = {'positions': {}, 'trades': []}
        self.ex.fetch_positions.return_value = []
        self.ex.fapiPrivateGetOrder.return_value = {'status': 'EXPIRED', 'executedQty': 0}
        with patch.object(L, 'save_state'), patch.object(L, 'algo_tools') as algo:
            L.market_order(self.ex, st, SYM, 'long', 2, 'test')
            algo.place_stop_market.assert_not_called()
        self.assertFalse(st['pending'])
        self.assertEqual(st['positions'], {})
        self.assertEqual(st['trades'], [])

    def test_timeout_partial_close_accounts_once_and_reprotects_remainder(self):
        st = state()
        self.ex.create_order.side_effect = TimeoutError()
        self.ex.fetch_positions.return_value = [exchange_position(1)]
        self.ex.fapiPrivateGetOrder.return_value = {'status': 'EXPIRED', 'executedQty': 1}
        stamp = int(time.time() * 1000)
        row = {'id': 1, 'time': stamp, 'qty': 1, 'price': 95, 'side': 'SELL',
               'commission': .038, 'commissionAsset': 'USDT'}
        self.ex.fapiPrivateGetUserTrades.return_value = [row]
        with patch.object(L, 'save_state'), patch.object(L, 'algo_tools') as algo:
            algo.open_algo_orders.side_effect = [[stop()], [stop(qty=1, algo_id=2)]]
            L.close_position(self.ex, st, SYM, 95., 'test')
            L.reconcile(self.ex, st)
        self.assertFalse(st['pending'])
        self.assertEqual(st['positions'][SYM]['qty'], 1)
        self.assertEqual(st['positions'][SYM]['algoId'], 2)
        self.assertEqual(len(st['trades']), 1)
        self.assertAlmostEqual(st['trades'][0]['pnl'], -5.078)

        self.ex.fetch_positions.return_value = []
        self.ex.fapiPrivateGetUserTrades.return_value = [
            row, {**row, 'id': 2, 'price': 94, 'time': stamp + 1}]
        L.reconcile(self.ex, st)
        L.reconcile(self.ex, st)
        self.assertIn(SYM, st['last_exit'])
        self.assertEqual(len(st['trades']), 2)
        self.assertEqual(st['trades'][1]['price'], 94)

    def test_unconfirmed_submit_stays_pending_and_blocks_open(self):
        st = state()
        self.ex.fetch_positions.return_value = [exchange_position(2)]
        self.ex.create_order.side_effect = TimeoutError()
        self.ex.fapiPrivateGetOrder.side_effect = TimeoutError()
        with patch.object(L, 'save_state'), patch.object(L, 'algo_tools') as algo:
            algo.open_algo_orders.return_value = [stop()]
            L.close_position(self.ex, st, SYM, 95., 'test')
            L.close_position(self.ex, st, SYM, 95., 'test')
            algo.cancel_algo.assert_not_called()
        self.ex.create_order.assert_called_once()
        self.assertIn(SYM, st['pending'])

    def test_fill_history_lag_keeps_cost_basis(self):
        st = state()
        self.ex.fetch_positions.return_value = []
        self.ex.fapiPrivateGetUserTrades.return_value = []
        L.reconcile(self.ex, st)
        self.assertEqual(st['positions'][SYM]['qty'], 2)
        self.assertIn(SYM, st['unsettled'])
        self.assertIn(SYM, st['last_exit'])
        self.assertEqual(st['trades'], [])


class TestRisk(unittest.TestCase):
    def test_lock_latches_through_recovery_and_resets_at_beijing_midnight(self):
        st = {}
        now = dt.datetime(2026, 12, 25, 15, tzinfo=dt.timezone.utc)
        self.assertFalse(R.day_locked(st, now, 100, .08))
        self.assertTrue(R.day_locked(st, now, 92, .08))
        self.assertTrue(R.day_locked(st, now, 110, .08))
        self.assertFalse(R.day_locked(st, now + dt.timedelta(hours=1), 110, .08))

    def test_directional_and_gross_budget(self):
        held = {SYM: {'side': 'long', 'notional': 340}}
        self.assertEqual(R.entry_budget(held, 'long', 100, 5, 1, 12), 0)
        held['TSLAUSDT'] = {'side': 'short', 'notional': 155}
        self.assertEqual(R.entry_budget(held, 'short', 100, 5, 1, 12), 5)

    def test_shadow_transfer_idempotent_and_realized_not_added_to_cash_twice(self):
        now = dt.datetime(2026, 12, 25, 8, tzinfo=dt.timezone.utc)
        st = S.initialize({'net_deposit': 10}, 100, {})
        S._open(st, SYM, 'long', 100, '', now.timestamp(), 40)
        S._close(st, SYM, 110, '', now.timestamp())
        for _ in range(2):
            st = S.advance(st, {'net_deposit': 30}, 124, {}, {}, {}, {}, '', now)
        result = S.summary(st)
        self.assertEqual(result['start_equity'], 120)
        self.assertAlmostEqual(result['equity'], 123.9664)
        self.assertAlmostEqual(result['equity_gap'], .0336)
        self.assertEqual(S.ledger(st)['account']['equity'], result['equity'])
        refreshed = S.refresh_summary(result, 134, 40)
        self.assertEqual(refreshed['equity_gap'], result['equity_gap'])
        self.assertEqual(refreshed['start_equity'], 130)
        self.assertEqual(S.refresh_summary(refreshed, 134, 40), refreshed)


if __name__ == '__main__':
    unittest.main()
