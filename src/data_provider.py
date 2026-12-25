"""
数据源模块：同花顺官方 API（优先）+ 腾讯行情快照/日K线（回退），带本地 JSON 缓存。

- 实时快照: 同花顺 fuyao.aicubes.cn（官方，需 API Key）→ 失败回退 qt.gtimg.cn
- 日K线: 同花顺官方 → 失败回退 web.ifzq.gtimg.cn（前复权日线，含 OHLCV）
- 缓存: data/cache/ 下按日期缓存，避免重复请求
"""
import json
import os
import re
import time
import urllib.request
from datetime import datetime

from src import ths_api

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(BASE_DIR, "data", "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# 腾讯日K多域名回退：web.ifzq 的 /fqkline/get 会被腾讯 WAF 拦（HTTP 501），newfqkline 与
# proxy.finance.qq.com 镜像可用，依次尝试。
TENCENT_DAILY_URLS = (
    "https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param={sym},day,,,{count},qfq",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{count},qfq",
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{count},qfq",
)
_WAF_LOGGED = set()   # 已报过失败的代码（避免刷屏）
WAF_HITS = 0          # 本次进程内 501 次数（供批量任务汇总）

# K 线缓存最大存活小时数，可用环境变量 CACHE_MAX_AGE_HOURS 覆盖（如 99999 表示只用缓存）。
CACHE_MAX_AGE_HOURS = float(os.environ.get("CACHE_MAX_AGE_HOURS", "20"))


def tencent_symbol(code: str) -> str:
    """腾讯行情前缀：sh=沪市/沪基金/可转债, sz=深市, bj=北交所。"""
    if code.startswith(("sh", "sz", "bj")):
        return code
    if code.startswith(("8", "4", "920", "921")):
        return f"bj{code}"
    if code.startswith(("6", "5", "9", "11", "12", "58", "118")):
        return f"sh{code}"
    return f"sz{code}"


def _get(url: str, timeout: int = 20, encoding: str = "utf-8") -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode(encoding, errors="ignore")


def _tencent_daily_rows(sym: str, count: int):
    """腾讯前复权日K，多域名依次回退；全失败返回 None（501=被 WAF 拦，自动换域名）。"""
    global WAF_HITS
    for tmpl in TENCENT_DAILY_URLS:
        try:
            data = json.loads(_get(tmpl.format(sym=sym, count=count)))
            node = (data.get("data") or {}).get(sym) or {}
            rows = node.get("qfqday") or node.get("day") or []
            if rows:
                return rows
        except Exception as e:
            if "501" in str(e):
                WAF_HITS += 1
            continue
    return None


# ---------------- 实时快照 ----------------

def fetch_quotes(codes, *, execution=False):
    """股票/基金快照：保留同花顺有效值，腾讯逐票补缺及换手率。"""
    codes = list(dict.fromkeys(codes))
    out = ths_api.fetch_snapshot(codes) if not execution and ths_api.available() else {}
    needed = [c for c in codes if c not in out or not out[c].get('name')
              or out[c].get('turnover') is None or out[c].get('change') is None]
    for i in range(0, len(needed), 100):
        batch = needed[i:i + 100]
        url = 'https://qt.gtimg.cn/q=' + ','.join(map(tencent_symbol, batch))
        try:
            raw = _get(url, encoding='gbk')
        except Exception as e:
            print(f'[data] 腾讯快照补查失败: {e}')
            continue
        for code in batch:
            q = parse_quote(raw, code)
            if not q:
                continue
            if code not in out:
                out[code] = q
                continue
            primary = out[code]
            for field, value in q.items():
                if primary.get(field) in (None, ''):
                    primary[field] = value
    return out


def fetch_index_quotes(symbols):
    """批量拉取指数快照（symbol 为完整前缀+代码，如 sh000001 / hkHSI / usIXIC）。"""
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    try:
        raw = _get(url, encoding="gbk")
    except Exception as e:
        print(f"[data] 指数快照拉取失败: {e}")
        return {}
    out = {}
    for sym in symbols:
        q = parse_quote(raw, sym, full_symbol=True)
        if q:
            out[sym] = q
    return out


def parse_quote(raw: str, code: str, full_symbol: bool = False):
    sym = code if full_symbol else tencent_symbol(code)
    m = re.search(rf'v_{sym}="([^"]*)";', raw)
    if not m:
        return None
    p = m.group(1).split("~")
    if len(p) < 6:
        return None

    def f(i, d=None):
        try:
            v = p[i]
            return float(v) if v != "" else d
        except (ValueError, IndexError):
            return d

    def s(i, d=""):
        try:
            return p[i] if p[i] != "" else d
        except IndexError:
            return d

    amount_10k = f(37, 0) or 0
    price = f(3, 0) or 0
    prev_close = f(4, 0) or 0
    high = f(33, 0) or 0
    low = f(34, 0) or 0
    change_pct = ((price / prev_close - 1) * 100) if prev_close else (f(32, 0) or 0)
    stamp = s(30)
    timestamp = (f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} "
                 f"{stamp[8:10]}:{stamp[10:12]}:{stamp[12:14]}"
                 if len(stamp) == 14 and stamp.isdigit() else None)
    return {
        "quote_time": timestamp,
        "limit_up": f(47),
        "limit_down": f(48),
        "name": s(1, code),
        "code": code,
        "price": price,
        "prevClose": prev_close,
        "open": f(5, 0) or 0,
        "high": high,
        "low": low,
        "change": round(change_pct, 2),
        "volume": int(f(36, 0) or 0),
        "amount": amount_10k * 10000,
        "turnover": f(38, 0) or 0,
        "pe": f(39, None),
        "pb": f(46, None),
        "weiBi": f(49, 0) or 0,
        "volumeRatio": f(51, None),
    }


