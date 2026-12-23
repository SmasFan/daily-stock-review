#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""红利低波 · 130% 杠杆三 ETF 组合（复刻用户 2026-12-23 提供的回测图）。

规则（与图底部说明逐条对应）：
  · 标的：515080 中证红利ETF招商 / 515450 红利低波50ETF南方 / 512890 红利低波ETF华泰柏瑞
  · 三只各 1/3 资金，日度再平衡
  · 单只目标上限 130%/3 = 43.3% 总资金；组合总仓位上限 130%
  · 仓位 >100% 的部分按 5% 年化计息（融资），闲置现金按 1% 年化
  · 回测不计交易费用；模拟盘按 ETF 单边 0.08% 计

图口径（2021-01 ~ 2026-11）：
  杠杆组合 +130.6% / 年化 +15.26% / MDD -12.8% / Sharpe 1.45
  无杠杆   +95.8%  / 年化 +12.10% / MDD  -9.9% / Sharpe 1.50
  50/50 指数 +75.7% / 年化 +10.06% / MDD -17.0% / Sharpe 0.72

本机复刻写在 meta.backtest.local，与图口径并列展示，不混用。

命令：
  python3 sim_dividend_lev.py --backtest        # 本机回测并写回账本
  python3 sim_dividend_lev.py --init --replay  # 从 2021 年回放建账
  python3 sim_dividend_lev.py --intraday        # 盘中巡检（14:50 后日度再平衡）
  python3 sim_dividend_lev.py --status
