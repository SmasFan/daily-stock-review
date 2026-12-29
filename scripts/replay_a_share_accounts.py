#!/usr/bin/env python3
"""离线比较七个 A 股模拟账户。输入为本地行情缓存和修复前四个模块。"""
import argparse
from bisect import bisect_left, bisect_right
from contextlib import ExitStack, redirect_stdout
from datetime import date, datetime
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sim_live
import sim_dividend
import sim_dividend_lev
import sim_sprint
from src import analyzer
from src import sim_execution as execution
from scripts.backtest_sprint import _idx_metrics_at

MODULES = (sim_live, sim_dividend, sim_dividend_lev, sim_sprint)
COLUMNS = ("dates", "opens", "closes", "highs", "lows", "volumes")
REBALANCE_MODES = ("daily", "weekly", "monthly", "deviation")
SLIPPAGE = 0.0003


def baseline_modules(directory):
    modules = []
    for module in MODULES:
        spec = importlib.util.spec_from_file_location(f"baseline_{module.__name__}",
                                                      directory / f"{module.__name__}.py")
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        modules.append(loaded)
    return modules


def read_bars(cache, code):
    pattern = f"kline_idx_{code}_*.json" if not code.isdigit() else f"kline_long_{code}_*.json"
    best = None
    for path in [cache / f"kline_{code}.json", *cache.glob(pattern)]:
        try:
            bars = json.loads(path.read_text())
            if not all(len(bars[key]) == len(bars["dates"]) for key in COLUMNS):
                continue
            if not bars["dates"]:
                continue
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if best is None or (bars["dates"][-1], len(bars["dates"])) > (
                best["dates"][-1], len(best["dates"])):
            best = bars
    return best


def quotes_at(bars, names, day, hms, column):
    quotes = {}
    for code, series in bars.items():
        idx = bisect_left(series["dates"], day)
        if not idx or idx == len(series["dates"]) or series["dates"][idx] != day:
            continue
        px, previous = series[column][idx], series["closes"][idx - 1]
        open_px = series["opens"][idx]
        volume = series["volumes"][idx]
        if not px or not previous or not open_px or not volume:
            continue
        quotes[code] = {"price": px, "prevClose": previous, "open": open_px,
                        "name": names[code], "volume": volume, "low": px, "high": px,
                        "change": (px / previous - 1) * 100, "quote_time": f"{day} {hms}"}
    return quotes


def review_at(bars, universe, day):
    items = []
    for code, meta in universe.items():
        series = bars.get(code)
        if not series:
            continue
        end = bisect_right(series["dates"], day)
        if end < 61 or series["dates"][end - 1] != day:
            continue
        # 切片先截掉当日之后的数据，防止指标引入未来样本。
        columns = [series[key][max(0, end - 230):end] for key in COLUMNS]
        result = analyzer.analyze_stock(meta["name"], *columns, code)
        if result:
            items.append({**result.to_dict(), "code": code, "sector": meta.get("sector")})
    breadth = 100 * sum((it.get("change_pct") or 0) > 0 for it in items) / max(1, len(items))
    return {"generatedAt": f"{day} 15:40:00", "items": items,
            "temperature": {"breadth": breadth}}


def full_pool_scan(module, state, quotes, review, day, prior, hms, fixed, gate):
    context = {it["code"]: it for it in review["items"]}
    for _, account, cfg in module.all_books(state, "all"):
        kwargs = {"prior": prior} if fixed else {}
        sells, buys, _ = module._probe_account("all", account, cfg, quotes, day, hms,
                                                context, live_gate=gate, **kwargs)
        if gate == "block":
            buys = []
        module._apply_account("all", account, cfg, quotes, day, hms, sells, buys, {})


def dividend_scan(module, state, quotes, bars, day, hms, fixed):
    for code in module.CODES:
        q = quotes.get(code)
        if not q:
            continue
        series = bars[code]
        end = bisect_left(series["dates"], day)
        lv = module.levels(series["closes"][max(0, end - 60):end])
        if lv:
            kwargs = {}
            if fixed:
                kwargs = {"allow_buy": execution.can_fill(code, q, day, hms, "buy"),
                          "allow_sell": execution.can_fill(code, q, day, hms, "sell")}
            module.step(state, code, q["price"], lv, day, hms, **kwargs)


def rebalance_due(module, state, prices, day, mode, deviation):
    previous = state.get("rebal_date")
    if not previous or mode == "daily":
        return True
    current = date.fromisoformat(day)
    last = date.fromisoformat(previous)
    if mode == "weekly":
        return current.isocalendar()[:2] != last.isocalendar()[:2]
    if mode == "monthly":
        return (current.year, current.month) != (last.year, last.month)
    equity = module.equity(state, prices)
    if equity <= 0:
        return False
    target = module.TARGET_GROSS / len(module.CODES)
    weights = {p["code"]: p["shares"] * prices[p["code"]] / equity for p in state["positions"]}
    return any(abs(weights.get(code, 0) - target) >= deviation for code in module.CODES)


