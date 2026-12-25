#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""焚决 · 515450/512890 红利低波各半、无杠杆日度再平衡。

2026-12-24 起从三 ETF 130% 杠杆实测口径切换为图中「最稳备选」：
515450 红利低波50ETF南方 + 512890 红利低波ETF华泰柏瑞，各 50%，满仓无杠杆，
每日 14:50 日度再平衡。旧三 ETF 图口径保留在回测审计中作历史对照。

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
import json
import math
import os
import statistics
import sys

from src import sim_execution as ex

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "src"))
DATA_DIR = os.path.join(BASE_DIR, "data")
STATE = os.path.join(DATA_DIR, "sim_dividend_lev.json")

CORE_POOL = [
    ("515080", "中证红利ETF招商"),
    ("515450", "红利低波50ETF南方"),
    ("512890", "红利低波ETF华泰柏瑞"),
]
POOL = [
    ("515450", "红利低波50ETF南方"),
    ("512890", "红利低波ETF华泰柏瑞"),
]
CODES = [c for c, _ in POOL]
NAMES = dict(POOL)
HIST_CODES = [c for c, _ in CORE_POOL]

TARGET_GROSS = 1.00
PER_ET_CAP = TARGET_GROSS / len(POOL)
FIN_RATE = 0.0
CASH_RATE = 0.01
FEE = 0.0008                           # 模拟盘单边费用（回测图口径为 0）
REBAL_HM = "14:50"                     # 每日再平衡时点，避开开盘动量段
START_CASH = 20000.0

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

# 图顶部三条策略的逐条核对（2026-12-23 用户要求）。
# 结论：三条线风险指标都被同一套平滑/低频口径压扁（MDD 约 ×0.5、Sharpe 约 ×2），
# 但收益仍按满仓日度复利，属于收益与风险不同源；50/50 基准的收益也对不上。
CHART_AUDIT = {
    "lev": {
        "line": "杠杆组合 +130.6% / 15.26% / -12.8% / 1.45",
        "total": "对得上：本机 +131.1% vs 图 +130.6%",
        "risk": "对不上：本机 MDD -24.9%、Sharpe 0.73，图 -12.8%、1.45（MDD 压到 0.51 倍、Sharpe 放大 1.9 倍）",
        "gross": "对不上：恒定 130% 满仓，图均仓 58%、期末 39%",
    },
    "nolev": {
        "line": "无杠杆组合 +95.8% / 12.10% / -9.9% / 1.50",
        "total": "也对不上：本机 +104.4% vs 图 +95.8%（差 8.6pp，不只是风险口径）",
        "risk": "对不上：本机 MDD -19.1%、Sharpe 0.76（MDD 压到 0.52 倍、Sharpe 放大 2.0 倍）",
        "gross": "无杠杆满仓 100%，图未单独给无杠杆仓位",
    },
    "idx5050": {
        "line": "50/50 指数 +75.7% / 10.06% / -17.0% / 0.72",
        "total": "对不上：本机 515080+515450 等权 +112.0% vs 图 +75.7%（差 36.3pp）",
        "risk": "最接近：本机 MDD -20.8% vs 图 -17.0%、Sharpe 0.76 vs 0.72；这条才像真实日度口径",
        "gross": "无杠杆 100%",
    },
    "cross": (
        "三条线同源：图内杠杆/无杠杆 MDD 比 1.293≈1.30、Sharpe 比 0.97≈1.00，"
        "说明杠杆线只是无杠杆净值 ×1.3，风险指标却一起被压扁；"
        "而 50/50 是唯一风险指标接近真实的线。"
        "按图自报年化/Sharpe 反推隐含波动：杠杆 9.83%、无杠杆 7.40%，"
        "三 ETF 等权实际日度波动 17.31%（130% 仓 22.50%、58% 仓 10.04%），"
        "只有 58% 仓位能解释杠杆线 Sharpe，但那样收益只有约 +59%，达不到 +130.6%。"
        "结论：图的收益层用满仓日度复利、风险层用约 58% 仓或平滑净值，属混合口径，三条线都不宜直接采信。"
    ),
}


