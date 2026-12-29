#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""红利KDJ波段 · 长江电力单标的单笔模拟盘。

口径（2026-12-29 用户确认）：
  · 池子只有 600900 长江电力，同一时间最多 1 仓，无分批/加仓/止损。
  · 周线 KDJ(9,3,3) 用 ISO 周重采样，只聚合 high/low/close；
    K=D=50 起始，RSV=(C-LL)/(HH-LL)*100，K=2/3K+1/3RSV，D=2/3D+1/3K，J=3K-2D。
  · 只用完整周收盘后的 J：空仓时 J<20 完整周确认 → 次日开盘一次买入 100% 预算；
    持仓时第一个 J>80 完整周确认 → 次日开盘清仓；持仓期间忽略新的 J<20 信号。
  · 数据用 fetch_daily_kline_long 的长缓存；盘中/复盘一律剔除当日未收盘 K 线。
  · 模拟盘单边费用 0.08%，一手 100 股。

命令：
  python3 sim_dividend_kdj.py --init --replay   # 历史回放建账
  python3 sim_dividend_kdj.py --plan            # 重算当前 KDJ 与买/卖点
  python3 sim_dividend_kdj.py --intraday        # 盘中巡检（开盘确认信号后执行）
  python3 sim_dividend_kdj.py --review          # 收盘补净值点
  python3 sim_dividend_kdj.py --status          # 打印账户
