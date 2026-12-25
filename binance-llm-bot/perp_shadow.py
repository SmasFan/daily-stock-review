#!/usr/bin/env python3
"""全天候双向盘 · 实盘同步模拟对照。

由 perp_live 每轮在真实决策前调用，使用同一组 K 线、价格和信号独立记账。
首次运行从实盘当时的权益和持仓起步，不用旧 100U 纸面账户冒充实盘对照。
"""
import copy
import datetime as dt
import json
import os

import perp_risk as R

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
STATE = os.path.join(BASE, "state_perp_shadow.json")
LEDGER = os.path.join(ROOT, "data", "binance_perp_shadow.json")

FEE = float(os.environ.get("PERP_FEE", "0.0004"))
LEV = float(os.environ.get("PERP_LEV", "5"))
RISK = float(os.environ.get("PERP_LIVE_RISK", "1.0"))
MAX_POS = int(os.environ.get("PERP_MAX_POS", "12"))
SL_PCT = float(os.environ.get("PERP_SL", "0.08"))
TP_PCT = float(os.environ.get("PERP_TP", "0.12"))
GIVE_BACK = float(os.environ.get("PERP_GIVE_BACK", "0.5"))
TRAIL_ON = os.environ.get("PERP_TRAIL", "0") == "1"
TRAIL_AT = float(os.environ.get("PERP_TRAIL_AT", "0.03"))
TRAIL_DD = float(os.environ.get("PERP_TRAIL_DD", "0.015"))
TRAIL_MIN_GAIN = float(os.environ.get("PERP_TRAIL_MIN_GAIN", "0.0015"))
EXIT_TH = float(os.environ.get("PERP_EXIT_TH", "0.01"))
DAY_STOP = float(os.environ.get("PERP_DAY_STOP", "0.08"))
MIN_NOTIONAL = float(os.environ.get("MIN_NOTIONAL", "5"))
COOLDOWN_MIN = float(os.environ.get("PERP_COOLDOWN_MIN", "60"))


