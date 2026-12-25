"""A 股模拟盘的交易时钟、行情验证与成交数量。"""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")


def now_cn():
    return datetime.now(SHANGHAI)


def in_session(now=None):
    now = now or now_cn()
    if now.tzinfo:
        now = now.astimezone(SHANGHAI)
    hm = now.strftime("%H:%M:%S")
    return now.weekday() < 5 and ("09:30:00" <= hm <= "11:30:00"
                                 or "13:00:00" <= hm <= "15:00:00")


def session_at(date, hms):
    try:
        return in_session(datetime.fromisoformat(f"{date} {hms}"))
    except ValueError:
        return False


def previous_session(date):
    from src import data_provider as dp

    bars = dp.fetch_index_kline("sh000001", count=12, cache_max_age_hours=0.25) or {}
    prior = max((d for d in bars.get("dates", []) if d < date), default=None)
    if prior and datetime.fromisoformat(date) - datetime.fromisoformat(prior) <= timedelta(days=10):
        return prior
    return None


def fresh_quote(quote, date, hms):
    if not quote:
        return False
    px = quote.get("price")
    if not px or not isfinite(px) or px <= 0:
        return False
    try:
        tick = datetime.fromisoformat(quote.get("quote_time") or "")
        current = datetime.fromisoformat(f"{date} {hms}")
        return tick.date() == current.date() and -5 <= (current - tick).total_seconds() <= 120
    except (TypeError, ValueError):
        return False


def can_fill(code, quote, date, hms, side):
    if not session_at(date, hms) or not fresh_quote(quote, date, hms):
        return False
    if quote.get("suspended") or not (quote.get("volume") or 0) > 0:
        return False
    explicit = quote.get("limit_up" if side == "buy" else "limit_down")
    previous = quote.get("prevClose")
    if not explicit and not previous:
        return False
    if not explicit:
        # 行情缺少涨跌停价时按板块和风险警示估算；优先使用交易所快照里的实际限价。
        name = (quote.get("name") or "").upper()
        if code.startswith(("30", "68")):
            rate = "0.20"
        elif code.startswith(("43", "83", "87", "88", "92")):
            rate = "0.30"
        else:
            rate = "0.05" if name.lstrip("*").startswith("ST") else "0.10"
        tick = Decimal("0.001" if code.startswith(("5", "15", "16", "18")) else "0.01")
        sign = 1 if side == "buy" else -1
        explicit = float((Decimal(str(previous)) * (1 + sign * Decimal(rate)))
                         .quantize(tick, rounding=ROUND_HALF_UP))
    return quote["price"] < explicit if side == "buy" else quote["price"] > explicit


def lot_size(code):
    return 200 if code.startswith("68") else 100


def buy_quantity(code, price, budget, fee):
    lot = lot_size(code)
    return max(0, int((budget + 1e-9) / (price * (1 + fee) * lot)) * lot)


def sellable(pos, date, trades=()):
    """新账本记录当日锁仓量，旧账本以可用的入场日期辨认整笔锁仓。"""
    shares = pos["shares"]
    if pos.get("locked_date") == date:
        return max(0, shares - pos.get("locked_shares", 0))
    bought = pos.get("buy_date") or pos.get("buy_time") or ""
    if bought[:10] >= date:
        return 0
    today_buys = sum(t["shares"] for t in trades
                     if t.get("action") == "buy" and t.get("code") == pos["code"]
                     and (t.get("date") or (t.get("ts") or "")[:10]) == date)
    return max(0, shares - today_buys)


def lock_buy(pos, date, shares):
    previous = pos.get("locked_shares", 0) if pos.get("locked_date") == date else 0
    pos["locked_date"] = date
    pos["locked_shares"] = previous + shares


def sell_quantity(pos, date, requested, trades=()):
    available = sellable(pos, date, trades)
    if available == pos["shares"] and requested >= available:
        # 历史零股只允许随剩余仓位一次卖出。
        return available
    lot = lot_size(pos["code"])
    return max(0, min(requested, available) // lot * lot)
