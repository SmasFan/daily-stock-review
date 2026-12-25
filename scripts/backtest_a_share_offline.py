#!/usr/bin/env python3
"""从现有缓存回测，JSON 结果打印到标准输出。"""
import argparse
import contextlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import build_sim
from historical_cache import load_cached_kline
from src import grid_backtest as grid
from src.stock_pool import BACKTEST_CODES
from strategy import fund_strategies as funds


def read_snapshot(path):
    with open(path, encoding="utf-8") as source:
        return json.load(source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("grid", "sim", "events"))
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "data" / "cache")
    parser.add_argument("--start", default="2024-01-02")
    parser.add_argument("--end", required=True)
    parser.add_argument("--billboard", type=Path)
    parser.add_argument("--flows", type=Path)
    parser.add_argument("--holders", type=Path)
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("起始日期晚于截止日期")

    def prices(code):
        k = load_cached_kline(code, args.cache_dir, args.end)
        if not k:
            return None
        n = sum(d <= args.end for d in k["dates"])
        return {key: k[key][:n] for key in ("dates", "opens", "closes", "highs", "lows", "volumes")}

    if args.suite == "sim":
        with contextlib.redirect_stdout(sys.stderr):
            result = build_sim.run_all(args.start, args.end, cache_dir=args.cache_dir)
    elif args.suite == "grid":
        result = {}
        for meta in BACKTEST_CODES:
            code = meta["code"]
            k = prices(code)
            if not k or not k["dates"]:
                result[code] = {"skip": "缺少日线"}
                continue
            # 只使用日线缓存。留出窗口前历史供锚点及 ATR 预热。
            panel = {key: k[source] for key, source in (
                ("date", "dates"), ("close", "closes"), ("high", "highs"),
                ("low", "lows"), ("volume", "volumes"))}
            try:
                backtest = grid.run_grid_backtest(meta["name"], panel, grid.GridParams(),
                                                 grid.AnchorParams(), grid.BacktestConfig())
            except ValueError as error:
                result[code] = {"skip": str(error)}
                continue
            indices = [i for i, d in enumerate(backtest.dates) if d >= args.start]
            if len(indices) < 2:
                result[code] = {"skip": "窗口有效样本不足"}
                continue
            i = indices[0]
            equity = backtest.equity[i:]
            result[code] = {"first_date": backtest.dates[i], "last_date": backtest.dates[-1],
                            "ret": equity[-1] / equity[0] - 1,
                            "mdd": grid.max_drawdown(equity), "sharpe": grid.sharpe(equity),
                            "trades": sum(t.date > backtest.dates[i] for t in backtest.trades)}
    else:
        index = prices("sh000300")
        result = {"ma": funds.backtest_trend_ma(start=args.start, kline=index)
                  if index else {"skip": "缺少沪深300日线"}}
        if args.billboard:
            data = {d: rows for d, rows in read_snapshot(args.billboard).items()
                    if args.start <= d <= args.end}
            result["billboard"] = {days: funds.backtest_billboard(data, hold_days=days, load_prices=prices)
                                   for days in (1, 5, 10, 20)}
        else:
            result["billboard"] = {"skip": "未提供龙虎榜事件历史"}
        result["flows"] = (funds.backtest_fflow_pick(histories=read_snapshot(args.flows),
                                                   load_prices=prices, start=args.start, end=args.end)
                           if args.flows else {"skip": "未提供历史资金流"})
        result["holders"] = (funds.backtest_national_picks(holder_rows=read_snapshot(args.holders),
                                                         load_prices=prices, start=args.start, end=args.end)
                             if args.holders else {"skip": "未提供股东公告历史"})
    print(json.dumps({"window": [args.start, args.end], "result": result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