def now_ts():
    return ex.now_cn().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return now_ts()[:10]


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
            "label": "焚决",
            "start_cash": START_CASH,
            "target_gross": TARGET_GROSS, "per_et_cap": PER_ET_CAP,
            "fin_rate": FIN_RATE, "cash_rate": CASH_RATE, "fee": FEE,
            "rebal_hm": REBAL_HM,
            "pool": [{"code": c, "name": n, "weight": 1.0 / len(POOL)} for c, n in POOL],
            "backtest": {"chart": CHART_BACKTEST, "local": {}},
            "no_autoreplay": True,
            "note": "515450 与 512890 各 50%，满仓无杠杆，每日 14:50 日度再平衡；模拟盘单边费用 0.08%。",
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


def fetch_quotes(codes=None):
    from src import data_provider as dp
    return dp.fetch_quotes(codes or CODES, execution=True) or {}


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


def rebalance(st, prices, date, hms, fee=FEE, *, quotes=None, slippage=0.0):
    """把当前池调回等权目标；返回 (买卖笔数, 总仓位)。"""
    eq = equity(st, prices)
    if eq <= 0:
        return 0, 0.0
    target = eq / len(POOL) * TARGET_GROSS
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
            if quotes is not None and not ex.can_fill(code, quotes.get(code), date, hms, "sell"):
                continue
            shares = ex.sell_quantity(pos, date, int(diff / px), st["trades"])
            if shares <= 0:
                continue
            fill = px * (1 - slippage)
            proceeds = shares * fill * (1 - fee)
            st["cash"] += proceeds
            pnl = proceeds - shares * pos["avg"] * (1 + fee)
            st["trades"].append({"action": "sell", "ts": "%s %s" % (date, hms), "code": code,
                                 "name": name, "price": round(fill, 4), "shares": shares,
                                 "pnl": round(pnl, 2), "reason": "日度再平衡"})
            pos["shares"] -= shares
            pos["last"] = px
            if pos["shares"] <= 0:
                st["positions"].remove(pos)
            acts += 1
        elif diff < 0:
            if quotes is not None and not ex.can_fill(code, quotes.get(code), date, hms, "buy"):
                continue
            fill = px * (1 + slippage)
            marked = sum(p["shares"] * prices.get(p["code"], p["last"]) for p in st["positions"])
            room = max(0.0, max_gross - marked)
            financing = max(0.0, TARGET_GROSS - 1) * eq
            budget = min(-diff, room, st["cash"] + financing)
            shares = ex.buy_quantity(code, fill, budget, fee)
            if shares <= 0:
                continue
            cost = shares * fill * (1 + fee)
            st["cash"] -= cost
            pos = position_of(st, code)
            if pos is None:
                pos = {"code": code, "name": name, "shares": 0, "avg": 0.0,
                       "last": px, "last_chg": None, "buy_date": date}
                st["positions"].append(pos)
            pos["avg"] = (pos["avg"] * pos["shares"] + fill * shares) / (pos["shares"] + shares)
            ex.lock_buy(pos, date, shares)
            pos["shares"] += shares
            pos["last"] = px
            st["trades"].append({"action": "buy", "ts": "%s %s" % (date, hms), "code": code,
                                 "name": name, "price": round(fill, 4), "shares": shares,
                                 "amount": round(cost, 2), "reason": "日度再平衡"})
            acts += 1
    return acts, gross_of(st, prices)


