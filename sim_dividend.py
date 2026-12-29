#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""红利低波池 · 独立实时模拟（10 个标的，权重配置，回踩建仓 + 长持退出）。

核心 6 只（用户 2026-11-09 指定，权重 1.0）：
  515080 中证红利ETF招商 / 600900 长江电力 / 159525 红利低波ETF富国
  512800 银行ETF华宝     / 600177 雅戈尔   / 000333 美的集团
扩池 4 只（2026-11-12 加，权重 0.5，筛选+回测见 BACKTEST["expand"]）：
  601988 中国银行 / 601985 中国核电 / 601398 工商银行 / 601225 陕西煤业

买法（2026-11-09 用 641 根日K 2024-03-18~2026-11-09 回测选出，训练 70% / 样本外 30%）：
  · 每标独立预算 = 初始资金/6，分 3 档，每档预算 = 预算/3
  · 买：现价 ≤ MA20×(1-4%) 且 > MA60×(1-15%)  → 建 1 档（不接飞刀）
        MA20/MA60 一律用【已收盘】K 线算，盘中当日未完成 K 线不算进来（防未来函数）
        同标的一日最多建 1 档
  · 减档：浮盈 ≥ +15% 且手上 > 1 档 → 卖掉 1 档，其余继续持有
  · 清仓：现价 < MA60×(1-12%) 或 浮亏 ≤ -10%  → 全清该标
  · 费用：单边 0.08%（含佣金/印花，ETF 与股票统一保守口径）

为什么不用「回踩 +6% 就止盈」：低波红利是慢牛，早止盈只拿 +16.4%；
放开长持后 +38.5%，最大回撤 3.9%（买入持有 9.0%），样本外 Sharpe 1.84。
详见 backtest/dividend_buy.md 与本文件 meta.backtest。

命令：
  python3 sim_dividend.py --init --replay     # 用历史 K 线回放建账（生成今日之前的净值/持仓）
  python3 sim_dividend.py --plan             # 重算 MA 与买点（盘前/收盘）
  python3 sim_dividend.py --intraday         # 盘中巡检（cron 每 2 分钟，自动确保当日 plan）
  python3 sim_dividend.py --status           # 打印账户
  python3 sim_dividend.py --review           # 收盘净值曲线补点