"""
import argparse
from datetime import datetime
import json
import math
import os
import statistics
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "src"))
DATA_DIR = os.path.join(BASE_DIR, "data")
STATE = os.path.join(DATA_DIR, "sim_dividend_lev.json")

POOL = [
    ("515080", "中证红利ETF招商"),
    ("515450", "红利低波50ETF南方"),
    ("512890", "红利低波ETF华泰柏瑞"),
]
CODES = [c for c, _ in POOL]
NAMES = dict(POOL)

TARGET_GROSS = 1.30
PER_ET_CAP = TARGET_GROSS / 3          # 43.3%
FIN_RATE = 0.05
CASH_RATE = 0.01
FEE = 0.0008                           # 模拟盘单边费用（回测图口径为 0）
REBAL_HM = "14:50"                     # 每日再平衡时点，避开开盘动量段
START_CASH = 100000.0

CHART_BACKTEST = {
    "window": "2021-01 ~ 2026-11",
    "lev": {"total": 1.306, "ann": 0.1526, "mdd": -0.128, "sharpe": 1.45},
    "nolev": {"total": 0.958, "ann": 0.1210, "mdd": -0.099, "sharpe": 1.50},
    "idx5050": {"total": 0.757, "ann": 0.1006, "mdd": -0.170, "sharpe": 0.72},
    "excess_pp": 54.9,
    "excess_ann_pp": 5.20,
    "avg_gross": 0.58,
    "end_gross": 0.39,
    "rule": ("三只 ETF 各 1/3 资金，日度再平衡；单只上限 130%（占总资金 43.3%），"
             "所有建/加/减仓目标 ×1.3；仓位 >100% 部分按 5% 年化计息，闲置现金按 1%；不计费用。"),
}


def now_ts():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def today():
    return time.strftime("%Y-%m-%d")


def load():
    if not os.path.exists(STATE):
        return None
    with open(STATE, "r", encoding="utf-8") as f:
        return json.load(f)


def save(st):
    st["meta"]["updated"] = now_ts()
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def new_state():
    return {
        "meta": {
            "created": now_ts(), "updated": now_ts(),
            "label": "红利低波 130% 杠杆组合",
            "start_cash": START_CASH,
            "target_gross": TARGET_GROSS, "per_et_cap": PER_ET_CAP,
            "fin_rate": FIN_RATE, "cash_rate": CASH_RATE, "fee": FEE,
            "rebal_hm": REBAL_HM,
            "pool": [{"code": c, "name": n, "weight": 1.0 / 3} for c, n in POOL],
            "backtest": {"chart": CHART_BACKTEST, "local": {}},
            "note": CHART_BACKTEST["rule"],
        },
        "cash": START_CASH,
        "positions": [],
        "plan": [],
        "trades": [],
        "equity_curve": [],
        "rebal_date": "",
        "log": [],
    }


def log(st, msg):
    st["log"].append({"ts": now_ts(), "msg": msg})
    st["log"] = st["log"][-400:]


def daily_closes(code, count=1500):
    from src import data_provider as dp
    k = dp.fetch_daily_kline_long(code, count=count, use_cache=True) or {}
    return list(k.get("dates") or []), [float(x) for x in (k.get("closes") or [])]


def fetch_quotes():
    from src import data_provider as dp
    return dp.fetch_quotes(CODES) or {}


def position_of(st, code):
    return next((p for p in st["positions"] if p["code"] == code), None)


def equity(st, prices=None):
    prices = prices or {}
    return st["cash"] + sum(p["shares"] * prices.get(p["code"], p.get("last") or p["avg"])
                            for p in st["positions"])


def gross_of(st, prices=None):
    prices = prices or {}
    val = sum(p["shares"] * prices.get(p["code"], p.get("last") or p["avg"]) for p in st["positions"])
    eq = st["cash"] + val
    return val / eq if eq > 0 else 0.0


def daily_carry(gross, eq):
    """日度持有成本：>100% 部分的融资利息 - 闲置现金收益（正数=净支出）。"""
    over = max(0.0, gross - 1.0) * eq
    idle = max(0.0, 1.0 - gross) * eq
    return (over * FIN_RATE - idle * CASH_RATE) / 365.0


def rebalance(st, prices, date, hms, fee=FEE):
    """把三只调回 权益/3×1.3；返回 (买卖笔数, 总仓位)。"""
    eq = equity(st, prices)
    if eq <= 0:
        return 0, 0.0
    target = eq / len(POOL) * TARGET_GROSS
    # 融资额度：总持仓市值上限 TARGET_GROSS×权益，现金允许为负（融资负债）。
    max_gross = TARGET_GROSS * eq
    rows = []
    for code, name in POOL:
        px = prices.get(code)
        if not px:
            continue
        pos = position_of(st, code)
        cur = pos["shares"] * px if pos else 0.0
        rows.append((cur - target, code, name, px, pos))
    rows.sort(reverse=True)
    acts = 0
    for diff, code, name, px, pos in rows:
        if diff > 0 and pos and pos["shares"] > 0:
            if diff >= pos["shares"] * px:
                shares = pos["shares"]
            else:
                shares = int(diff / px)
            if shares <= 0:
                continue
            proceeds = shares * px * (1 - fee)
            st["cash"] += proceeds
            pnl = proceeds - shares * pos["avg"] * (1 + fee)
            st["trades"].append({"action": "sell", "ts": "%s %s" % (date, hms), "code": code,
                                 "name": name, "price": round(px, 4), "shares": shares,
                                 "pnl": round(pnl, 2), "reason": "日度再平衡"})
            pos["shares"] -= shares
            pos["last"] = px
            if pos["shares"] <= 0:
                st["positions"].remove(pos)
            acts += 1
        elif diff < 0:
            need = -diff
            shares = int(need / (px * (1 + fee)))
            cost = shares * px * (1 + fee)
            room = max(0.0, max_gross - sum(p["shares"] * prices.get(p["code"], p["last"])
                                            for p in st["positions"]))
            # 现金为正时可叠加现金；现金已为负（已用融资）时只能再用剩余融资额度。
            budget = room + max(0.0, st["cash"])
            if cost > budget:
                shares = int(budget / (px * (1 + fee)))
                cost = shares * px * (1 + fee)
            if shares <= 0:
                continue
            st["cash"] -= cost
            pos = position_of(st, code)
            if pos is None:
                pos = {"code": code, "name": name, "shares": 0, "avg": 0.0,
                       "last": px, "last_chg": None, "buy_date": date}
                st["positions"].append(pos)
            pos["avg"] = (pos["avg"] * pos["shares"] + px * shares) / (pos["shares"] + shares)
            pos["shares"] += shares
            pos["last"] = px
            st["trades"].append({"action": "buy", "ts": "%s %s" % (date, hms), "code": code,
                                 "name": name, "price": round(px, 4), "shares": shares,
                                 "amount": round(cost, 2), "reason": "日度再平衡"})
            acts += 1
    return acts, gross_of(st, prices)


def metrics(curve):
    """curve: [(date, equity)] → 累计/年化/MDD/Sharpe（日度口径）。"""
    if len(curve) < 3:
        return {}
    eqs = [e for _, e in curve]
    rets = [eqs[i] / eqs[i - 1] - 1 for i in range(1, len(eqs))]
    peak, mdd = eqs[0], 0.0
    for e in eqs:
        peak = max(peak, e)
        mdd = max(mdd, (peak - e) / peak)
    n = len(rets)
    ann = (eqs[-1] / eqs[0]) ** (252 / n) - 1 if n else 0
    sd = statistics.stdev(rets) if n > 2 else 0
    sharpe = (statistics.mean(rets) - 0.01 / 252) / sd * math.sqrt(252) if sd else 0
    return {"total": eqs[-1] / eqs[0] - 1, "ann": ann, "mdd": -mdd, "sharpe": sharpe}


def backtest(verbose=True):
    data = {}
    for code in CODES:
        d, c = daily_closes(code, 1500)
        data[code] = dict(zip(d, c))
    dates = sorted(set.intersection(*[set(data[c]) for c in CODES]))
    dates = [d for d in dates if d >= "2021-01-01"]
    curves = {1.0: [], 1.3: []}
    for lev in (1.0, 1.3):
        eq = 1.0
        for i, d in enumerate(dates):
            if i == 0:
                curves[lev].append((d, eq))
                continue
            prev = dates[i - 1]
            r = sum(data[c][d] / data[c][prev] - 1 for c in CODES) / 3
            eq *= 1 + lev * r
            eq -= daily_carry(lev, eq)
            curves[lev].append((d, eq))

    # 50/50 指数代理：515080（中证红利）+ 515450（红利低波50）等权、日度再平衡、无杠杆
    from src import data_provider as dp
    idx = {}
    for code in ("515080", "515450"):
        k = dp.fetch_daily_kline_long(code, count=1500) or {}
        idx[code] = dict(zip(k.get("dates") or [], k.get("closes") or []))
    idx_dates = [d for d in dates if d in idx["515080"] and d in idx["515450"]]
    eq = 1.0
    curve_idx = []
    for i, d in enumerate(idx_dates):
        if i == 0:
            curve_idx.append((d, eq))
            continue
        p = idx_dates[i - 1]
        r = (idx["515080"][d] / idx["515080"][p] - 1
             + idx["515450"][d] / idx["515450"][p] - 1) / 2
        eq *= 1 + r
        curve_idx.append((d, eq))

    out = {
        "window": "%s ~ %s" % (dates[0], dates[-1]),
        "lev": metrics(curves[1.3]),
        "nolev": metrics(curves[1.0]),
        "idx5050": metrics(curve_idx),
        "days": len(dates),
        "rule": "本机日度净值口径；含 5% 融资、1% 闲置利息；不含交易费用；指数代理=515080+515450 等权。",
    }
    if verbose:
        for k, name in (("lev", "130% 杠杆"), ("nolev", "无杠杆"), ("idx5050", "50/50指数")):
            m = out[k]
            print("%-10s %+7.1f%%  年化 %5.2f%%  MDD %5.1f%%  Sharpe %.2f" % (
                name, m.get("total", 0) * 100, m.get("ann", 0) * 100,
                m.get("mdd", 0) * 100, m.get("sharpe", 0)))
    return out


def replay(st, verbose=True):
    """从 2021-01-04 逐日回放：每天 14:50 再平衡，生成净值曲线与持仓。"""
    data = {}
    for code in CODES:
        d, c = daily_closes(code, 1500)
        data[code] = dict(zip(d, c))
    dates = sorted(set.intersection(*[set(data[c]) for c in CODES]))
    dates = [d for d in dates if d >= "2021-01-01"]
    st["positions"], st["trades"], st["equity_curve"] = [], [], []
    st["cash"] = START_CASH
    for i, d in enumerate(dates):
        prices = {c: data[c][d] for c in CODES}
        if i:
            st["cash"] -= daily_carry(gross_of(st, prices), equity(st, prices))
        rebalance(st, prices, d, "14:50", fee=0.0)
        st["equity_curve"].append({"date": d, "equity": round(equity(st, prices), 2),
                                   "cash": round(st["cash"], 2),
                                   "gross": round(gross_of(st, prices), 4)})
    if len(dates) >= 2:
        last, prev = dates[-1], dates[-2]
        for p in st["positions"]:
            p["last"] = data[p["code"]][last]
            p["last_chg"] = round((data[p["code"]][last] / data[p["code"]][prev] - 1) * 100, 2)
    st["trades"] = st["trades"][-300:]
    st["rebal_date"] = today()
    refresh_plan(st, {c: data[c][dates[-1]] for c in CODES})
    st["meta"]["backtest"]["local"] = metrics(
        [(x["date"], x["equity"]) for x in st["equity_curve"]])
    if verbose:
        eq = equity(st)
        print("回放 %d 天：净值 %.2f（%+.2f%%，年化 %.2f%%，MDD %.1f%%），持仓 %d 只，仓位 %.0f%%" % (
            len(dates), eq, (eq / START_CASH - 1) * 100,
            st["meta"]["backtest"]["local"].get("ann", 0) * 100,
            st["meta"]["backtest"]["local"].get("mdd", 0) * 100,
            len(st["positions"]), gross_of(st) * 100))
    return st


def refresh_plan(st, prices=None, quotes=None):
    quotes = quotes or {}
    prices = prices or {}
    eq = equity(st, prices)
    target = eq / len(POOL) * TARGET_GROSS if eq else 0
    plan = []
    for code, name in POOL:
        px = prices.get(code) or (quotes.get(code) or {}).get("price")
        pos = position_of(st, code)
        cur = pos["shares"] if pos else 0
        tgt_sh = int(target / px) if px else 0
        plan.append({
            "code": code, "name": name, "last": px,
            "chg": (quotes.get(code) or {}).get("change"),
            "shares": cur, "target_shares": tgt_sh,
            "target_value": round(target, 2),
            "delta": tgt_sh - cur,
            "status": "full" if cur >= tgt_sh * 0.98 else "wait",
        })
    st["plan"] = plan
    return plan


def in_session(now=None):
    """A 股交易时段；非交易时段只刷行情、不计息、不再平衡。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return ("09:15" <= hm <= "11:35") or ("12:55" <= hm <= "15:05")


