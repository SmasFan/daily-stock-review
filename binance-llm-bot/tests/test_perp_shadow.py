#!/usr/bin/env python3
"""实盘同步模拟：起点、独立记账、同信号开仓。"""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import perp_shadow as S  # noqa: E402


class TestPerpShadow(unittest.TestCase):
    def test_initializes_from_live_equity_and_positions_without_mutating_live(self):
        live = {
            "created": "2026-12-24T02:00:00",
            "positions": {
                "NVDAUSDT": {
                    "side": "short", "entry": 100.0, "notional": 20.0,
                    "qty": 0.2, "last_px": 96.0, "external": True,
                },
            },
        }
        before = dict(live["positions"]["NVDAUSDT"])
        st = S.initialize(live, 45.0, {"NVDAUSDT": 96.0}, "2026-12-24T02:00:00")
        self.assertEqual(st["start_equity"], 45.0)
        self.assertAlmostEqual(S.equity(st, {"NVDAUSDT": 96.0}), 45.0, places=4)
        self.assertEqual(live["positions"]["NVDAUSDT"], before)

    def test_stop_closes_only_shadow_position(self):
        live = {
            "positions": {
                "NVDAUSDT": {
                    "side": "long", "entry": 100.0, "notional": 20.0,
                    "qty": 0.2, "last_px": 100.0,
                },
            },
        }
        st = S.initialize(live, 50.0, {"NVDAUSDT": 100.0}, "2026-12-24T02:00:00")
        now = dt.datetime(2026, 12, 24, 2, 15, tzinfo=dt.timezone.utc)
        st = S.advance(st, live, 48.0, {"NVDAUSDT": 91.0}, {}, {}, "NVDAUSDT",
                       "night", now, allow_open=False)
        self.assertNotIn("NVDAUSDT", st["positions"])
        self.assertIn("NVDAUSDT", live["positions"])
        self.assertLess(st["realized"], -1.8)
        self.assertEqual(st["trades"][-1]["action"], "close")

    def test_open_uses_live_account_fuller_risk_and_signal_priority(self):
        live = {"positions": {}}
        prices = {"TSLAUSDT": 100.0, "HK0700USDT": 20.0, "NVDAUSDT": 80.0}
        sigs = {
            "TSLAUSDT": ("long", 0.09, "us long"),
            "HK0700USDT": ("short", -0.35, "hk short"),
            "NVDAUSDT": ("short", -0.12, "us short"),
        }
        groups = {"TSLAUSDT": "us", "HK0700USDT": "hk", "NVDAUSDT": "us"}
        names = {x: x for x in prices}
        now = dt.datetime(2026, 12, 24, 3, 0, tzinfo=dt.timezone.utc)
        st = S.advance(None, live, 48.0, prices, sigs, groups, names, "night", now)
        self.assertEqual(list(st["positions"]), ["NVDAUSDT", "TSLAUSDT", "HK0700USDT"])
        self.assertAlmostEqual(st["positions"]["NVDAUSDT"]["notional"], 20.0, places=4)


if __name__ == "__main__":
    unittest.main()