def etf_close(module, state, quotes, day, mode, deviation, fixed):
    prices = {code: quotes[code]["price"] for code in module.CODES if code in quotes}
    if len(prices) != len(module.CODES):
        return None
    state["cash"] -= module.daily_carry(module.gross_of(state, prices), module.equity(state, prices))
    if rebalance_due(module, state, prices, day, mode, deviation):
        # 相同的千分之 0.3 单边滑点成本并入每笔费率，兼容修复前的接口。
        kwargs = {"quotes": quotes} if fixed else {}
        module.rebalance(state, prices, day, "15:00:00", fee=module.FEE + SLIPPAGE, **kwargs)
        state["rebal_date"] = day
    for pos in state["positions"]:
        pos["last"] = prices[pos["code"]]
    return module.equity(state, prices)


def replay(modules, bars, names, indices, days, reviews, session_before, fixed, deviation, starts):
    live, dividend, etf, sprint = modules
    state = live.new_state()
    dividend_state, sprint_state = dividend.new_state(), sprint.new_state()
    etfs = {mode: etf.new_state() for mode in (REBALANCE_MODES if fixed else ("daily",))}
    def account_start(key):
        # 红利池单独 10 万本金（2026-12-25），其余 A 股账户 2 万
        return dividend.RULE["start_cash"] if key == "dividend" else starts

    curves = {key: [(session_before[days[0]], account_start(key))] for key in
              (*live.REAL_ACCOUNTS, "mix", "dividend", "sprint", *(f"etf_{mode}" for mode in etfs))}
    latest_quotes = {}
    stamp = f"{days[0]} 09:30:00"
    macro_gate = "open"
    with TemporaryDirectory(prefix="dsr-offline-") as temporary, ExitStack() as stack:
        workdir = Path(temporary)
        for module in (live, sprint):
            stack.enter_context(patch.object(module, "DATA_DIR", str(workdir)))
        stack.enter_context(patch.object(live, "load_json", return_value={}))
        stack.enter_context(patch.object(live, "load_external", return_value={}))
        stack.enter_context(patch.object(sprint, "_quote",
                                        side_effect=lambda codes: {c: latest_quotes[c]
                                                                   for c in codes if c in latest_quotes}))
        stack.enter_context(patch.object(sprint, "_gate", side_effect=lambda: (macro_gate, "离线行情")))
        stack.enter_context(patch.object(sprint, "_ctx", return_value={}))
        stack.enter_context(patch.object(sprint, "_ext_score", return_value=0))
        stack.enter_context(patch.object(sprint, "_news_avoid", return_value=set()))
        stack.enter_context(patch.object(sprint, "_llm_gate", None))
        stack.enter_context(patch.object(sprint, "save"))
        stack.enter_context(patch.object(sprint, "now_ts", side_effect=lambda: stamp))
        stack.enter_context(patch.object(execution, "now_cn", side_effect=lambda: datetime.fromisoformat(stamp)))
        stack.enter_context(patch.object(execution, "previous_session", side_effect=session_before.get))
        if not fixed:
            # 旧冲刺盘通过 time.strftime 读时钟。替换模块引用，避免影响其他模块。
            from types import SimpleNamespace
            stack.enter_context(patch.object(sprint, "time", SimpleNamespace(
                strftime=lambda fmt: datetime.fromisoformat(stamp).strftime(fmt))))
        calendar = "sh000001"
        growth = "sz399006"
        original_gate = live.market_gate

        def offline_gate(review, state=None, date=None, **kwargs):
            asof = (review.get("generatedAt") or stamp)[:10]
            return original_gate(review, state=state, date=date,
                                 sh=_idx_metrics_at(indices[calendar], asof),
                                 cyb=_idx_metrics_at(indices[growth], asof))

        stack.enter_context(patch.object(live, "market_gate", side_effect=offline_gate))
        for day in days:
            prior = session_before[day]
            review = reviews[prior]
            live.make_plan(state, review, prior, "all", skip_llm=True, log=False)
            macro_gate, _ = offline_gate(review, date=day)
            if fixed:
                (workdir / "review_data.json").write_text(json.dumps(review))
                stamp = f"{day} 09:25:00"
                sprint.auto_pick(sprint_state)
            for hms, column in (("09:30:00", "opens"), ("15:00:00", "closes")):
                stamp = f"{day} {hms}"
                latest_quotes = quotes_at(bars, names, day, hms, column)
                full_pool_scan(live, state, latest_quotes, review, day, prior, hms, fixed, macro_gate)
                dividend_scan(dividend, dividend_state, latest_quotes, bars, day, hms, fixed)
                sprint.do_scan(sprint_state)
            if not fixed:
                # 旧流程用当日收盘信号并在盘后按收盘快照买入。
                current = reviews[day]
                macro_gate, _ = offline_gate(current, date=day)
                (workdir / "review_data.json").write_text(json.dumps(current))
                stamp = f"{day} 15:40:00"
                sprint.auto_pick(sprint_state)
            for key, account, _ in live.all_books(state, "all"):
                for pos in account["positions"]:
                    q = latest_quotes.get(pos["code"])
                    if q:
                        pos["last_close"] = q["price"]
                equity = live.equity_of(account)
                account["equity_curve"].append({"date": day, "equity": equity})
                curves[key].append((day, equity))
            dividend.snapshot_curve(dividend_state, day)
            curves["dividend"].append((day, dividend.equity(dividend_state)))
            curves["sprint"].append((day, sprint.equity(sprint_state)))
            for mode, account in etfs.items():
                equity = etf_close(etf, account, latest_quotes, day, mode, deviation, fixed)
                curves[f"etf_{mode}"].append((day, equity if equity is not None else etf.equity(account)))
    trades = {key: account["trades"] for key, account, _ in live.all_books(state, "all")}
    trades.update(dividend=dividend_state["trades"], sprint=sprint_state["trades"])
    trades.update({f"etf_{mode}": account["trades"] for mode, account in etfs.items()})
    results = {}
    for key, curve in curves.items():
        stats = etf.metrics(curve)
        stats["trades"] = len(trades[key])
        stats["buys"] = sum(t["action"] == "buy" for t in trades[key])
        stats["turnover"] = sum(t["price"] * t["shares"] for t in trades[key]) / account_start(key)
        results[key] = stats
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--days", type=int, default=120)
    parser.add_argument("--end", help="最后交易日（默认取两只焚决 ETF 和上证指数共同覆盖期）")
    parser.add_argument("--deviation", type=float, default=0.05, help="焚决单只权重偏离阈值")
    args = parser.parse_args()
    if args.days < 2 or not 0 < args.deviation < 0.5:
        parser.error("--days 至少为 2，--deviation 应在 0 至 0.5 之间")
    cache = args.data / "cache"
    review = json.loads((args.data / "review_data.json").read_text())
    universe = {it["code"]: it for it in review["items"] if it.get("code")}
    names = {code: it["name"] for code, it in universe.items()}
    names.update(dict(sim_dividend.POOL))
    names.update(dict(sim_dividend_lev.POOL))
    bars = {code: series for code in names if (series := read_bars(cache, code))}
    indices = {code: read_bars(cache, code) or {"dates": []} for code in ("sh000001", "sz399006")}
    required = [indices["sh000001"], *(bars.get(c, {"dates": []}) for c in sim_dividend_lev.CODES)]
    if any(len(series["dates"]) < 3 for series in required):
        parser.error("本地缓存缺少上证指数或焚决 ETF 日线")
    end = min(series["dates"][-1] for series in required)
    if args.end:
        end = min(end, args.end)
    calendar = indices["sh000001"]["dates"]
    sessions = [day for day in calendar if day <= end][-args.days - 1:]
    if len(sessions) < 3:
        parser.error("指定区间的本地行情交易日不足")
    days, session_before = sessions[1:], dict(zip(sessions[1:], sessions[:-1]))
    # 在同一进程中运行旧版与新版，确保输入各日完全相同。
    reviews = {day: review_at(bars, universe, day) for day in sessions}
    if not any(review["items"] for review in reviews.values()):
        parser.error("本地缓存缺少足够的选股历史")
    baseline = baseline_modules(args.baseline)
    # 同一本金口径：红利池基线也用当前 10 万，其余账户仍是 2 万
    baseline[1].RULE["start_cash"] = sim_dividend.RULE["start_cash"]
    with open("/dev/null", "w") as sink, redirect_stdout(sink):
        before = replay(baseline, bars, names, indices, days,
                        reviews, session_before, False, args.deviation, 20000.0)
        after = replay(MODULES, bars, names, indices, days, reviews,
                       session_before, True, args.deviation, 20000.0)
    print(json.dumps({
        "start": days[0], "end": days[-1], "sessions": len(days),
        "universe": len(universe), "cached_universe": len(set(universe) & bars.keys()),
        "start_cash": 20000, "dividend_start_cash": sim_dividend.RULE["start_cash"],
        "deviation": args.deviation, "etf_slippage_per_side": SLIPPAGE,
        "method": "当前复盘池和本地前复权日线；以开盘/收盘两次观测近似盘中成交；"
                  "无历史 LLM、资金流、外部因子与委托簿；旧冲刺保留当日收盘信号按当日收盘价成交；"
                  "周/月调仓在新周期首个有行情的交易日。",
        "before": before, "after": after,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