def intraday(st):
    date, hms = today(), time.strftime("%H:%M:%S")
    quotes = fetch_quotes()
    prices = {c: float(q["price"]) for c, q in quotes.items() if q.get("price")}
    for p in st["positions"]:
        px = prices.get(p["code"])
        if px:
            p["last"] = px
            p["last_chg"] = (quotes.get(p["code"]) or {}).get("change")
    n = 0
    if not prices:
        return equity(st)
    curve = st["equity_curve"]
    # 每天首次巡检扣当日融资利息 / 闲置现金收益（按当前仓位）
    if not curve or curve[-1]["date"] != date:
        st["cash"] -= daily_carry(gross_of(st, prices), equity(st, prices))
    if in_session() and hms[:5] >= REBAL_HM and st.get("rebal_date") != date:
        n, g = rebalance(st, prices, date, hms)
        st["rebal_date"] = date
        log(st, "日度再平衡 %d 笔，仓位 %.0f%%" % (n, g * 100))
    refresh_plan(st, prices, quotes)
    eq = equity(st, prices)
    pt = {"date": date, "equity": round(eq, 2), "cash": round(st["cash"], 2),
          "gross": round(gross_of(st, prices), 4)}
    if curve and curve[-1]["date"] == date:
        curve[-1] = pt
    else:
        curve.append(pt)
    st["equity_curve"] = curve[-900:]
    return eq