def migrate_strategy(st, prices, date, hms, *, quotes=None):
    """把旧三 ETF 账本按当前市价换到新池，保留连续权益与历史。"""
    old = [x.get("code") for x in (st.get("meta", {}).get("pool") or [])]
    if old == CODES:
        return False
    needed = {p["code"] for p in st.get("positions", [])} | set(CODES)
    if any(not prices.get(code) for code in needed):
        return False
    if any(ex.sellable(pos, date, st["trades"]) < pos["shares"]
           or (quotes is not None and not ex.can_fill(pos["code"], quotes.get(pos["code"]), date, hms, "sell"))
           for pos in st["positions"]):
        return False
    if quotes is not None and any(not ex.can_fill(code, quotes.get(code), date, hms, "buy") for code in CODES):
        return False
    history = st["meta"].setdefault("strategy_history", [])
    history.append({
        "switched_at": "%s %s" % (date, hms),
        "from": old,
        "to": CODES,
        "target_gross": TARGET_GROSS,
    })
    for pos in list(st.get("positions", [])):
        px = prices[pos["code"]]
        shares = pos["shares"]
        proceeds = shares * px * (1 - FEE)
        st["cash"] += proceeds
        st["trades"].append({
            "action": "sell", "ts": "%s %s" % (date, hms), "code": pos["code"],
            "name": pos["name"], "price": round(px, 4), "shares": shares,
            "pnl": round(proceeds - shares * pos["avg"] * (1 + FEE), 2),
            "reason": "策略切换：清仓旧池",
        })
    st["positions"] = []
    st["meta"].update({
        "pool": [{"code": c, "name": n, "weight": 1.0 / len(POOL)} for c, n in POOL],
        "target_gross": TARGET_GROSS, "per_et_cap": PER_ET_CAP,
        "fin_rate": FIN_RATE, "strategy_version": "450/890 各半 · 无杠杆",
        "note": "515450 与 512890 各 50%，满仓无杠杆，每日 14:50 日度再平衡；模拟盘单边费用 0.08%。",
    })
    acts, _ = rebalance(st, prices, date, hms, quotes=quotes)
    log(st, "策略切换至 515450/512890 各半、无杠杆；清仓并重建 %d 笔" % (len(needed) + acts))
    return True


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


def chart_window_metrics(curve):
    """图口径复核：截到 2026-11-30，输出图同名四指标。"""
    end = "2026-11-30"
    return metrics([(d, e) for d, e in curve if d <= end])


def chart_diff(chart, local):
    """图 vs 本机逐项差值（pp / Sharpe 差），用于页面逐条核对。"""
    def num(x):
        return float(x) if isinstance(x, (int, float)) else 0.0
    out = {}
    for k in ("lev", "nolev", "idx5050"):
        c, l = chart.get(k) or {}, local.get(k) or {}
        d = {}
        for f in ("total", "ann", "mdd"):
            d[f] = round((num(c.get(f)) - num(l.get(f))) * 100, 1)
        d["sharpe"] = round(num(c.get("sharpe")) - num(l.get("sharpe")), 2)
        out[k] = d
    return out


def backtest(verbose=True):
    data = {}
    for code in HIST_CODES:
        d, c = daily_closes(code, 1500)
        data[code] = dict(zip(d, c))
    dates = sorted(set.intersection(*[set(data[c]) for c in HIST_CODES]))
    dates = [d for d in dates if d >= "2021-01-01"]
    curves = {1.0: [], 1.3: []}
    risk_gross = 0.58
    curves["risk"] = []
    for lev in (1.0, 1.3):
        eq = 1.0
        for i, d in enumerate(dates):
            if i == 0:
                curves[lev].append((d, eq))
                continue
            prev = dates[i - 1]
            r = sum(data[c][d] / data[c][prev] - 1 for c in HIST_CODES) / 3
            eq *= 1 + lev * r
            eq -= daily_carry(lev, eq)
            curves[lev].append((d, eq))

    eq = 1.0
    for i, d in enumerate(dates):
        if i == 0:
            curves["risk"].append((d, eq))
            continue
        prev = dates[i - 1]
        r = sum(data[c][d] / data[c][prev] - 1 for c in HIST_CODES) / 3
        eq *= 1 + risk_gross * r
        eq -= daily_carry(risk_gross, eq)
        curves["risk"].append((d, eq))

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

    # 最稳备选：515450（红利低波50）+ 512890（红利低波）各 50%，日度再平衡、无杠杆
    eq = 1.0
    curve_alt = []
    for i, d in enumerate(dates):
        if i == 0:
            curve_alt.append((d, eq))
            continue
        p = dates[i - 1]
        r = ((data["515450"][d] / data["515450"][p] - 1)
             + (data["512890"][d] / data["512890"][p] - 1)) / 2
        eq *= 1 + r
        curve_alt.append((d, eq))

    out = {
        "window": "%s ~ %s" % (dates[0], dates[-1]),
        "lev": metrics(curves[1.3]),
        "nolev": metrics(curves[1.0]),
        "idx5050": metrics(curve_idx),
        "alt450890": metrics(curve_alt),
        "risk_consistent": metrics(curves["risk"]),
        "chart_window": {
            "window": "2021-01-04 ~ 2026-11-30",
            "lev": chart_window_metrics(curves[1.3]),
            "nolev": chart_window_metrics(curves[1.0]),
            "idx5050": chart_window_metrics(curve_idx),
            "alt450890": chart_window_metrics(curve_alt),
        },
        "chart_audit": CHART_AUDIT,
        "chart_diff": chart_diff(CHART_BACKTEST, {
            "lev": chart_window_metrics(curves[1.3]),
            "nolev": chart_window_metrics(curves[1.0]),
            "idx5050": chart_window_metrics(curve_idx),
        }),
        "days": len(dates),
        "rule": "本机日度净值口径；含 5% 融资、1% 闲置利息；不含交易费用；指数代理=515080+515450 等权。",
        "audit": (
            "三条线逐条核对：杠杆线收益对得上（+131.1% vs +130.6%），但 MDD/Sharpe/仓位对不上；"
            "无杠杆线收益就差 8.6pp（+104.4% vs +95.8%），MDD/Sharpe 同样被压扁；"
            "50/50 线收益差 36.3pp（+112.0% vs +75.7%），只有它的风险指标最接近真实。"
            "三条线的 MDD 都被压到约 0.5 倍、Sharpe 都被放大约 2 倍，"
            "说明风险指标用了平滑净值或约 58% 的低仓口径，收益却按满仓日度复利，属混合口径。"
        ),
    }
    if verbose:
        for k, name in (("lev", "130% 杠杆"), ("nolev", "无杠杆"), ("idx5050", "50/50指数"), ("alt450890", "450/890 各半")):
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
    if not dates:
        return st
    for i, d in enumerate(dates):
        prices = {c: data[c][d] for c in CODES}
        if i:
            st["cash"] -= daily_carry(gross_of(st, prices), equity(st, prices))
        rebalance(st, prices, d, "14:50", fee=FEE)
        st["equity_curve"].append({"date": d, "equity": round(equity(st, prices), 2),
                                   "cash": round(st["cash"], 2),
                                   "gross": round(gross_of(st, prices), 4)})
    if len(dates) >= 2:
        last, prev = dates[-1], dates[-2]
        for p in st["positions"]:
            p["last"] = data[p["code"]][last]
            p["last_chg"] = round((data[p["code"]][last] / data[p["code"]][prev] - 1) * 100, 2)
    st["trades"] = st["trades"][-300:]
    st["rebal_date"] = dates[-1]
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
    return ex.in_session(now)