# ---------------- 日K线 ----------------

def _cache_path(key: str) -> str:
    return os.path.join(CACHE_DIR, f"kline_{key}.json")


def fetch_daily_kline(code: str, count: int = 320, use_cache: bool = True,
                      cache_max_age_hours: float = None):
    """拉取前复权日K线，返回 {dates, opens, closes, highs, lows, volumes}。带缓存。"""
    if count < 1:
        raise ValueError('日线根数必须为正数')
    cp = _cache_path(code)
    short_cache = None
    if use_cache and os.path.exists(cp):
        age = time.time() - os.path.getmtime(cp)
        if age < (cache_max_age_hours if cache_max_age_hours is not None else CACHE_MAX_AGE_HOURS) * 3600:
            try:
                with open(cp, "r", encoding="utf-8") as fp:
                    cached = json.load(fp)
                if len(cached['dates']) >= count:
                    return {key: values[-count:] for key, values in cached.items()}
                short_cache = cached
            except (OSError, ValueError, KeyError, TypeError):
                pass
    sym = tencent_symbol(code)
    # 同花顺按股票、ETF 分流；上市时间短或长期停牌时取更完整的一份，不拼接复权序列。
    k = None
    if ths_api.available() and code.isdigit() and len(code) == 6:
        try:
            k = ths_api.fetch_daily_kline(code, days=count)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    rows = None if k and len(k['dates']) >= count else _tencent_daily_rows(sym, count)
    if k and len(k['dates']) >= len(rows or []):
        out = k
    elif not rows:
        # 同花顺失败 + 腾讯三域名都没数据：只报一次，不再逐轮刷屏
        if code not in _WAF_LOGGED:
            _WAF_LOGGED.add(code)
            print(f"[data] {code} 日K拉取失败: 同花顺无数据且腾讯多域名无返回(WAF/不支持该标的)")
        return short_cache
    else:
        rows = rows[-count:]
        out = {'dates': [r[0] for r in rows],
               'opens': [float(r[1]) for r in rows],
               'closes': [float(r[2]) for r in rows],
               'highs': [float(r[3]) for r in rows],
               'lows': [float(r[4]) for r in rows],
               'volumes': [float(r[5]) if len(r) > 5 else 0.0 for r in rows]}
    try:
        with open(cp, "w", encoding="utf-8") as fp:
            json.dump(out, fp)
    except Exception:
        pass
    return out


