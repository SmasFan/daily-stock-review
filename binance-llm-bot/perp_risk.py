"""Shared entry limits for the live, shadow and historical portfolios."""
from zoneinfo import ZoneInfo

TRADING_DAY = ZoneInfo("Asia/Shanghai")


def day_locked(state, now, equity, limit):
    date = now.astimezone(TRADING_DAY).date().isoformat()
    day = state.get("day") or {}
    if day.get("date") != date:
        day = state["day"] = {"date": date, "open_equity": equity}
    baseline = day.get("open_equity") or equity
    if equity <= 0 or equity <= baseline * (1 - limit):
        day["locked"] = True
    return bool(day.get("locked"))


def entry_budget(positions, side, equity, leverage, risk, slots):
    """Cap gross exposure at the configured budget and either side at 2/3."""
    budget = max(0, equity * leverage * risk)
    gross = sum(p["notional"] for p in positions.values())
    directional = sum(p["notional"] for p in positions.values() if p["side"] == side)
    return max(0, min(budget / max(1, slots), budget - gross,
                      budget * 2 / 3 - directional))
