#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""焚决（sim_dividend_lev）单元测试：图口径三条线审计完整性、差值计算。"""
import os
import sys
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "src"))

import sim_dividend_lev as L  # noqa: E402


class TestChartAudit(unittest.TestCase):
    def test_audit_covers_all_three_lines(self):
        """图顶部三条策略（杠杆/无杠杆/50/50）都必须有独立核对结论。"""
        for k in ("lev", "nolev", "idx5050"):
            self.assertIn(k, L.CHART_AUDIT)
            for f in ("line", "total", "risk", "gross"):
                self.assertIn(f, L.CHART_AUDIT[k])
        self.assertIn("同源", L.CHART_AUDIT["cross"])

    def test_chart_diff_sign_and_units(self):
        chart = {
            "lev": {"total": 1.306, "ann": 0.1526, "mdd": -0.128, "sharpe": 1.45},
            "nolev": {"total": 0.958, "ann": 0.1210, "mdd": -0.099, "sharpe": 1.50},
            "idx5050": {"total": 0.757, "ann": 0.1006, "mdd": -0.170, "sharpe": 0.72},
        }
        local = {
            "lev": {"total": 1.311, "ann": 0.1591, "mdd": -0.249, "sharpe": 0.725},
            "nolev": {"total": 1.044, "ann": 0.1344, "mdd": -0.191, "sharpe": 0.758},
            "idx5050": {"total": 1.120, "ann": 0.1417, "mdd": -0.208, "sharpe": 0.759},
        }
        d = L.chart_diff(chart, local)
        # 收益差按 pp：杠杆只差 -0.5pp，无杠杆 -8.6pp，50/50 -36.3pp
        self.assertAlmostEqual(d["lev"]["total"], -0.5, delta=0.15)
        self.assertAlmostEqual(d["nolev"]["total"], -8.6, delta=0.15)
        self.assertAlmostEqual(d["idx5050"]["total"], -36.3, delta=0.15)
        # MDD 差为图更浅（正数），杠杆约 +12.1pp
        self.assertAlmostEqual(d["lev"]["mdd"], 12.1, delta=0.2)
        # Sharpe 差：杠杆约 +0.72，50/50 约 -0.04
        self.assertAlmostEqual(d["lev"]["sharpe"], 0.72, delta=0.02)
        self.assertAlmostEqual(d["idx5050"]["sharpe"], -0.04, delta=0.02)

    def test_chart_diff_handles_missing(self):
        self.assertEqual(L.chart_diff({}, {})["lev"]["total"], 0.0)


class TestStrategySwitch(unittest.TestCase):
    def test_current_pool_is_leverless_450_890_equal_weight(self):
        self.assertEqual(L.CODES, ["515450", "512890"])
        self.assertEqual(L.TARGET_GROSS, 1.0)
        self.assertAlmostEqual(L.PER_ET_CAP, 0.5)

    def test_migration_liquidates_old_pool_and_buys_only_new_pool(self):
        st = {
            "meta": {"pool": [{"code": c} for c in L.HIST_CODES]},
            "cash": -8000.0,
            "positions": [
                {"code": "515080", "name": "中证红利ETF招商", "shares": 10000,
                 "avg": 1.0, "last": 1.0},
                {"code": "515450", "name": "红利低波50ETF南方", "shares": 5000,
                 "avg": 1.0, "last": 1.0},
                {"code": "512890", "name": "红利低波ETF华泰柏瑞", "shares": 3000,
                 "avg": 1.0, "last": 1.0},
            ],
            "trades": [], "log": [], "plan": [], "equity_curve": [],
        }
        prices = {"515080": 1.0, "515450": 1.0, "512890": 1.0}
        self.assertTrue(L.migrate_strategy(st, prices, "2026-12-24", "10:00:00"))
        self.assertEqual({p["code"] for p in st["positions"]}, {"515450", "512890"})
        self.assertLessEqual(L.gross_of(st, prices), 1.0)
        vals = [p["shares"] * prices[p["code"]] for p in st["positions"]]
        self.assertAlmostEqual(vals[0], vals[1], delta=2.0)
        self.assertFalse(L.migrate_strategy(st, prices, "2026-12-24", "10:01:00"))


if __name__ == "__main__":
    unittest.main()