def fetch_daily_kline_batch(codes, count: int = 320, sleep: float = 0.3):
    """批量拉取，带限速防反爬。返回 {code: kline_dict}。失败清单在末尾汇总一条。"""
    out = {}
    failed = []
    before = WAF_HITS
    for c in codes:
        k = fetch_daily_kline(c, count=count)
        if k and len(k["closes"]) >= 30:
            out[c] = k
        else:
            failed.append(c)
        time.sleep(sleep)
    if failed:
        print("[data] 日K失败 %d/%d 只: %s%s" % (
            len(failed), len(codes), ",".join(failed[:12]),
            " …" if len(failed) > 12 else ""))
        if WAF_HITS > before:
            print("[data] 其中腾讯 WAF 拦截(501) %d 次，已自动切换备用域名" % (WAF_HITS - before))
    return out


def fetch_daily_kline_long(code: str, count: int = 320, min_days: int = 750,
                           use_cache: bool = True, cache_max_age_hours: float = None):
    """拉取前复权日K，支持超过 640 根的长历史（腾讯单次上限 640，分页向后翻）。

    返回 {dates, opens, closes, highs, lows, volumes}，升序。带缓存（key 含 count）。
    当单次接口返回不足 min_days 时，按最旧日期向前翻页直至凑够 count 或到最早数据。
    """
    cp = _cache_path(f"long_{code}_{count}")
    if use_cache and os.path.exists(cp):
        age = time.time() - os.path.getmtime(cp)
        if age < (cache_max_age_hours if cache_max_age_hours is not None else CACHE_MAX_AGE_HOURS) * 3600:
            try:
                with open(cp, "r", encoding="utf-8") as fp:
                    return json.load(fp)
            except Exception:
                pass
    sym = tencent_symbol(code)
    PAGE = 640
    rows_all = []
    start_hint = "1990-01-01"
    # 腾讯接口：param=sym,day,start,end,count,qfq。count 上限 640，返回的是 [start,end] 内最后 count 根。
    # 通过循环把 end 不断设为当前最旧日期的前一天来翻页。
    end = datetime.now().strftime("%Y-%m-%d")
    LONG_URLS = (
        "https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param={p}",
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={p}",
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={p}",
    )
    for _ in range(12):
        param = f"{sym},day,{start_hint},{end},{PAGE},qfq"
        rows = []
        for tmpl in LONG_URLS:
            try:
                raw = _get(tmpl.format(p=param))
                data = json.loads(raw)
                node = data["data"][sym]
                rows = node.get("qfqday") or node.get("day") or []
                if rows:
                    break
            except Exception:
                continue
        if not rows:
            break
        rows_all = rows + rows_all
        first_date = rows[0][0]
        if len(rows) < PAGE:
            break
        end = first_date
        if len(rows_all) >= count and count > 0:
            break
        time.sleep(0.2)

    if not rows_all:
        return None
    # 截取需要的根数（保留最近 count 根）
    rows = rows_all[-count:] if count > 0 and len(rows_all) > count else rows_all
    # 分页接口对大 count 请求存在数据更新延迟（最新 1-2 个交易日可能缺失），
    # 用单次小请求(320根)核对并补齐最新交易日，避免回测数据滞后。
    try:
        param_l = f"{sym},day,,,{320},qfq"
        rows_l = []
        for tmpl in LONG_URLS:
            try:
                raw_l = _get(tmpl.format(p=param_l))
                data_l = json.loads(raw_l)
                node_l = data_l["data"][sym]
                rows_l = node_l.get("qfqday") or node_l.get("day") or []
                if rows_l:
                    break
            except Exception:
                continue
        if rows_l:
            latest_existing = rows[-1][0] if rows else ""
            # 用日期映射补齐缺失的最新交易日（按日期去重，保留小请求的更新版本）
            merged = {r[0]: r for r in rows}
            for r in rows_l:
                if r[0] > latest_existing:
                    merged[r[0]] = r
            rows = [merged[k] for k in sorted(merged.keys())]
    except Exception:
        pass
    dates, opens, closes, highs, lows, vols = [], [], [], [], [], []
    for r in rows:
        dates.append(r[0])
        opens.append(float(r[1]))
        closes.append(float(r[2]))
        highs.append(float(r[3]))
        lows.append(float(r[4]))
        vols.append(float(r[5]) if len(r) > 5 else 0.0)
    out = {"dates": dates, "opens": opens, "closes": closes,
           "highs": highs, "lows": lows, "volumes": vols}
    try:
        with open(cp, "w", encoding="utf-8") as fp:
            json.dump(out, fp)
    except Exception:
        pass
    return out


