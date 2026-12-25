import datetime
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import strategy_compare as compare
from scripts.mac import dsr
from src import grid_backtest as grid
from strategy import fund_strategies as funds
from strategy.pension_backtest import benchmark_ret


def days(n):
    start = datetime.date(2024, 1, 1)
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range(n)]


class TimingTests(unittest.TestCase):
    def test_grid_prefix_unchanged_by_future_high_volatility(self):
        dates = days(200)
        prices = [30 + math.sin(i / 4) * (1 if i < 120 else 8) for i in range(200)]
        panel = {"date": dates, "close": prices, "high": [p + 0.25 for p in prices],
                 "low": [p - 0.25 for p in prices]}
        params = grid.GridParams()
        anchor = grid.AnchorParams(lookback_days=50, min_periods=30)
        short = grid.run_grid_backtest("X", {k: v[:120] for k, v in panel.items()},
                                       params, anchor, grid.BacktestConfig())
        long = grid.run_grid_backtest("X", panel, params, anchor, grid.BacktestConfig())
        self.assertEqual(short.position, long.position[:len(short.position)])
        self.assertEqual(short.equity, long.equity[:len(short.equity)])

    def test_turtle_keeps_until_ten_day_exit_and_preserves_missing_sessions(self):
        dates = days(12)
        entry = SimpleNamespace(close=11, hh20=10, ll10=8)
        hold = SimpleNamespace(close=10, hh20=11, ll10=8)
        exit_ = SimpleNamespace(close=7, hh20=11, ll10=8)
        sigs = {dates[0]: {"a": entry}, dates[1]: {"a": hold}, dates[4]: {"a": exit_}}
        prices = {"a": {"dates": dates, "opens": [10] * 12, "closes": [10] * 12},
                  "b": {"dates": dates[:2], "opens": [10] * 2, "closes": [10] * 2}}
        with patch.object(compare, "build_sigs", return_value=sigs):
            result = compare.run_window("x", prices, dates[0], "turtle", prices, dates[-1])
        self.assertEqual(result["sessions"], 12)
        self.assertEqual(result["trades"], 2)
        # 预算 12500 元、价格 10 元、100 股整手 → 实际买 1200 股
        self.assertAlmostEqual(result["end_eq"], compare.CASH - 12000 * (2 * compare.FEE + compare.STAMP))

    def test_bollinger_exit_uses_prior_close(self):
        dates = days(12)
        lower = SimpleNamespace(close=9, boll_lo=10, boll_mid=11)
        mid = SimpleNamespace(close=11, boll_lo=10, boll_mid=11)
        sigs = {dates[0]: {"a": lower}, dates[1]: {"a": mid}}
        opens = [10, 10, 20] + [10] * 9
        prices = {"a": {"dates": dates, "opens": opens, "closes": opens}}
        with patch.object(compare, "build_sigs", return_value=sigs):
            result = compare.run_window("x", prices, dates[0], "boll_rev", prices, dates[-1])
        self.assertEqual(result["trades"], 2)
        self.assertAlmostEqual(
            result["end_eq"],
            compare.CASH + 12000 - 12000 * compare.FEE - 24000 * (compare.FEE + compare.STAMP))

    def test_fund_flow_uses_historical_rows_and_next_open(self):
        dates = days(8)
        history = {"a": {"today": {"date": dates[-1], "main_net": 10},
                          "items": [{"date": dates[1], "main_net": 10}]}}
        bars = {"dates": dates, "opens": [10, 10, 20, 10, 10, 10, 10, 10],
                "closes": [10, 100, 30, 22, 10, 10, 10, 10]}
        result = funds.backtest_fflow_pick(hold_days=1, histories=history,
                                          load_prices=lambda _: bars)
        trade, = result["sample"]
        self.assertEqual((trade["entry_date"], trade["exit_date"]), (dates[2], dates[3]))
        self.assertAlmostEqual(trade["ret"], 0.099)
        self.assertNotIn("day_annual", result)
        self.assertAlmostEqual(benchmark_ret(bars, dates[2], dates[3]), 0.1)

    def test_holder_missing_notice_and_missing_preceding_quarter(self):
        def row(end, notice, shares, change=""):
            return {"HOLDER_NAME": "养老金", "END_DATE": end, "NOTICE_DATE": notice,
                    "HOLD_NUM": shares, "HOLD_CHANGE": change}

        rows = [row("2023-12-31", "2024-03-20", 100, "新进"),
                row("2024-03-31", None, 120, "新进"),
                row("2024-06-30", "2024-08-30", 140),
                row("2024-09-30", "2024-10-30", 160)]
        output = list(funds.holder_events(rows, lambda _: True))
        self.assertEqual([e["action"] for e in output], ["新进", "增持"])
        self.assertEqual(output[-1]["notice_date"], "2024-10-30")

    def test_ma_excludes_signal_day_open_and_overnight_gap(self):
        dates = days(4)
        k = {"dates": dates, "closes": [10, 20, 20, 20], "opens": [10, 10, 100, 110]}
        result = funds.backtest_trend_ma(ma=2, start=dates[0], kline=k)
        self.assertAlmostEqual(result["strategy"]["cum"], 1.1 * (1 - funds.COST) - 1)
        self.assertEqual(result["sessions"], 1)

    def test_stale_review_logs_alert_and_preserves_exit_scan(self):
        dt = datetime.datetime(2026, 12, 25, 10, 5)
        with (patch.object(dsr, "now", return_value=dt),
              patch.object(dsr, "review_date", return_value="2026-12-18"),
              patch("src.sim_execution.previous_session", return_value="2026-12-24"),
              patch.object(dsr, "log") as log, patch.object(dsr, "run") as run):
            dsr.task_simscan(local=True)
        scripts = [call.args[1][0] for call in run.call_args_list]
        self.assertIn("复盘行情缺失或过期", log.call_args.args[0])
        self.assertIn("sim_live.py", scripts)
        self.assertIn("sim_dividend.py", scripts)


if __name__ == "__main__":
    unittest.main()
