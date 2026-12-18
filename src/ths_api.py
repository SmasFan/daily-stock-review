"""同花顺金融数据服务客户端（官方 REST API）。

数据源：https://fuyao.aicubes.cn （同花顺官方）
认证：X-api-key 请求头（API Key 从 .env / 环境变量读取，不写入代码或 git）

能力：
- 行情快照（单只/批量）
- 历史 K 线（日线，前/后复权）
- 估值快照（PE/PB/PS/PCF）
- 财务指标
- 涨跌停池 / 炸板池 / 连板天梯
- 龙虎榜（全部/机构/游资）
- 热股榜 / 飙升榜 / 个股异动

约定：所有函数失败时返回 None / {}，不抛异常，由调用方回退到腾讯源。
"""
import datetime
import os
from pathlib import Path
import sys
import time
import urllib.parse

import requests

BASE_URL = "https://fuyao.aicubes.cn"
TIMEOUT = 15


def _credentials_path():
    if sys.platform == 'darwin':
        base = Path.home() / 'Library/Application Support'
    elif os.name == 'nt':
        base = Path(os.environ.get('APPDATA') or Path.home() / 'AppData/Roaming')
    else:
        base = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return base / 'hithink-finance/credentials.env'


def api_key():
    """环境变量 > 与官方 Skill 共用的私有凭据 > 兼容旧项目 .env。"""
    key = os.environ.get('HITHINK_FINANCE_API_KEY', '').strip()
    if key:
        return key
    user_file = _credentials_path()
    for path in (user_file, Path(__file__).resolve().parents[1] / '.env'):
        try:
            if path == user_file and (path.is_symlink() or (os.name != 'nt' and path.stat().st_mode & 0o077)):
                continue
            for line in path.read_text(encoding='utf-8').splitlines():
                if line.strip().startswith('HITHINK_FINANCE_API_KEY='):
                    return line.split('=', 1)[1].strip().strip('"').strip("'")
        except (OSError, UnicodeError):
            continue
    return ''


def _request(url, key):
    options = dict(headers={'X-api-key': key}, timeout=TIMEOUT, allow_redirects=False)
    try:
        return requests.get(url, **options)
    except requests.exceptions.ProxyError:
        # 本机代理退出后环境变量可能残留。只对官方域名且本地代理失败时尝试直连。
        proxy = requests.utils.select_proxy(url, requests.utils.get_environ_proxies(url))
        if not url.startswith(BASE_URL + '/') or urllib.parse.urlsplit(proxy or '').hostname not in ('localhost', '127.0.0.1', '::1'):
            raise
        with requests.Session() as session:
            session.trust_env = False
            return session.get(url, **options)


def _get(path, params=None, retries=3, backoff=0.6):
    """GET 请求，返回 data 字段；失败/无 key 返回 None。

    网络异常/限流（429、5xx、超时）自动重试 retries 次（退避 0.6s/1.2s/2.4s），
    避免批量拉取时个别股票因瞬时限流掉到腾讯回退（腾讯日K 现在会被 WAF 拦）。
    业务错误（code != 0，如无此标的）不重试。
    """
    key = api_key()
    if not key:
        return None
    url = BASE_URL + path
    if params:
        qs = urllib.parse.urlencode(params)
        url = url + "?" + qs
    for attempt in range(max(1, retries)):
        try:
            resp = _request(url, key)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise RuntimeError("http %d" % resp.status_code)
            if resp.status_code != 200:
                return None
            data = resp.json()
            if isinstance(data, dict) and data.get('code') in (4001, 5001, 5002, 5003):
                raise RuntimeError('retryable business error')
        except (requests.RequestException, RuntimeError, ValueError):
            if attempt + 1 < retries:
                time.sleep(backoff * (2 ** attempt))
                continue
            return None
        if not isinstance(data, dict) or data.get("code") != 0:
            return None
        return data.get("data")
    return None


def _code_to_thscode(code):
    """6 位代码转 thscode（600xxx.SH / 000xxx.SZ / 30xxxx.SZ / 68xxxx.SH 等）。"""
    code = str(code).strip()
    if "." in code:
        return code
    if len(code) != 6 or not code.isdigit():
        return None
    # 北交所：920/921 新代码段 + 43/83/87/88 老代码段（原先被误判为 .SZ/.SH，导致估值批量接口整批返回空）
    if code.startswith(("92", "43", "83", "87", "88")):
        return code + ".BJ"
    if code.startswith(("6", "9", "5")):
        return code + ".SH"
    return code + ".SZ"


def _is_fund(thscode):
    return thscode.startswith(('5', '15', '16', '18'))