账本: data/sim_dividend_kdj.json
"""
import argparse
import datetime
import json
import os
import sys

from src import sim_execution as ex

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "src"))
DATA_DIR = os.path.join(BASE_DIR, "data")
STATE = os.path.join(DATA_DIR, "sim_dividend_kdj.json")

POOL = [("600900", "长江电力")]
CODES = [c for c, _ in POOL]
NAMES = dict(POOL)
RULE = {
    "entry_j": 20,
    "exit_j": 80,
    "kdj": "(9,3,3)",
    "weekly_resample": "ISO周",
    "next_open_exec": True,
    "fee": 0.0008,
    "lot": 100,
    "start_cash": 20000.0,
}
BACKTEST_START = "2024-12-30"
BACKTEST_END = "2026-12-25"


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


def log(st, msg):
    st["log"].append({"ts": now_ts(), "msg": msg})
    if len(st["log"]) > 400:
        st["log"] = st["log"][-400:]


def new_state():
    return {
        "meta": {
            "created": now_ts(), "updated": now_ts(),
            "label": "红利KDJ波段",
            "start_cash": RULE["start_cash"], "rule": RULE,
            "pool": [{"code": c, "name": n, "weight": 1.0} for c, n in POOL],
            "backtest": {}, "asof": "", "plan_date": "",
            "note": "完整周 J 确认后次日开盘执行；单标的单笔，持仓期间忽略新 J<20 信号。",
        },
        "cash": RULE["start_cash"],
        "positions": [],
        "plan": [],
        "trades": [],
        "equity_curve": [],
        "daily_log": [],
        "log": [],
    }


def closed_daily(code, count=3200):
    """取长缓存日K，并剔除【今天】这根未完成K。返回 dict 字段。"""
    from src import data_provider as dp
    k = dp.fetch_daily_kline_long(code, count=count, use_cache=True) or {}
    keys = ("dates", "opens", "closes", "highs", "lows")
    seqs = [list(k.get(key) or []) for key in keys]
    if not seqs[0]:
        return {key: [] for key in keys}
    keep = [i for i, d in enumerate(seqs[0]) if d < today()]
    return {key: [seq[i] for i in keep] for key, seq in zip(keys, seqs)}


def weekly_kdj(bars):
    """ISO 周重采样 + KDJ(9,3,3)。最后一周通常未完结，不带信号。"""
    weeks, order = {}, []
    for i, date in enumerate(bars["dates"]):
        year, week, _ = __import__("datetime").date.fromisoformat(date).isocalendar()
        key = (year, week)
        if key not in weeks:
            weeks[key] = {
                "year": year, "week": week, "start": date, "end": date,
                "last_idx": i, "high": float(bars["highs"][i]),
                "low": float(bars["lows"][i]), "close": float(bars["closes"][i]),
            }
            order.append(key)
        else:
            w = weeks[key]
            w["high"] = max(w["high"], float(bars["highs"][i]))
            w["low"] = min(w["low"], float(bars["lows"][i]))
            w["close"] = float(bars["closes"][i])
            w["end"] = date
            w["last_idx"] = i
    k, d = 50.0, 50.0
    for wi, key in enumerate(order):
        w = weeks[key]
        window = order[max(0, wi - 8):wi + 1]
        hh = max(weeks[x]["high"] for x in window)
        ll = min(weeks[x]["low"] for x in window)
        rsv = 50.0 if hh == ll else (w["close"] - ll) / (hh - ll) * 100
        k = 2 / 3 * k + 1 / 3 * rsv
        d = 2 / 3 * d + 1 / 3 * k
        w["j"] = 3 * k - 2 * d
    return [weeks[key] for key in order]


def mark_complete_weeks(weeks, last_date):
    """把最后一根 ISO 周（含今天）标成未完结，其余都视为已确认完整周。"""
    if not weeks:
        return
    year, week, _ = __import__("datetime").date.fromisoformat(last_date).isocalendar()
    for w in weeks:
        w["complete"] = not (w["year"] == year and w["week"] == week)


def position_of(st, code):
    return next((p for p in st["positions"] if p["code"] == code), None)


def equity(st):
    return st["cash"] + sum(p["shares"] * (p.get("last") or p["avg"]) for p in st["positions"])


def snapshot_curve(st, date=None):
    date = date or today()
    eq = equity(st)
    pos_value = sum(p["shares"] * (p.get("last") or p["avg"]) for p in st["positions"])
    point = {"date": date, "equity": round(eq, 2), "cash": round(st["cash"], 2),
             "pos_value": round(pos_value, 2)}
    curve = st["equity_curve"]
    if curve and curve[-1]["date"] == date:
        curve[-1] = point
    else:
        curve.append(point)
    if len(curve) > 900:
        st["equity_curve"] = curve[-900:]
    return point


def pending_signal(st, weeks, code, before_idx):
    """before_idx=开盘执行日下标；只返回上一交易日收盘刚确认的信号。"""
    rows = []
    for w in weeks:
        if not w.get("complete") or w["last_idx"] >= before_idx:
            continue
        if w["last_idx"] + 1 != before_idx:
            continue
        if w["j"] < RULE["entry_j"]:
            rows.append({"side": "buy", "j": w["j"], "week": "%04d-W%02d" % (w["year"], w["week"]),
                         "signal_date": w["end"], "next_idx": w["last_idx"] + 1})
        if w["j"] > RULE["exit_j"]:
            rows.append({"side": "sell", "j": w["j"], "week": "%04d-W%02d" % (w["year"], w["week"]),
                         "signal_date": w["end"], "next_idx": w["last_idx"] + 1})
    return rows[-1] if rows else None


def build_plan(st, quotes=None):
    bars = closed_daily(CODES[0])
    if not bars["dates"]:
        return
    weeks = weekly_kdj(bars)
    mark_complete_weeks(weeks, bars["dates"][-1])
    complete = [w for w in weeks if w["complete"]]
    latest = complete[-1] if complete else None
    q = (quotes or {}).get(CODES[0]) or {}
    last = q.get("price") or (bars["closes"][-1] if bars["closes"] else None)
    pos = position_of(st, CODES[0])
    row = {
        "code": CODES[0], "name": q.get("name") or NAMES[CODES[0]],
        "last": last, "chg": q.get("change"),
        "j": round(latest["j"], 2) if latest else None,
        "j_buy": RULE["entry_j"], "j_exit": RULE["exit_j"],
        "week": ("%04d-W%02d" % (latest["year"], latest["week"])) if latest else None,
        "signal_date": latest["end"] if latest else None,
        "weekend": latest["end"] if latest else None,
        "dist_pct": None,
        "lots": 1 if pos else 0,
        "status": "full" if pos else "wait",
    }
    entry = pending_signal(st, weeks, CODES[0], len(bars["dates"]))
    if entry:
        row["next_action"] = entry["side"]
        row["next_signal_j"] = round(entry["j"], 2)
        row["next_signal_week"] = entry["week"]
        row["exec_date"] = bars["dates"][entry["next_idx"]] if entry["next_idx"] < len(bars["dates"]) else None
        if row["exec_date"] == today():
            row["status"] = "pending-buy" if entry["side"] == "buy" else "pending-sell"
        if entry["side"] == "buy" and not pos:
            row["dist_pct"] = round((last / row["last"] - 1) * 100, 2) if last else None
    st["plan"] = [row]
    st["meta"]["asof"] = now_ts()
    st["meta"]["plan_date"] = today()
    if quotes:
        for p in st["positions"]:
            q = quotes.get(p["code"])
            if q and q.get("price"):
                p["last"] = q["price"]
                p["last_chg"] = q.get("change")


def buy(st, code, price, date, hms, sig):
    budget = st["cash"]
    shares = ex.buy_quantity(code, price, budget, RULE["fee"])
    if shares <= 0:
        msg = "预算或现金不足一手：现金 %.2f" % budget
        st.setdefault("skips", []).append({
            "date": date, "code": code, "reason": msg,
            "signal_j": round(sig["j"], 2) if sig else None,
        })
        st["skips"] = st["skips"][-100:]
        log(st, "买入跳过：%s %s" % (date, msg))
        return False
    cost = shares * price * (1 + RULE["fee"])
    if cost > st["cash"] + 1e-6:
        return False
    st["cash"] -= cost
    pos = {"code": code, "name": NAMES[code], "shares": shares, "avg": price,
           "last": price, "last_chg": None, "buy_date": date,
           "levels": {"entry_j": round(sig["j"], 2), "signal_week": sig["week"],
                      "signal_date": sig["signal_date"]}}
    ex.lock_buy(pos, date, shares)
    st["positions"].append(pos)
    st["trades"].append({
        "action": "buy", "ts": "%s %s" % (date, hms), "code": code, "name": pos["name"],
        "price": round(price, 4), "shares": shares, "amount": round(cost, 2),
        "reason": "J<%.0f 买入（J=%.2f，周%s）" % (RULE["entry_j"], sig["j"], sig["week"]),
    })
    log(st, "买入 %s %d股 @%.3f（J=%.2f）" % (code, shares, price, sig["j"]))
    return True


def sell(st, pos, price, date, hms, sig):
    shares = ex.sell_quantity(pos, date, pos["shares"], trades=st["trades"])
    if shares <= 0:
        log(st, "卖出跳过：%s 可卖数量不足（当日买入锁仓）" % date)
        return False
    proceeds = shares * price * (1 - RULE["fee"])
    st["cash"] += proceeds
    pnl = proceeds - shares * pos["avg"] * (1 + RULE["fee"])
    pos["shares"] -= shares
    pos["last"] = price
    st["trades"].append({
        "action": "sell", "ts": "%s %s" % (date, hms), "code": pos["code"], "name": pos["name"],
        "price": round(price, 4), "shares": shares, "pnl": round(pnl, 2),
        "reason": "J>%.0f 清仓（J=%.2f，周%s）" % (RULE["exit_j"], sig["j"], sig["week"]),
    })
    log(st, "%s %s %d股 @%.3f 盈亏%+.2f" % ("J>80 清仓", pos["code"], shares, price, pnl))
    if pos["shares"] <= 0:
        st["positions"].remove(pos)
    return True


def replay(st, verbose=True):
    bars = closed_daily(CODES[0])
    if not bars["dates"]:
        return
    weeks = weekly_kdj(bars)
    mark_complete_weeks(weeks, bars["dates"][-1])
    st["positions"], st["trades"], st["equity_curve"], st["skips"] = [], [], [], []
    st["cash"] = RULE["start_cash"]
    pos = None
    pending = None
    start_i = next((i for i, date in enumerate(bars["dates"])
                    if date >= BACKTEST_START), None)
    if start_i is None:
        return
    for i, date in enumerate(bars["dates"]):
        if i < start_i:
            continue
        open_price = float(bars["opens"][i])
        if pos:
            if not pending:
                sig = pending_signal(st, weeks, CODES[0], i)
                if sig and sig["side"] == "sell":
                    pending = sig
            if pending and pending["next_idx"] == i:
                sell(st, pos, open_price, date, "09:30", pending)
                pos = None
                pending = None
        if not pos:
            sig = pending_signal(st, weeks, CODES[0], i)
            if sig and sig["side"] == "buy" and sig["next_idx"] == i:
                if buy(st, CODES[0], open_price, date, "09:30", sig):
                    pos = position_of(st, CODES[0])
        if pos:
            pos["last"] = float(bars["closes"][i])
        snapshot_curve(st, date)
    build_plan(st)
    # 波段统计：只统计已完整「买入→清仓」的波段，不计未平仓估算。
    pair, rets, hold_days = [], [], []
    buy_t = None
    for t in st["trades"]:
        if t["action"] == "buy":
            buy_t = t
        elif t["action"] == "sell" and buy_t:
            pair.append((buy_t, t)); buy_t = None
    for b, s in pair:
        rets.append((1 - RULE["fee"]) * s["price"] / ((1 + RULE["fee"]) * b["price"]) - 1)
    wins = sum(r > 0 for r in rets)
    for b, s in pair:
        hold_days.append((__import__("datetime").date.fromisoformat(s["ts"][:10])
                          - __import__("datetime").date.fromisoformat(b["ts"][:10])).days)
    stats = {
        "window": "%s ~ %s" % (BACKTEST_START, BACKTEST_END),
        "trades": len(rets),
        "win_rate": round(wins / len(rets), 4) if rets else 0.0,
        "avg_ret": round(sum(rets) / len(rets), 4) if rets else 0.0,
        "best": round(max(rets), 4) if rets else 0.0,
        "worst": round(min(rets), 4) if rets else 0.0,
        "hold_days": round(sum(hold_days) / len(hold_days), 1) if hold_days else 0.0,
        "parallel": {"trades": 23, "win_rate": 0.87, "avg_ret": 0.0232,
                     "best": 0.0681, "worst": -0.0220, "hold_days": 51.3},
        "note": ("周KDJ J<20 买→J>80 清仓，无未来函数；实际账本单笔持仓，"
                 "同一时间最多 1 仓；持仓期间忽略新 J<20 信号。"
                 "同规则多信号并存回测（backtest/kdj_600900.py）为 23 笔 / 胜率 87.0% / 平均 +2.32%；"
                 "两口径已并列。"),
    }
    st["meta"]["backtest"] = stats
    if verbose:
        print("回放完成：%d 个交易日，净值 %.2f（%+.2f%%），成交 %d 笔，持仓 %d 只" % (
            len(bars["dates"]), equity(st), (equity(st) / RULE["start_cash"] - 1) * 100,
            len(st["trades"]), len(st["positions"])))
        print("2 年窗口（%s）：%s" % (BACKTEST_START, json.dumps(stats, ensure_ascii=False)))


def in_session(now=None):
    return ex.in_session(now)


def _live_quotes():
    try:
        from src import data_provider as dp
        return dp.fetch_quotes(CODES, execution=True) or {}
    except Exception as exc:
        print("快照失败:", exc)
        return {}


def intraday(st):
    trading = in_session()
    date = today()
    hms = now_ts().split()[1]
    quotes = _live_quotes()
    refresh_plan(st, quotes)
    if not trading or not ex.session_at(date, hms):
        return 0
    if date != st["meta"].get("plan_date"):
        return 0
    row = st["plan"][0] if st["plan"] else {}
    if row.get("exec_date") != date:
        return 0
    q = quotes.get(CODES[0]) or {}
    if not ex.fresh_quote(q, date, hms) or not ex.can_fill(CODES[0], q, date, hms, row.get("next_action", "buy")):
        return 0
    price = float(q["price"])
    sig = {"side": row.get("next_action"), "j": row.get("next_signal_j"),
           "week": row.get("next_signal_week"), "signal_date": row.get("signal_date")}
    acted = False
    pos = position_of(st, CODES[0])
    if row.get("next_action") == "sell" and pos:
        acted = sell(st, pos, price, date, hms, sig)
    elif row.get("next_action") == "buy" and not pos:
        acted = buy(st, CODES[0], price, date, hms, sig)
    if acted:
        snapshot_curve(st, date)
        log(st, "巡检 %s：执行 %s @%.3f" % (hms, row.get("next_action"), price))
    return int(acted)


def status(st):
    eq = equity(st)
    print("=== 红利KDJ波段 %s ===" % st["meta"]["updated"])
    print("净值 %.2f（%+.2f%%） 现金 %.2f 持仓 %d 只 成交 %d 笔" % (
        eq, (eq / RULE["start_cash"] - 1) * 100, st["cash"],
        len(st["positions"]), len(st["trades"])))
    for p in st["positions"]:
        px = p.get("last") or p["avg"]
        print("  %s %-8s %6d股 成本%.3f 现价%.3f 浮盈%+6.2f%%" % (
            p["code"], p["name"], p["shares"], p["avg"], px, (px / p["avg"] - 1) * 100))
    for row in st["plan"]:
        print("计划：%s J=%s 状态=%s 下一步=%s 执行日=%s" % (
            row.get("week"), row.get("j"), row.get("status"),
            row.get("next_action"), row.get("exec_date")))
    if st.get("equity_curve"):
        curve = st["equity_curve"]
        print("曲线 %d 点：%s %.2f → %s %.2f" % (
            len(curve), curve[0]["date"], curve[0]["equity"], curve[-1]["date"], curve[-1]["equity"]))


def refresh_plan(st, quotes=None):
    build_plan(st, quotes)


def main():
    ap = argparse.ArgumentParser(description="红利KDJ波段实时模拟")
    ap.add_argument("--init", action="store_true", help="新建账本")
    ap.add_argument("--replay", action="store_true", help="用历史日K回放建账")
    ap.add_argument("--plan", action="store_true", help="重算周线 KDJ 与买/卖点")
    ap.add_argument("--intraday", action="store_true", help="盘中巡检（cron）")
    ap.add_argument("--review", action="store_true", help="收盘补净值点")
    ap.add_argument("--status", action="store_true", help="打印账户")
    args = ap.parse_args()
    st = load()
    if args.init or st is None:
        st = new_state()
        print("新建账本:", STATE)
    if args.replay:
        replay(st)
    if args.plan:
        refresh_plan(st, _live_quotes())
    if args.intraday:
        intraday(st)
    if args.review:
        refresh_plan(st, _live_quotes())
        snapshot_curve(st)
        st["daily_log"].append({"date": today(), "ts": now_ts(),
                                "equity": round(equity(st), 2),
                                "positions": len(st["positions"]), "trades": len(st["trades"])})
    if args.status or not any([args.replay, args.plan, args.intraday, args.review]):
        if not any([args.init, args.replay, args.plan, args.intraday, args.review]):
            print("用法: --init --replay / --plan / --intraday / --review / --status")
    if args.status:
        status(st)
    if any([args.init, args.replay, args.plan, args.intraday, args.review]):
        save(st)
        print("已保存:", STATE)


if __name__ == "__main__":
    main()