def fetch_daily_kline_us(sym: str, count: int = 320, use_cache: bool = True,
                         cache_max_age_hours: float = None):
    """拉取美股指数/个股日K（腾讯 usfqkline 接口），支持长历史翻页。

    sym 为完整前缀+代码（如 usDJI / usIXIC / usINX）。
    返回 {dates, opens, closes, highs, lows, volumes}，升序。带缓存（key 含 count）。
    """
    cp = _cache_path(f"us_{sym}_{count}")
    if use_cache and os.path.exists(cp):
        age = time.time() - os.path.getmtime(cp)
        if age < (cache_max_age_hours if cache_max_age_hours is not None else CACHE_MAX_AGE_HOURS) * 3600:
            try:
                with open(cp, "r", encoding="utf-8") as fp:
                    return json.load(fp)
            except Exception:
                pass
    PAGE = 640
    rows_all = []
    end = datetime.now().strftime("%Y-%m-%d")
    for _ in range(12):
        url = (f"https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get"
               f"?param={sym},day,1990-01-01,{end},{PAGE},qfq")
        try:
            raw = _get(url)
            data = json.loads(raw)
            node = data["data"][sym]
            rows = node.get("qfqday") or node.get("day") or []
        except Exception:
            break
        if not rows:
            break
        rows_all = rows + rows_all
        first_date = rows[0][0]
        if len(rows) < PAGE:
            break
        end = first_date
        if len(rows_all) >= count and count > 0:
            break
        time.sleep(0.2)
    if not rows_all:
        return None
    rows = rows_all[-count:] if count > 0 and len(rows_all) > count else rows_all
    dates, opens, closes, highs, lows, vols = [], [], [], [], [], []
    for r in rows:
        dates.append(r[0])
        opens.append(float(r[1]))
        closes.append(float(r[2]))
        highs.append(float(r[3]))
        lows.append(float(r[4]))
        vols.append(float(r[5]) if len(r) > 5 else 0.0)
    out = {"dates": dates, "opens": opens, "closes": closes,
           "highs": highs, "lows": lows, "volumes": vols}
    try:
        with open(cp, "w", encoding="utf-8") as fp:
            json.dump(out, fp)
    except Exception:
        pass
    return out


def fetch_index_kline(sym: str, count: int = 320, use_cache: bool = True,
                      cache_max_age_hours: float = None):
    """拉取指数日K（含前缀的完整符号，如 sh000001 / sz399001 / hkHSI / usIXIC）。

    根据前缀选择接口：us 前缀走 usfqkline（美股），其余走 fqkline。
    返回 {dates, opens, closes, highs, lows, volumes}，升序。带缓存（key 含 count）。
    """
    if sym.startswith("us"):
        return fetch_daily_kline_us(sym, count=count, use_cache=use_cache,
                                    cache_max_age_hours=cache_max_age_hours)
    cp = _cache_path(f"idx_{sym}_{count}")
    if use_cache and os.path.exists(cp):
        age = time.time() - os.path.getmtime(cp)
        if age < (cache_max_age_hours if cache_max_age_hours is not None else CACHE_MAX_AGE_HOURS) * 3600:
            try:
                with open(cp, "r", encoding="utf-8") as fp:
                    return json.load(fp)
            except Exception:
                pass
    urls = [
        f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{count},qfq",
        f"https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get?param={sym},day,,,{count},qfq",
        f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{count},qfq",
    ]
    rows = []
    for url in urls:
        try:
            raw = _get(url)
            data = json.loads(raw)
            node = data["data"][sym]
            rows = node.get("qfqday") or node.get("day") or []
            if rows:
                break
        except Exception:
            continue
    if not rows:
        return None
    dates, opens, closes, highs, lows, vols = [], [], [], [], [], []
    for r in rows:
        dates.append(r[0])
        opens.append(float(r[1]))
        closes.append(float(r[2]))
        highs.append(float(r[3]))
        lows.append(float(r[4]))
        vols.append(float(r[5]) if len(r) > 5 else 0.0)
    out = {"dates": dates, "opens": opens, "closes": closes,
           "highs": highs, "lows": lows, "volumes": vols}
    try:
        with open(cp, "w", encoding="utf-8") as fp:
            json.dump(out, fp)
    except Exception:
        pass
    return out