def fetch_snapshot(codes):
    """股票和场内基金分开拉取；基金接口使用单数 thscode。"""
    symbols = list(dict.fromkeys(filter(None, map(_code_to_thscode, codes))))
    out = {}
    for fund, path, param in ((False, '/api/a-share/prices/snapshot', 'thscodes'),
                              (True, '/api/fund/market/snapshot', 'thscode')):
        group = [s for s in symbols if _is_fund(s) == fund]
        for i in range(0, len(group), 100):
            batch = group[i:i + 100]
            data = _get(path, {param: ','.join(batch)}) or {}
            for it in data.get('item') or []:
                symbol = it.get('thscode')
                if symbol not in batch or (it.get('last_price') or 0) <= 0:
                    continue
                code = symbol[:6]
                out[code] = {
                    'name': it.get('name', ''), 'code': code, 'source': 'ths',
                    'price': it['last_price'], 'prevClose': it.get('prev_price'),
                    'open': it.get('open_price'), 'high': it.get('high_price'),
                    'low': it.get('low_price'), 'change': it.get('price_change_ratio_pct'),
                    'volume': it.get('volume'), 'amount': it.get('turnover'),
                    'turnover': it.get('turnover_ratio_pct'),
                }
    return out


def fetch_ticker_list(asset_type="a-share", limit=10000):
    """拉取标的代码表。返回 [{thscode, ticker, name, exchange, asset_type}]。"""
    data = _get("/api/meta/tickers/list", {"asset_type": asset_type, "limit": limit, "offset": 0})
    if not data:
        return []
    return data.get("item") or []


def fetch_snapshot_paged(limit=100, offset=0):
    """全市场行情快照分页。返回 {code6: quote_dict} + total。"""
    data = _get("/api/a-share/prices/snapshot", {"limit": limit, "offset": offset})
    if not data:
        return {}, 0
    total = data.get("total", 0)
    out = {}
    for it in data.get("item") or []:
        code6 = (it.get("thscode") or "")[:6]
        out[code6] = {
            "name": it.get("name", ""),
            "code": code6,
            "price": it.get("last_price"),
            "change": it.get("price_change_ratio_pct"),
            "amount": it.get("turnover"),
            "volume": it.get("volume"),
            "source": "ths",
        }
    return out, total


def fetch_daily_kline(code, days=320):
    """前复权日线升序，days 是目标交易日根数，不是自然日跨度。"""
    ths = _code_to_thscode(code)
    if not ths or days < 1:
        return None
    fund = _is_fund(ths)
    end_ms = int(time.time() * 1000)
    # 给周末、节假日及停牌留余量。基金前复权固定，窗口最多 5 年；股票 10 年。
    span = min(days * 2 + 15, (5 if fund else 10) * 365)
    params = {'thscode': ths, 'interval': '1d', 'start': end_ms - span * 86400000, 'end': end_ms}
    if not fund:
        params['adjust'] = 'forward'
    path = '/api/fund/market/historical' if fund else '/api/a-share/prices/historical'
    data = _get(path, params)
    if not data or not data.get("item"):
        return None
    items = sorted(data["item"], key=lambda x: x["date_ms"])
    out = {
        "dates": [],
        "opens": [], "highs": [], "lows": [], "closes": [], "volumes": [],
    }
    shanghai = datetime.timezone(datetime.timedelta(hours=8))
    for it in items[-days:]:
        if any(it.get(k) is None for k in ('open_price', 'high_price', 'low_price', 'close_price', 'volume')):
            return None
        dt = datetime.datetime.fromtimestamp(it["date_ms"] / 1000, shanghai)
        out["dates"].append(dt.strftime("%Y-%m-%d"))
        out["opens"].append(it.get("open_price"))
        out["highs"].append(it.get("high_price"))
        out["lows"].append(it.get("low_price"))
        out["closes"].append(it.get("close_price"))
        out["volumes"].append(it.get("volume") or 0)
    return out


def fetch_valuations(codes):
    """批量估值快照，返回 {code6: {pe_ttm, pe_mrq, pb_mrq, ps_ttm, pcf_ttm}}。"""
    ths = [_code_to_thscode(c) for c in codes]
    ths = [t for t in ths if t and not _is_fund(t)]
    if not ths:
        return {}
    out = {}
    # 大批量分批（单次 100 只以内，避免 URL 过长）
    for i in range(0, len(ths), 100):
        chunk = ths[i:i + 100]
        data = _get("/api/a-share/valuations/snapshot", {"thscodes": ",".join(chunk)})
        if not data:
            continue
        for it in data.get("item") or []:
            code6 = (it.get("thscode") or "")[:6]
            out[code6] = {
                "pe_ttm": it.get("pe_ttm"), "pe_mrq": it.get("pe_mrq"),
                "pb_mrq": it.get("pb_mrq"), "ps_ttm": it.get("ps_ttm"),
                "pcf_ttm": it.get("pcf_ttm"),
            }
    return out