def _load():
    if os.path.exists(STATE):
        try:
            with open(STATE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _save(st):
    st["updated"] = dt.datetime.now().isoformat(timespec="seconds")
    for path, data in ((STATE, st), (LEDGER, ledger(st))):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


def _pnl(pos, price):
    sign = 1 if pos["side"] == "long" else -1
    return (price / pos["entry"] - 1) * sign * pos["notional"]


def equity(st, price):
    return (st["cash"] + sum(_pnl(p, price.get(sym, p.get("last_px") or p["entry"]))
                             for sym, p in st["positions"].items()))


def initialize(live, live_equity, price, now_iso=None):
    """从当前实盘权益/持仓建立一个不包含此前历史的同步起点。"""
    now_iso = now_iso or dt.datetime.now().isoformat(timespec="seconds")
    positions = {}
    unrealized = 0.0
    for sym, p in (live.get("positions") or {}).items():
        cp = copy.deepcopy(p)
        if not cp.get("notional") and cp.get("qty"):
            cp["notional"] = cp["qty"] * cp["entry"]
        cp["last_px"] = price.get(sym, cp.get("last_px") or cp["entry"])
        cp["entry_fee"] = 0.0
        unrealized += _pnl(cp, cp["last_px"])
        positions[sym] = cp
    st = {
        "created": now_iso,
        "updated": now_iso,
        "start_equity": round(float(live_equity), 4),
        "cash": round(float(live_equity) - unrealized, 4),
        "realized": 0.0,
        "positions": positions,
        "trades": [],
        "equity_curve": [],
        "day": {},
        "last_exit": copy.deepcopy(live.get("last_exit") or {}),
        "linked_live_created": live.get("created"),
        "live_net_deposit": float(live.get("net_deposit") or 0),
    }
    return st


def reset_from_live(live, live_equity, price, now_iso=None):
    """丢弃旧对照，按当前实盘权益与持仓重建。"""
    return initialize(live, live_equity, price, now_iso)


def _close(st, sym, px, why, now_ts):
    pos = st["positions"].pop(sym)
    gross = _pnl(pos, px)
    fee = pos["notional"] / pos["entry"] * px * FEE
    net = gross - fee - float(pos.get("entry_fee") or 0)
    st["realized"] += gross - fee
    st["cash"] += gross - fee
    st["last_exit"][sym] = now_ts
    st["trades"].append({
        "ts": dt.datetime.fromtimestamp(now_ts).isoformat(timespec="seconds"),
        "sym": sym, "action": "close", "side": pos["side"], "entry": pos["entry"],
        "price": px, "notional": pos["notional"], "pnl": round(net, 4),
        "reason": why, "fee": round(fee, 6),
    })


def _open(st, sym, side, px, reason, now_ts, notional):
    if notional <= 0:
        return
    fee = notional * FEE
    st["cash"] -= fee
    st["realized"] -= fee
    st["positions"][sym] = {
        "side": side, "entry": px, "qty": notional / px, "notional": round(notional, 4),
        "peak": 0.0, "opened": dt.datetime.fromtimestamp(now_ts).isoformat(timespec="seconds"),
        "session": "", "desc": reason, "last_px": px, "entry_fee": round(fee, 6),
    }
    st["trades"].append({
        "ts": dt.datetime.fromtimestamp(now_ts).isoformat(timespec="seconds"),
        "sym": sym, "action": "open", "side": side, "entry": px, "price": px,
        "notional": round(notional, 4), "pnl": 0.0, "reason": reason, "fee": round(fee, 6),
    })


def advance(st, live, live_equity, price, sigs, group_of, name_of, session_key,
            now_utc, now_ts=None, day_stop=DAY_STOP, cooldown_min=COOLDOWN_MIN,
            allow_open=True, revised=True, stop_bars=None, historical_flow=None):
    """执行一轮独立模拟；返回更新后的 state，不修改 live。"""
    now_ts = now_ts if now_ts is not None else now_utc.timestamp()
    now_iso = now_utc.isoformat(timespec="seconds")
    if st is None:
        st = initialize(live, live_equity, price, now_iso)
        st["equity_curve"].append({
            "date": now_iso[:10], "ts": now_iso, "equity": round(live_equity, 4),
        })
    deposits = float(live.get("net_deposit") or 0)
    prior_deposits = st.get("live_net_deposit")
    if prior_deposits is not None:
        flow = deposits - prior_deposits
    elif historical_flow is not None:
        flow = historical_flow
    else:
        flow = 0.0
    if prior_deposits is not None or historical_flow is not None:
        st["live_net_deposit"] = deposits
    st["cash"] += flow
    st["start_equity"] += flow
    if (st.get("day") or {}).get("open_equity"):
        st["day"]["open_equity"] += flow
    # 服务器止损先于本轮对账，K 线只覆盖上轮结束后已经发生的区间。
    for sym, pos in list(st["positions"].items()):
        if not stop_bars or sym not in stop_bars:
            continue
        opening, high, low = stop_bars[sym]
        is_long = pos["side"] == "long"
        stop = pos["entry"] * (1 - SL_PCT if is_long else 1 + SL_PCT)
        if is_long and low <= stop:
            _close(st, sym, min(opening, stop), "服务器止损", now_ts)
        elif not is_long and high >= stop:
            _close(st, sym, max(opening, stop), "服务器止损", now_ts)
    held_at_start = set(st["positions"])
    st["_price"] = price
    if revised:
        R.day_locked(st, now_utc, equity(st, price), day_stop)
    for sym, pos in list(st["positions"].items()):
        px = price.get(sym)
        if not px:
            continue
        pos["last_px"] = px
        gain = _pnl(pos, px) / pos["notional"] if pos.get("notional") else 0.0
        pos["peak"] = max(float(pos.get("peak") or 0), gain)
        why = ""
        if gain <= -SL_PCT:
            why = "止损 %.1f%%" % (gain * 100)
        elif gain >= TP_PCT:
            why = "止盈 +%.1f%%" % (gain * 100)
        elif pos["peak"] >= TP_PCT * 0.6 and gain <= pos["peak"] * (1 - GIVE_BACK):
            why = "峰值回吐 %.1f%%→%.1f%%" % (pos["peak"] * 100, gain * 100)
        elif TRAIL_ON and pos["peak"] >= TRAIL_AT and (pos["peak"] - gain) >= TRAIL_DD and gain > TRAIL_MIN_GAIN:
            why = "移动止盈 峰值%.1f%%→%.1f%%" % (pos["peak"] * 100, gain * 100)
        elif sym in sigs:
            mom = sigs[sym][1]
            reversed_ = (mom > 0 and pos["side"] == "short") or (mom < 0 and pos["side"] == "long")
            if abs(mom) < EXIT_TH or reversed_:
                why = "信号反转/动量归零"
        if why:
            _close(st, sym, px, why, now_ts)

    eq = equity(st, price)
    if revised:
        locked = R.day_locked(st, now_utc, eq, day_stop)
    else:
        today = now_utc.astimezone(R.TRADING_DAY).date().isoformat()
        if st.get("day", {}).get("date") != today:
            st["day"] = {"date": today, "open_equity": eq}
        baseline = st["day"]["open_equity"]
        locked = not baseline or eq <= baseline * (1 - day_stop)
    if not allow_open or locked:
        return _finish(st, price, live_equity, now_iso)

    candidates = [sym for sym, sig in sigs.items()
                  if sig[0] != "flat" and sym not in held_at_start and price.get(sym)]
    candidates.sort(key=lambda s: (group_of.get(s) == "us", abs(sigs[s][1])), reverse=True)
    if not revised:
        candidates = candidates[:MAX_POS - len(st["positions"])]
    for sym in candidates:
        if len(st["positions"]) >= MAX_POS:
            break
        last = st["last_exit"].get(sym)
        if revised and last is not None and now_ts - last < cooldown_min * 60:
            continue
        side = sigs[sym][0]
        exposure = {s: {**p, "notional": p["notional"] / p["entry"]
                     * price.get(s, p.get("last_px") or p["entry"])}
                    for s, p in st["positions"].items()}
        notional = (R.entry_budget(exposure, side, eq, LEV, RISK, MAX_POS) if revised
                    else eq * LEV * RISK / max(MAX_POS, 1))
        if notional < MIN_NOTIONAL:
            continue
        _open(st, sym, side, price[sym], sigs[sym][2], now_ts, notional)
        st["positions"][sym]["session"] = session_key
    return _finish(st, price, live_equity, now_iso)


def _finish(st, price, live_equity, now_iso):
    eq = equity(st, price)
    today = now_iso[:10]
    curve = [x for x in st.get("equity_curve", []) if x.get("date") != today]
    today_pts = [x for x in st.get("equity_curve", []) if x.get("date") == today]
    pt = {"date": today, "ts": now_iso, "equity": round(eq, 4)}
    st["equity_curve"] = (curve + (today_pts[:1] if today_pts else []) + [pt])[-120:]
    st["_price"] = price
    st["_last_equity"] = eq
    st["_live_equity"] = live_equity
    st["_last_now"] = now_iso
    return st


def summary(st, live_equity=None):
    """给实盘卡片和完整账本使用的轻量对照摘要。"""
    if not st:
        return None
    price = st.get("_price") or {}
    eq = float(st["_last_equity"]) if "_last_equity" in st else equity(st, price)
    live_eq = float(live_equity if live_equity is not None else st.get("_live_equity") or eq)
    start = float(st.get("start_equity") or eq)
    day_open = float((st.get("day") or {}).get("open_equity") or eq)
    closes = [t for t in st.get("trades", []) if t.get("action") == "close"]
    position_rows = []
    for sym, pos in (st.get("positions") or {}).items():
        px = price.get(sym, pos.get("last_px") or pos["entry"])
        position_rows.append({
            "sym": sym, "side": pos["side"], "entry": pos["entry"], "price": px,
            "notional": pos.get("notional"),
            "pnl": round(_pnl(pos, px) - float(pos.get("entry_fee") or 0), 4),
            "desc": pos.get("desc", ""),
        })
    comparable = st.get("live_net_deposit") is not None
    return {
        "comparable": comparable,
        "comparison_status": "可比" if comparable else "不可比：影子现金流历史未核实",
        "created": st.get("created"), "updated": st.get("updated"),
        "start_equity": round(start, 4), "equity": round(eq, 4),
        "day_open": round(day_open, 4),
        "live_net_deposit": st.get("live_net_deposit"),
        "returnPct": round((eq / start - 1) * 100, 2) if start else 0.0,
        "today_ret": round((eq / day_open - 1) * 100, 2) if day_open else 0.0,
        "realized": round(float(st.get("realized") or 0), 4),
        "positions": len(st.get("positions") or {}),
        "position_rows": position_rows,
        "closed": len(closes),
        "live_equity": round(live_eq, 4),
        "equity_gap": round(live_eq - eq, 4) if comparable else None,
        "return_gap_pp": (round((live_eq - eq) / start * 100, 2) if start else 0.0) if comparable else None,
    }


def refresh_summary(previous, live_equity, live_net_deposit):
    """Revalue the displayed comparison between shadow decision ticks."""
    if not previous:
        return previous
    prior_deposits = previous.get("live_net_deposit")
    if prior_deposits is None:
        return {**previous, "comparable": False,
                "comparison_status": "不可比：影子现金流历史未核实",
                "live_equity": round(live_equity, 4), "equity_gap": None,
                "return_gap_pp": None}
    flow = live_net_deposit - prior_deposits
    eq = previous["equity"] + flow
    start = previous["start_equity"] + flow
    daily = float(previous.get("day_open") or previous["equity"]) + flow
    gap = live_equity - eq
    return {**previous, "equity": round(eq, 4), "start_equity": round(start, 4),
            "day_open": round(daily, 4), "live_net_deposit": live_net_deposit,
            "returnPct": round((eq / start - 1) * 100, 2) if start else 0.0,
            "today_ret": round((eq / daily - 1) * 100, 2) if daily else 0.0,
            "live_equity": round(live_equity, 4), "equity_gap": round(gap, 4),
            "return_gap_pp": round(gap / start * 100, 2) if start else 0.0}


def ledger(st):
    price = st.get("_price") or {}
    eq = float(st["_last_equity"]) if "_last_equity" in st else equity(st, price)
    start = float(st.get("start_equity") or eq)
    day_open = float((st.get("day") or {}).get("open_equity") or eq)
    positions = []
    for sym, p in (st.get("positions") or {}).items():
        px = price.get(sym, p.get("last_px") or p["entry"])
        positions.append({
            "sym": sym, "side": p["side"], "entry": p["entry"], "price": px,
            "notional": p["notional"], "margin": round(p["notional"] / LEV, 4),
            "pnl": round(_pnl(p, px) - float(p.get("entry_fee") or 0), 4),
            "pnl_pct": round((_pnl(p, px) - float(p.get("entry_fee") or 0)) / p["notional"] * 100, 2) if p["notional"] else 0,
            "opened": p.get("opened"), "desc": p.get("desc", ""),
        })
    return {
        "generatedAt": st.get("updated"),
        "mode": "模拟对照 · 同信号同价 · 不真实下单",
        "account": {
            "start_equity": round(start, 4), "equity": round(eq, 4),
            "cash": round(st.get("cash") or 0, 4),
            "realized": round(st.get("realized") or 0, 4),
            "returnPct": round((eq / start - 1) * 100, 2) if start else 0.0,
            "today_ret": round((eq / day_open - 1) * 100, 2) if day_open else 0.0,
            "positions": len(positions),
        },
        "positions": positions,
        "trades": (st.get("trades") or [])[::-1],
        "equity_curve": st.get("equity_curve") or [],
    }


def advance_saved(live, live_equity, price, sigs, group_of, name_of, session_key,
                  now_utc, allow_open=True, lookup_flow=None):
    st = _load()
    flow = None
    if st is not None and st.get("live_net_deposit") is None and lookup_flow:
        flow = lookup_flow(st)
    return advance(st, live, live_equity, price, sigs, group_of, name_of,
                   session_key, now_utc, allow_open=allow_open, historical_flow=flow)


def save(st):
    st = dict(st)
    st.pop("_last_now", None)
    _save(st)
    return summary(st)
