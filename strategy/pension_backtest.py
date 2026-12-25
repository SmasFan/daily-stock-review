#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""养老金持仓买入胜率回测（专门针对"养老"关键词，独立于国家队合并统计）。

数据源：东财数据中心 RPT_F10_EH_FREEHOLDERS（十大流通股东，季度历史）
股票池：daily-stock-review 的 WATCHLIST_CODES + MARKET_POOL_CODES（259 只）

口径：
- 信号：季度报告期，十大流通股东中持有者名称含"养老"（基本养老保险基金等），
  相对上一季度"新进"或"增持"（持股数环比增加）为买入信号
- 收益：公告后首个可交易开盘买入，持有期末收盘退出，扣除双边费用
- 胜率：单笔收益 > 0 占比；另按日分组等权组合口径
- 基准：同期沪深300

用法:
  python3 pension_backtest.py [--hold 60] [--only-inc] [--save]
"""
import argparse
import json
import os
import sys
import time
from collections import defaultdict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(BASE_DIR))  # 项目根

from strategy.fund_strategies import fetch_holders_history, holder_events, _event_trade, _load_event_prices, _summarize
from src import data_provider as dp

PENSION_KW = ("养老",)  # 基本养老保险基金一二零五组合等


def is_pension(name):
    return name and any(k in name for k in PENSION_KW)


def fetch_benchmark():
    """沪深300 近5年日K（腾讯），用于同期基准。"""
    k = dp.fetch_index_kline("sh000300", count=1300, use_cache=True)
    if not k:
        return None
    return k


def benchmark_ret(bench, entry_date, exit_date):
    """使用与个股成交及估值完全相同的日期。"""
    if not bench or not bench.get("opens"):
        return None
    offsets = {d: i for i, d in enumerate(bench["dates"])}
    i, j = offsets.get(entry_date), offsets.get(exit_date)
    if i is None or j is None or bench["opens"][i] <= 0:
        return None
    return bench["closes"][j] / bench["opens"][i] - 1


def main():
    ap = argparse.ArgumentParser(description="养老金持仓买入胜率回测")
    ap.add_argument("--hold", type=int, default=60, help="持有交易日数（默认60≈一季度）")
    ap.add_argument("--only-inc", action="store_true", help="只看增持+新进（默认含所有持仓变化）")
    ap.add_argument("--save", action="store_true", help="结果保存到 data/pension_backtest.json")
    ap.add_argument("--limit", type=int, default=0, help="扫描股票数上限（调试用）")
    ap.add_argument("--penscan", help="用预扫描结果文件（data/pension_scan.json）限定股票范围")
    ap.add_argument("--holders", help="离线股东历史 JSON，股票代码映射到公告记录列表")
    ap.add_argument("--cache-dir", default=os.path.join(os.path.dirname(BASE_DIR), "data", "cache"))
    args = ap.parse_args()
    snapshot = None
    if args.holders:
        with open(args.holders, encoding="utf-8") as source:
            snapshot = json.load(source)

    if snapshot is not None:
        codes = list(snapshot)
    elif args.penscan:
        scan = json.load(open(args.penscan, encoding="utf-8"))
        codes = list(scan.keys())
        print(f"用预扫描文件限定 {len(codes)} 只有养老金持仓的股票", flush=True)
    else:
        from src.stock_pool import WATCHLIST_CODES, MARKET_POOL_CODES
        codes = list(dict.fromkeys(WATCHLIST_CODES + MARKET_POOL_CODES))
        if args.limit:
            codes = codes[:args.limit]
        print(f"扫描 {len(codes)} 只十大流通股东历史，筛养老金持仓…", flush=True)
    trades = []       # 全部养老金持仓（新进/增持/减持/维持）
    trades_act = []   # 仅增持+新进（主动买入信号）
    if snapshot is None:
        bench, load_prices = fetch_benchmark(), _load_event_prices
    else:
        from historical_cache import load_cached_kline
        bench = load_cached_kline("sh000300", args.cache_dir)
        load_prices = lambda code: load_cached_kline(code, args.cache_dir)
    bench_rets = []

    for c in codes:
        if snapshot is None:
            try:
                rows = fetch_holders_history(c)
            except Exception:
                continue
            time.sleep(0.05)
        else:
            rows = snapshot[c]
        for event in holder_events(rows, is_pension):
            active = event["action"] in ("新进", "增持")
            if args.only_inc and not active:
                continue
            trade = _event_trade(c, event["notice_date"], args.hold, load_prices)
            if not trade:
                continue
            bret = benchmark_ret(bench, trade["entry_date"], trade["exit_date"])
            t = {**trade, **event, "bench_ret": bret}
            trades.append(t)
            if active:
                trades_act.append(t)
                if bret is not None:
                    bench_rets.append(bret)

    print(f"\n{'='*80}")
    print(f"持有期 {args.hold} 交易日 · 仅增持/新进: {args.only_inc}")
    for label, ts in (("全部养老金持仓变化", trades), ("养老金增持/新进", trades_act)):
        if not ts:
            print(f"\n【{label}】无样本")
            continue
        r = _summarize(ts, label)
        print(f"\n【{label}】")
        print(f"  样本数: {r['trades']}")
        print(f"  胜率(单笔>0): {r['win_rate']*100:.1f}%")
        print(f"  平均收益: {r['avg_ret']*100:+.2f}%   中位: {r['median_ret']*100:+.2f}%")
        print(f"  最好: {r['best']*100:+.2f}%  最差: {r['worst']*100:+.2f}%")
        print(f"  信号日等权事件均值: {r['signal_day_avg_ret']*100:+.2f}%")
        print(f"  按日胜率: {r['signal_day_win_rate']*100:.1f}%  区间: {r['span_days']}天")
    # 超额 vs 基准
    if trades_act and bench_rets:
        avg_excess = sum(t["ret"] - t["bench_ret"] for t in trades_act if t["bench_ret"] is not None) / len(bench_rets)
        print(f"\n【超额 vs 沪深300】")
        print(f"  有基准样本: {len(bench_rets)}  平均超额: {avg_excess*100:+.2f}%")
    # 按动作细分
    by_act = defaultdict(list)
    for t in trades:
        by_act[t["action"]].append(t["ret"])
    if by_act:
        print(f"\n【按动作细分】")
        for act, rets in sorted(by_act.items()):
            wr = sum(1 for x in rets if x > 0) / len(rets)
            print(f"  {act}: {len(rets)}笔  胜率{wr*100:.1f}%  均值{sum(rets)/len(rets)*100:+.2f}%")

    if args.save:
        out = {"hold": args.hold, "trades": trades}
        path = os.path.join(os.path.dirname(BASE_DIR), "data", "pension_backtest.json")
        json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"\n已保存: {path}")


if __name__ == "__main__":
    main()