def extract_financial_summary(fi: dict) -> dict:
    """把 fetch_financial_indicators 的原始分组结果映射为通用摘要字段。

    返回 {revenue_yoy, profit_yoy, roe, gross_margin, net_margin, debt_ratio}（缺省 None）。
    供 run_review 推荐财务栏、build_lowval 质量分等共用，避免多处重复 key 映射。
    """
    if not fi:
        return {}
    g = fi.get("growth", {})
    p = fi.get("profitability", {})
    s = fi.get("solvency", {})
    return {
        "revenue_yoy": g.get("calculate_operating_income_yoy_growth_ratio"),
        "profit_yoy": g.get("calculate_parent_holder_net_profit_yoy_growth_ratio"),
        "roe": p.get("index_weighted_avg_roe"),
        "gross_margin": p.get("sale_gross_margin"),
        "net_margin": p.get("sale_net_interest_ratio"),
        "debt_ratio": s.get("asset_liability_ratio"),
    }


def fetch_financial_indicators(code, report=None):
    """单只股票财务指标（按能力块分组）。

    report: 报告期如 '2026-1'（一季报）/ '2025-4'（年报）。缺省用最近一季。
    返回 {ability: {index_id: value}}，如 {'growth': {'revenue_yoy': '12.3'}, ...}
    """
    ths = _code_to_thscode(code)
    if not ths:
        return {}
    if not report:
        # 财报披露滞后：一季报4月底、中报8月底、三季报10月底、年报次年4月底
        # 5~8月→Q1(今年)、9~10月→Q2(今年)、11~12月→Q3(今年)、1~4月→Q4(去年)
        now = datetime.date.today()
        m = now.month
        if 5 <= m <= 8:
            report = "%d-1" % now.year
        elif 9 <= m <= 10:
            report = "%d-2" % now.year
        elif 11 <= m <= 12:
            report = "%d-3" % now.year
        else:  # 1~4 月：年报(去年 Q4)已披露
            report = "%d-4" % (now.year - 1)
    data = _get("/api/a-share/financials/indicators", {"thscode": ths, "report": report})
    if not data:
        return {}
    out = {}
    for ab in data.get("abilities") or []:
        out[ab.get("ability", "")] = {
            (ind.get("index_id") or ""): ind.get("value")
            for ind in (ab.get("indicators") or [])
        }
    return out


def fetch_limit_up_pool(date=None):
    """涨停股票池。date: yyyy-MM-dd，缺省最近交易日。"""
    params = {"date": date} if date else {}
    data = _get("/api/a-share/special-data/limit-up-pool", params)
    if not data:
        return []
    return data.get("stock_items") or []


def fetch_limit_down_pool(date=None):
    """跌停股票池。"""
    params = {"date": date} if date else {}
    data = _get("/api/a-share/special-data/limit-down-pool", params)
    if not data:
        return []
    return data.get("stock_items") or []


def fetch_limit_break_pool(date=None):
    """炸板股票池。"""
    params = {"date": date} if date else {}
    data = _get("/api/a-share/special-data/limit-break-pool", params)
    if not data:
        return []
    return data.get("stock_items") or []


def fetch_limit_up_ladder():
    """连板天梯（近 30 交易日连板梯队矩阵）。"""
    data = _get("/api/a-share/special-data/limit-up-ladder")
    if not data:
        return {}
    return data


def fetch_dragon_tiger_list(board_type="all", date=None):
    """龙虎榜。board_type: all/org/hot_money。"""
    params = {"board_type": board_type}
    if date:
        params["date"] = date
    data = _get("/api/a-share/special-data/dragon-tiger-list", params)
    if not data:
        return {}
    return data


def fetch_hot_stock_list(period_type="1d"):
    """A股热股榜 Top30。period_type: 1d / intraday。"""
    data = _get("/api/a-share/special-data/hot-stock-list", {"period_type": period_type})
    if not data:
        return []
    return data.get("item") or []


def fetch_skyrocket_list(period_type="1d"):
    """飙升榜 Top30。period_type: 1d / intraday。"""
    data = _get("/api/a-share/special-data/skyrocket-list", {"period_type": period_type})
    if not data:
        return []
    return data.get("item") or []


def fetch_anomaly_list(tag_codes=None):
    """当日个股异动原因列表。tag_codes: LIMIT_UP/LIMIT_DOWN/SHARP_RISE/... 逗号分隔。"""
    params = {"tag_codes": tag_codes} if tag_codes else {}
    data = _get("/api/a-share/special-data/anomaly-analysis-list", params)
    if not data:
        return []
    return data.get("item") or []


def fetch_anomaly_stock(codes):
    """按代码批量查询当日个股异动原因。"""
    ths = [_code_to_thscode(c) for c in codes]
    ths = [t for t in ths if t]
    if not ths:
        return {}
    data = _get("/api/a-share/special-data/anomaly-analysis-stock", {"thscodes": ",".join(ths)})
    if not data:
        return {}
    return data


def available():
    """API key 是否已配置且可用（轻量探测）。"""
    key = api_key()
    return bool(key)