def intraday(st):
    date, hms = now_ts().split()
    codes = sorted(set(CODES) | {p["code"] for p in st["positions"]})
    quotes = fetch_quotes(codes)
    date, hms = now_ts().split()
    latest = {c: q for c, q in quotes.items() if (q.get("quote_time") or "")[:10] == date}
    prices = {c: q["price"] for c, q in latest.items() if q.get("price")}
    for p in st["positions"]:
        if p["code"] in prices:
            p["last"] = prices[p["code"]]
            p["last_chg"] = latest[p["code"]].get("change")
    refresh_plan(st, prices, latest)
    if not in_session() or not all(ex.fresh_quote(quotes.get(c), date, hms) for c in codes):
        return equity(st, prices)
    curve = st["equity_curve"]
    if not curve or curve[-1]["date"] != date:
        st["cash"] -= daily_carry(gross_of(st, prices), equity(st, prices))
    if hms[:5] >= REBAL_HM and st.get("rebal_date") != date:
        switched = migrate_strategy(st, prices, date, hms, quotes=quotes)
        pool = [x.get("code") for x in st.get("meta", {}).get("pool", [])]
        if switched:
            st["rebal_date"] = date
        elif pool == CODES:
            trades, gross = rebalance(st, prices, date, hms, quotes=quotes)
            st["rebal_date"] = date
            log(st, "日度再平衡 %d 笔，仓位 %.0f%%" % (trades, gross * 100))
        refresh_plan(st, prices, latest)
    eq = equity(st, prices)
    point = {"date": date, "equity": round(eq, 2), "cash": round(st["cash"], 2),
             "gross": round(gross_of(st, prices), 4)}
    if curve and curve[-1]["date"] == date:
        curve[-1] = point
    else:
        curve.append(point)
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
    ap = argparse.ArgumentParser(description="焚决 · 515450/512890 各半、无杠杆日度再平衡")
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
    if args.intraday and len(st.get("equity_curve") or []) < 10 and not (st.get("meta") or {}).get("no_autoreplay"):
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