def fetch_intraday_trend(code: str, ndays: int = 1) -> dict:
    """拉取 A 股当日/近日分时（东方财富 trends2，push2 主域名）。

    返回 {"date": ..., "pre_close": ..., "name": ..., "trends": [
        {"time": "09:30", "price": 55.26, "avg": 55.28, "volume": 1234, "amount": ...}, ...
    ]} 或 None。分时约 241 点/日（09:30-15:00），跨日需 ndays>1（同花顺/东财一般仅当日）。
    """
    code = str(code).zfill(6)
    if not code.isdigit() or len(code) != 6:
        return None
    secid = ("0." if code.startswith(("0", "3")) else "1.") + code
    url = ("https://push2.eastmoney.com/api/qt/stock/trends2/get"
           "?secid=%s&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
           "&fields2=f51,f52,f53,f54,f55,f56,f57,f58&ndays=%d&iscr=0" % (secid, ndays))
    try:
        raw = _get(url)
        data = json.loads(raw)
        node = data.get("data") or {}
        trends = node.get("trends") or []
        if not trends:
            return None
        out = []
        for row in trends:
            # row: 日期 时间,价格,均价?,量,额,... 变体按 f52.. 解析
            p = row.split(",")
            # 常见: "2026-09-04 09:30,55.26,55.28,0,0,.." / 有时 3 列
            day, hm = p[0].split(" ")
            def _f(i):
                try:
                    return float(p[i])
                except (ValueError, IndexError):
                    return None
            out.append({
                "time": day + " " + hm,
                "price": _f(1),
                "avg": _f(2),
                "volume": _f(3) if len(p) > 3 else None,
                "amount": _f(4) if len(p) > 4 else None,
            })
        return {"date": node.get("date") or out[0]["time"][:10],
                "name": node.get("name"), "pre_close": node.get("preClose")
                or node.get("preSettlement"), "trends": out}
    except Exception:
        return None


def fetch_minute_kline(code, scale=5, datalen=240, use_cache=True):
    """新浪分钟K线（1/5/15/30/60 分）。返回 {dates[], opens[], closes[], highs[], lows[], volumes[]}
    或 None。scale=1 时 datalen≤240（约一天）；5/15/30/60 可取多日。
    """
    code = str(code).zfill(6)
    if not code.isdigit() or len(code) != 6:
        return None
    symbol = ("sh" if code.startswith("6") else "sz") + code
    cache_key = "min_{}_{}_{}".format(symbol, scale, datalen)
    cp = os.path.join(CACHE_DIR, cache_key + ".json")
    if use_cache and os.path.exists(cp):
        try:
            with open(cp, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    url = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/var%%20_x=/CN_MarketDataService.getKLineData"
           "?symbol=%s&scale=%d&ma=no&datalen=%d" % (symbol, scale, datalen))
    try:
        ua = UA["User-Agent"] if isinstance(UA, dict) else UA
        req = urllib.request.Request(url, headers={"User-Agent": ua,
                                                   "Referer": "https://finance.sina.com.cn"})
        raw = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
        i = raw.find('[{"day"')
        if i < 0:
            return None
        j = raw.rfind('}]') + 2
        arr = json.loads(raw[i:j])
        dates, opens, closes, highs, lows, vols, amts = [], [], [], [], [], [], []
        for r in arr:
            dates.append(r["day"])
            opens.append(float(r["open"]))
            closes.append(float(r["close"]))
            highs.append(float(r["high"]))
            lows.append(float(r["low"]))
            vols.append(float(r.get("volume", 0) or 0))
            amts.append(float(r.get("amount", 0) or 0))
        out = {"dates": dates, "opens": opens, "closes": closes,
               "highs": highs, "lows": lows, "volumes": vols,
               "amounts": amts, "scale": scale}
        try:
            with open(cp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False)
        except Exception:
            pass
        return out
    except Exception:
        return None