def status(st):
    eq = equity(st)
    print("=== %s %s ===" % (st["meta"].get("label"), st["meta"]["updated"]))
    print("净值 %.2f（%+.2f%%） 现金 %.2f 持仓 %d 只 仓位 %.0f%%" % (
        eq, (eq / st["meta"]["start_cash"] - 1) * 100, st["cash"],
        len(st["positions"]), gross_of(st) * 100))
    for p in st["positions"]:
        px = p.get("last") or p["avg"]
        print("  %s %-22s %8d股 成本%.3f 现价%.3f 浮盈%+6.2f%%" % (
            p["code"], p["name"], p["shares"], p["avg"], px, (px / p["avg"] - 1) * 100))


def main():
    ap = argparse.ArgumentParser(description="红利低波 130% 杠杆组合")
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--replay", action="store_true")
    ap.add_argument("--intraday", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()
    st = load()
    if args.init or st is None:
        st = new_state()
        print("新建账本:", STATE)
    # 巡检自愈：账本缺失/没有历史曲线时先回放，避免从今天起凭空建仓。
    if args.intraday and len(st.get("equity_curve") or []) < 10:
        replay(st, verbose=False)
        print("账本无历史，已自动回放建账")
    if args.backtest:
        st["meta"]["backtest"]["local"] = backtest()
        save(st)
        return
    if args.replay:
        replay(st)
    if args.intraday:
        intraday(st)
    if args.status:
        status(st)
    if args.intraday or args.init or args.replay:
        save(st)
        print("已保存:", STATE)


if __name__ == "__main__":
    main()