账本: data/sim_dividend.json ｜ 页面: sim_dividend.html
"""
import argparse
import json
import os
import sys

from src import sim_execution as ex
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, "src"))
DATA_DIR = os.path.join(BASE_DIR, "data")
STATE = os.path.join(DATA_DIR, "sim_dividend.json")

POOL = [
    ("515080", "中证红利ETF招商"),
    ("600900", "长江电力"),
    ("159525", "红利低波ETF富国"),
    ("512800", "银行ETF华宝"),
    ("600177", "雅戈尔"),
    ("000333", "美的集团"),
    # ---- 2026-11-12 扩池（各给半份预算）----
    ("601988", "中国银行"),
    ("601985", "中国核电"),
    ("601398", "工商银行"),
    ("601225", "陕西煤业"),
    # ---- 2026-11-17 扩池（半份预算）----
    ("515450", "红利低波50ETF南方"),
]
CODES = [c for c, _ in POOL]
NAMES = dict(POOL)

# 扩池权重：核心 6 只 1.0，2026-11-12 新增 4 只 + 2026-11-17 新增 515450 均 0.5。
# 11-12 扩池回测（同一口径，2024-03-18~2026-11-09）：Sharpe 1.55→1.67、MDD 4.9%→4.2%、样本外 +13.1%→+12.6
# 2026-11-12 用户复核后把唐山港（601000）换成中国核电（601985）：分红零增长、估值同业最贵、
# 位置距 3 年高点仅 1.8%；核电相关性 0.07、近1年回撤 -8.1%，代价是股息率 2.09% 偏低、Sharpe -0.03。
# 2026-11-17 加 515450 红利低波50ETF南方（0.5）：回测 +35.9%→+36.7%、Sharpe 1.50→1.53、MDD 4.1%→4.2%；
# 与 159525 相关性 0.92（同为红利低波指数）但分散后仍小幅增益；单标的策略 +41.5%/13笔。
WEIGHTS = {"601988": 0.5, "601985": 0.5, "601398": 0.5, "601225": 0.5, "515450": 0.5}
CORE_CODES = [c for c in CODES if c not in WEIGHTS]
WSUM = sum(WEIGHTS.get(code, 1.0) for code in CODES)
COOLDOWN_DAYS = 7


def unit_budget(code):
    """统一归一化权重，核心一份，扩池半份。"""
    return RULE["start_cash"] * WEIGHTS.get(code, 1.0) / WSUM


RULE = {
    "label": "红利回踩·长持",
    "start_cash": 100000.0,   # 红利池单独 10 万：2 万下每档预算 392~784 元，整手买不起除 ETF 外的一手（2026-12-25 用户确认恢复 10 万）
    "fee": 0.0008,
    "dip": 0.04,        # 回踩 MA20 下方 4%
    "floor": 0.15,      # 仍在 MA60 上方 15% 内，否则不接飞刀
    "maxl": 3,          # 每标最多 3 档
    "tp": 0.15,         # +15% 减一档
    "sl": 0.10,         # -10% 全清
    "ex": 0.12,         # 跌破 MA60 下方 12% 全清
    "lot": 100,         # 一手 100 股/份
}

# 回测结论（backtest/dividend_buy.md），写入账本供页面展示
BACKTEST = {
    "window": "2024-03-18 ~ 2026-11-09 (641根日K)",
    "split": "前70%训练 / 后30%样本外",
    "chosen": {"total": 0.385, "mdd": 0.039, "sharpe": 1.57,
               "train": 0.229, "train_sh": 1.42, "oos": 0.122, "oos_sh": 1.84, "trades": 76},
    "buy_hold": {"total": 0.421, "mdd": 0.090, "sharpe": 1.05,
                 "train": 0.236, "train_sh": 0.89, "oos": 0.136, "oos_sh": 1.38},
    "early_tp": {"total": 0.164, "mdd": 0.017, "sharpe": 1.90,
                 "train": 0.115, "train_sh": 1.85, "oos": 0.044, "oos_sh": 2.07, "trades": 183},
    "note": "早止盈把慢牛红利卖飞；长持退出少赚 3.6 点但回撤腰斩、样本外 Sharpe 1.38→1.84",
    # 2026-11-12 扩池：25 只候选按股息率/波动/分红连续性/与现池相关性筛选 → 同口径回测
    "expand": {
        "candidates": 25,
        "base6": {"total": 0.392, "mdd": 0.049, "sharpe": 1.55, "oos": 0.131, "oos_sh": 1.94, "trades": 72},
        "added4_half": {"total": 0.351, "mdd": 0.042, "sharpe": 1.67, "oos": 0.126, "oos_sh": 1.95, "trades": 126},
        "added4_half_with_tangshan": {"total": 0.361, "mdd": 0.042, "sharpe": 1.70, "oos": 0.132, "oos_sh": 2.02, "trades": 132},
        "equal_weight_all25": {"total": 0.181, "mdd": 0.064, "sharpe": 1.02},
        "note": "25 只全等权加进来稀释到 +18%；只加 4 只、各半份 → 少赚 4.1 点换 Sharpe +0.12、回撤 -0.7 点；唐山港换核电只少 1.0 点",
    },
    # 2026-11-17 加 515450 红利低波50ETF南方（半份）：同口径回测（2024-03-13~2026-11-17）
    "add_515450": {
        "base10": {"total": 0.359, "mdd": 0.041, "sharpe": 1.50, "oos": 0.153, "oos_sh": 2.30, "trades": 157},
        "add_half": {"total": 0.367, "mdd": 0.042, "sharpe": 1.53, "oos": 0.151, "oos_sh": 2.26, "trades": 172},
        "solo": {"total": 0.415, "mdd": 0.051, "sharpe": 1.48, "trades": 13},
        "corr_159525": 0.92,
        "note": "与 159525 同为红利低波指数、相关性 0.92，但半份加入后 +35.9%→+36.7%、Sharpe 1.50→1.53、回撤持平",
    },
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
            "created": now_ts(), "updated": now_ts(), "label": RULE["label"],
            "start_cash": RULE["start_cash"], "rule": RULE,
            "pool": [{"code": c, "name": n, "weight": WEIGHTS.get(c, 1.0),
                      "budget": round(unit_budget(c))} for c, n in POOL],
            "pool_rule": "核心 6 只各 1 份，扩池各半份（权重分母 %.1f）" % WSUM,
            "backtest": BACKTEST, "asof": "", "plan_date": "",
            "note": "MA 用已收盘 K 线（排除当日未完成 K 线）；盘中仅用实时快照触发",
        },
        "cash": RULE["start_cash"],
        "positions": [],
        "plan": [],
        "trades": [],
        "equity_curve": [],
        "daily_log": [],
        "log": [],
    }


def log(st, msg):
    st["log"].append({"ts": now_ts(), "msg": msg})
    if len(st["log"]) > 400:
        st["log"] = st["log"][-400:]


def ma(arr, n):
    """最近 n 根已收盘均线的均值；不足返回 None。"""
    if len(arr) < n:
        return None
    return sum(float(x) for x in arr[-n:]) / n


def closed_closes(code, count=1000, use_cache=True):
    """取【已收盘】日线收盘价序列，去掉当日未完成 K 线。返回 (dates, closes)。"""
    from src import data_provider as dp
    k = dp.fetch_daily_kline(code, count=count, use_cache=use_cache) or {}
    dates = list(k.get("dates") or [])
    closes = list(k.get("closes") or [])
    if not dates or not closes:
        return [], []
    # 腾讯会把当日写进最后一根（盘中未完成）。这里【一律】剔除当日：
    # 保证回放(用 closes[:i])与盘中巡检拿到同一套 MA，绝不把当日 K 线算进当日 MA。
    t = today()
    keep = [i for i, d in enumerate(dates) if d < t]
    if len(keep) != len(dates):
        dates = [dates[i] for i in keep]
        closes = [closes[i] for i in keep]
    return dates, closes


def levels(closes):
    """由已收盘序列算 MA20/MA60 与各触发价。"""
    m20, m60 = ma(closes, 20), ma(closes, 60)
    if m20 is None or m60 is None:
        return None
    return {
        "ma20": round(m20, 4), "ma60": round(m60, 4),
        "dip_price": round(m20 * (1 - RULE["dip"]), 4),
        "floor_price": round(m60 * (1 - RULE["floor"]), 4),
        "exit_price": round(m60 * (1 - RULE["ex"]), 4),
    }


def position_of(st, code):
    return next((p for p in st["positions"] if p["code"] == code), None)


def equity(st):
    return st["cash"] + sum(p["shares"] * (p.get("last") or p["avg"]) for p in st["positions"])


def lot_shares(price, budget, cash=None):
    """按一手取整，含费成本必须在档位预算和可用现金内。"""
    return ex.buy_quantity("", price, min(budget, cash) if cash is not None else budget, RULE["fee"])


def buy_lot(st, code, price, date, hms, why=""):
    pos = position_of(st, code)
    lots = pos["lots"] if pos else 0
    if lots >= RULE["maxl"]:
        return 0
    ceiling = unit_budget(code)
    held_cost = pos["avg"] * pos["shares"] * (1 + RULE["fee"]) if pos else 0
    budget = min(ceiling / RULE["maxl"], ceiling - held_cost, st["cash"])
    shares = lot_shares(price, budget)
    if not shares and not any(entry.get("date") == date and entry.get("code") == code
                              for entry in st.get("skips", [])):
        skips = st.setdefault("skips", [])
        skips.append({"date": date, "code": code, "reason": "档位预算或现金不足一手"})
        st["skips"] = skips[-100:]
    if shares <= 0:
        return 0
    cost = shares * price * (1 + RULE["fee"])
    if cost > st["cash"] + 1e-6:
        return 0
    st["cash"] -= cost
    if pos is None:
        pos = {"code": code, "name": NAMES.get(code, code), "shares": 0,
               "avg": 0.0, "lots": 0, "last": price, "last_chg": None,
               "buy_date": date, "ts": now_ts(), "levels": {}}
        st["positions"].append(pos)
    pos["avg"] = (pos["avg"] * pos["shares"] + price * shares) / (pos["shares"] + shares)
    ex.lock_buy(pos, date, shares)
    pos["shares"] += shares
    pos["lots"] += 1
    pos["last"] = price
    pos["ts"] = now_ts()
    st["trades"].append({"action": "buy", "ts": "%s %s" % (date, hms), "code": code,
                         "name": pos["name"], "price": round(price, 4), "shares": shares,
                         "lots": pos["lots"], "amount": round(cost, 2), "reason": why})
    log(st, "买入 %s %s %d股 @%.3f（第%d档）%s" % (code, pos["name"], shares, price, pos["lots"], why))
    return shares


def sell_part(st, pos, price, shares, date, hms, why=""):
    shares = ex.sell_quantity(pos, date, shares, trades=st["trades"])
    if shares <= 0:
        return 0
    proceeds = shares * price * (1 - RULE["fee"])
    st["cash"] += proceeds
    # 净盈亏：卖出净额 - 买入成本（含费），与现金变动对得上账
    pnl = proceeds - shares * pos["avg"] * (1 + RULE["fee"])
    pos["shares"] -= shares
    pos["last"] = price
    st["trades"].append({"action": "sell", "ts": "%s %s" % (date, hms), "code": pos["code"],
                         "name": pos["name"], "price": round(price, 4), "shares": shares,
                         "pnl": round(pnl, 2), "reason": why})
    log(st, "%s %s %d股 @%.3f 盈亏%+.2f" % (why, pos["code"], shares, price, pnl))
    if pos["shares"] <= 0:
        st["positions"].remove(pos)
    return shares


def step(st, code, price, lv, date, hms, allow_buy=True, *, allow_sell=True):
    """先清仓、再减档、最后建仓。同一轮只执行一种动作。"""
    pos = position_of(st, code)
    if pos:
        pos["last"] = price
        pos["levels"] = lv or {}
    if not lv:
        return []
    gain = price / pos["avg"] - 1 if pos and pos["avg"] else 0
    if pos and (pos.get("exit_pending") or price < lv["exit_price"] or gain <= -RULE["sl"]):
        why = pos.get("exit_pending") or ("跌破MA60-12%清仓" if price < lv["exit_price"] else "亏10%止损清仓")
        pos["exit_pending"] = why
        if allow_sell and sell_part(st, pos, price, pos["shares"], date, hms, why=why):
            if not pos["shares"]:
                st.setdefault("last_exit", {})[code] = date
            return ["clear" if not pos["shares"] else "trim"]
        return []
    if pos and gain >= RULE["tp"] and pos["lots"] > 1:
        per = max(RULE["lot"], pos["shares"] // pos["lots"] // RULE["lot"] * RULE["lot"])
        if allow_sell and sell_part(st, pos, price, per, date, hms, why="浮盈+15%减一档"):
            pos["lots"] -= 1
            return ["trim"]
        return []
    last_exit = st.get("last_exit", {}).get(code)
    if last_exit and datetime.fromisoformat(date) - datetime.fromisoformat(last_exit) < timedelta(days=COOLDOWN_DAYS):
        return []
    if (allow_buy and (not pos or pos["lots"] < RULE["maxl"])
            and max(lv["floor_price"], lv["exit_price"]) <= price <= lv["dip_price"]
            and price > lv["floor_price"]
            and not any(t["code"] == code and t["ts"].startswith(date) for t in st["trades"])):
        if buy_lot(st, code, price, date, hms, why="回踩MA20-4%建仓"):
            return ["buy"]
    return []


def refresh_plan(st, quotes=None, use_cache=True, *, prior=None):
    """重算 MA/买点，写 st['plan']。quotes 用于填现价。"""
    plan = []
    for code, name in POOL:
        _d, closes = closed_closes(code, use_cache=use_cache)
        if prior and (not _d or _d[-1] < prior):
            _d, closes = closed_closes(code, use_cache=False)
        lv = levels(closes) or {}
        q = (quotes or {}).get(code) or {}
        last = q.get("price") or (closes[-1] if closes else None)
        pos = position_of(st, code)
        row = {
            "code": code, "name": q.get("name") or name,
            "last": last, "chg": q.get("change"),
            "ma20": lv.get("ma20"), "ma60": lv.get("ma60"),
            "signal_date": _d[-1] if _d else None,
            "dip_price": lv.get("dip_price"), "floor_price": lv.get("floor_price"),
            "exit_price": lv.get("exit_price"),
            "lots": pos["lots"] if pos else 0,
            "status": "full" if (pos and pos["lots"] >= RULE["maxl"]) else "wait",
        }
        if last and row["dip_price"]:
            row["dist_pct"] = round((last / row["dip_price"] - 1) * 100, 2)
        else:
            row["dist_pct"] = None
        plan.append(row)
    st["plan"] = plan
    # 账户结构迁移：老账本没有 weight/budget，每次重算时同步（幂等）
    st["meta"]["pool"] = [{"code": c, "name": n, "weight": WEIGHTS.get(c, 1.0),
                           "budget": round(unit_budget(c))} for c, n in POOL]
    st["meta"]["pool_rule"] = "核心 6 只各 1 份，扩池各半份（权重分母 %.1f）" % WSUM
    st["meta"]["backtest"] = BACKTEST
    st["meta"]["plan_date"] = today()
    st["meta"]["asof"] = now_ts()
    if quotes:
        for p in st["positions"]:
            q = quotes.get(p["code"])
            if q and q.get("price"):
                p["last"] = q["price"]
                p["last_chg"] = q.get("change")
    return plan


def snapshot_curve(st, date=None):
    """按日期覆盖写净值曲线点（同日重复巡检只更新最后一个点）。"""
    date = date or today()
    eq = equity(st)
    pos_val = sum(p["shares"] * (p.get("last") or p["avg"]) for p in st["positions"])
    pt = {"date": date, "equity": round(eq, 2), "cash": round(st["cash"], 2),
          "pos_value": round(pos_val, 2)}
    curve = st["equity_curve"]
    if curve and curve[-1]["date"] == date:
        curve[-1] = pt
    else:
        curve.append(pt)
    if len(curve) > 900:
        st["equity_curve"] = curve[-900:]
    return pt


def replay(st, verbose=True):
    """用历史日 K 回放建账：第 i 日用 closes[:i]（已收盘）算 MA，closes[i] 触发。"""
    bars, idx, cmap = {}, {}, {}
    for code in CODES:
        d, c = closed_closes(code, count=1000, use_cache=True)
        bars[code] = (d, [float(x) for x in c])
        idx[code] = {dt: i for i, dt in enumerate(d)}     # 日期 → 下标，按日期对齐
        cmap[code] = dict(zip(d, bars[code][1]))
    dates = sorted(set().union(*[set(bars[c][0]) for c in CODES]))
    st["positions"], st["trades"], st["equity_curve"] = [], [], []
    st["cash"] = RULE["start_cash"]
    st["last_exit"], st["skips"] = {}, []
    for date in dates:
        for code in CODES:
            j = idx[code].get(date)
            if j is None:                              # 该标的当日无 K（停牌/未上市）
                continue
            px = bars[code][1][j]
            hist = bars[code][1][:j]                   # 严格排除当日及以后
            lv = levels(hist)
            if lv is None:
                continue
            step(st, code, px, lv, date, "15:00")
        # 用当日各标收盘价刷新持仓市值；当日无价沿用上一个有效价
        for p in st["positions"]:
            px = cmap[p["code"]].get(date)
            if px is not None:
                p["last"] = px
        snapshot_curve(st, date)
    st["meta"]["asof"] = now_ts()
    if verbose:
        eq = equity(st)
        print("回放完成：%d 个交易日，净值 %.2f（%+.2f%%），成交 %d 笔，持仓 %d 只" % (
            len(dates), eq, (eq / RULE["start_cash"] - 1) * 100,
            len(st["trades"]), len(st["positions"])))
    return st


def in_session(now=None):
    return ex.in_session(now)


def _live_quotes(*, execution=False):
    """实时快照（带 change 当日涨跌幅）；失败返回空 dict，不阻塞写账本。"""
    try:
        from src import data_provider as dp
        return dp.fetch_quotes(CODES, execution=execution) or {}
    except Exception as e:
        print("快照失败:", e)
        return {}


def intraday(st):
    """盘中巡检：先刷现价/买点；只在交易时段逐标 step，非交易时段仅刷新行情。"""
    date = today()
    trading = in_session()
    prior = ex.previous_session(date) if trading else None
    refresh_plan(st, use_cache=True, prior=prior)
    quotes = _live_quotes(execution=True)
    fill_date, hms = now_ts().split()
    if fill_date != date:
        return 0
    quotes = {code: q for code, q in quotes.items() if (q.get("quote_time") or "")[:10] == date}
    for row in st["plan"]:
        q = quotes.get(row["code"])
        if q and q.get("price"):
            row["last"], row["chg"] = q["price"], q.get("change")
            if row["dip_price"]:
                row["dist_pct"] = round((q["price"] / row["dip_price"] - 1) * 100, 2)
    for p in st["positions"]:
        q = quotes.get(p["code"])
        if q and q.get("price"):
            p["last"], p["last_chg"] = q["price"], q.get("change")
    if not trading or not prior or not ex.session_at(date, hms):
        return 0
    lv_by_code = {}
    for row in st["plan"]:
        if row["ma20"] and row["ma60"] and row["signal_date"] == prior:
            lv_by_code[row["code"]] = {
                "ma20": row["ma20"], "ma60": row["ma60"],
                "dip_price": row["dip_price"], "floor_price": row["floor_price"],
                "exit_price": row["exit_price"],
            }
    n = 0
    for code in CODES:
        q = quotes.get(code)
        if not ex.fresh_quote(q, date, hms):
            continue
        acts = step(st, code, float(q["price"]), lv_by_code.get(code), date, hms,
                    allow_buy=ex.can_fill(code, q, date, hms, "buy"),
                    allow_sell=ex.can_fill(code, q, date, hms, "sell"))
        n += len(acts)
        if acts:
            print("  %s %s %s @%.3f" % (hms, code, "/".join(acts), float(q["price"])))
    if any(ex.fresh_quote(q, date, hms) for q in quotes.values()):
        snapshot_curve(st, date)
    log(st, "巡检 %s：行情 %d/%d，触发 %d 笔" % (hms, len(quotes), len(CODES), n))
    return n


def status(st):
    eq = equity(st)
    print("=== 红利回踩·长持 %s ===" % st["meta"]["updated"])
    print("净值 %.2f（%+.2f%%） 现金 %.2f 持仓 %d 只 成交 %d 笔" % (
        eq, (eq / RULE["start_cash"] - 1) * 100, st["cash"],
        len(st["positions"]), len(st["trades"])))
    for p in st["positions"]:
        px = p.get("last") or p["avg"]
        print("  %s %-14s %6d股 成本%.3f 现价%.3f 浮盈%+6.2f%% %d档" % (
            p["code"], p["name"], p["shares"], p["avg"], px,
            (px / p["avg"] - 1) * 100, p["lots"]))
    if st["equity_curve"]:
        c = st["equity_curve"]
        print("曲线 %d 点：%s %.2f → %s %.2f" % (
            len(c), c[0]["date"], c[0]["equity"], c[-1]["date"], c[-1]["equity"]))


def main():
    ap = argparse.ArgumentParser(description="红利低波池实时模拟")
    ap.add_argument("--init", action="store_true", help="新建账本")
    ap.add_argument("--replay", action="store_true", help="用历史日K回放建账")
    ap.add_argument("--plan", action="store_true", help="重算 MA 与买点")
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
        refresh_plan(st, _live_quotes(), use_cache=True)
        print("买点已更新:", len(st["plan"]), "只")
    if args.intraday:
        intraday(st)
    if args.review:
        refresh_plan(st, _live_quotes(), use_cache=True)
        snapshot_curve(st)
        st["daily_log"].append({"date": today(), "ts": now_ts(),
                                "equity": round(equity(st), 2),
                                "positions": len(st["positions"]),
                                "trades": len(st["trades"])})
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
