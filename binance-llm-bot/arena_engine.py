#!/usr/bin/env python3
"""多策略竞技场引擎 (Demo 合约, 真实下单) — 6 个策略共用 100U / 23 只 TradFi 永续

为什么这样设计（2026-11-10，见 backtest/arena.py + arena_results.csv）:
  * 分池赛马是假的：S1 在 13 标上 +26.8%，换成 5 只就 -28.4%。
    比出来的是「谁分到的票好」，不是「谁策略好」。所以 6 个策略跑同一批 23 标。
  * 币安是单向持仓：同一只票两个策略一个多一个空会净额抵消、止损互踩。
    所以做 **symbol 级仲裁** —— 每只票同一时刻只归一个策略：
    空仓时按胜率优先级（S1 > S5 > S2 > S6 > S4）取第一个出信号的策略开仓；
    持仓期间平仓/离场只由「开仓那个策略」决定，其他策略不得移动这笔仓位。
  * 每个策略独立记账（trades 里打 strategy 标签），胜率和收益互不污染。

策略（全池 23 标回测，每策略独立 100U / 5x / 双边 0.04%）:
  S1 日内双向  权重 60%  +19.2% 胜率 57.4% 样本外 +17.3%   ← 唯一三把尺子都赢（保留）
  S5 区间突破  权重 20%  +1.5%  胜率 30.4% 样本外 +16.2%   ← 保留
  S2/S4/S6     权重 8/5/7%  2026-11-17 起换统一多因素打分器（direction_score.py），
               都能自由判断多空、不再纯多死扛；三方案对比见 backtest/unified_compare.py：
               方案B 组合 +13.2% / MDD 15.9% / 样本外 +15.6%（胜 S1/S5 不变），
               三策略胜率 S2 35%→70% / S6 38%→66% / S4 46%→52%。
  S3 双均线    不上线（-25.3%，两次回测都翻负）

口径差异（重要）: 第一版**不接 profit_guard 分批止盈/移动止盈**，只用固定止损 +
信号离场。回测里 S1 用了 PG_SHORT（1% 保本 / 2% 平半 / 3.5% 破 SMA20 落袋），
上线版的行为会更「粗」，实盘胜率可能略低于回测；等跑够样本再决定是否接入。
"""
import os
import sys
import json
import time
import logging
from datetime import datetime

import ccxt
from dotenv import load_dotenv

BASE = os.path.dirname(os.path.abspath(__file__))
# 必须先加载 .env 再 import intraday_signal：其模块级阈值在导入时求值。
load_dotenv(os.path.join(BASE, '.env'))

import algo_tools          # noqa: E402  显式 Algo 条件单 API (STOP)
import pos_guard           # noqa: E402  方向/规模守卫
import intraday_signal as isig  # noqa: E402  日线定方向 + 1h 择时
import direction_score as dscore  # noqa: E402  统一多因素打分（S2/S4/S6 双向）

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
for _n in ('httpx', 'httpx2', 'httpcore', 'openai', 'urllib3'):
    logging.getLogger(_n).setLevel(logging.WARNING)
log = logging.getLogger('arena')

# ARENA_MODE=paper：主网公开行情 + 本地虚拟账本（不调任何下单/账户接口，用于正式行情下的模拟交易）
# 默认 live：沿用原行为（BN_DEMO=1 走 Demo，BN_DEMO=0 走主网真实下单）
MODE = os.environ.get('ARENA_MODE', 'live').lower()
PAPER = MODE == 'paper'
BN_DEMO = os.environ.get('BN_DEMO', '1').lower() not in ('0', 'false', 'off', 'no')
STATE_FILE = os.path.join(BASE, 'state_arena_paper.json' if PAPER else 'state_arena.json')
STATUS_JSON = os.path.join(BASE, '..', 'data', 'binance_arena.json')
START_EQUITY = float(os.environ.get('ARENA_START', '100'))
LEV = float(os.environ.get('LEV', '5'))
FEE = 0.0004
PROXY = os.environ.get('PROXY', '' if sys.platform == 'darwin' else 'socks5h://172.25.16.1:10808')
LOOP_MIN = float(os.environ.get('ARENA_LOOP_MIN', os.environ.get('LOOP_MIN', '15')))
# 状态刷新频率（秒）：只重写 data/binance_arena.json（权益/浮动/持仓快照），
# 不做交易决策。让顶栏/状态页的权益更实时，而交易决策仍按 LOOP_MIN 走。
STATUS_SEC = float(os.environ.get('ARENA_STATUS_SEC', '60'))
DRY = os.environ.get('ARENA_DRY', '0').lower() not in ('0', 'false', 'off', 'no')
MIN_NOTIONAL = float(os.environ.get('MIN_NOTIONAL', '5'))
# 同一标的平仓后的冷却时间（分钟）：防止「止损→立刻重开→再止损」的连环亏
COOLDOWN_MIN = float(os.environ.get('ARENA_COOLDOWN_MIN', '20'))

# 2026-12-22 复盘实验（先跑一周 paper）：
# ① S1 空头腿关闭——4 天里 9 笔空单全开在 20 日动量 -3.5%~-31% 的追跌位，合计 -10.24U；
# ② 账户级连亏熔断——12-20 18:09→12-22 05:09 连续 17 笔亏损 -11.25U（占全部亏损 90%），
#    期间没有任何刹车。连续 N 笔平仓亏损即停开仓 H 小时，已有仓位照常止损/离场。
S1_SHORT_OK = os.environ.get('ARENA_S1_SHORT', '0').lower() in ('1', 'true', 'on', 'yes')
CB_LOSS_N = int(os.environ.get('ARENA_CB_N', '3'))
CB_PAUSE_H = float(os.environ.get('ARENA_CB_HOURS', '6'))

# 23 只（剔除了 1h 数据异常的 KORU 跳变 1840%、XYZ 跳变 153%）
SYMBOLS = ['AMZN', 'COIN', 'CRCL', 'EWJ', 'GOOGL', 'HOOD', 'INTC', 'META', 'MSTR',
           'MU', 'NVDA', 'PAYP', 'PLTR', 'QQQ', 'SAMSUNG', 'SKHYNIX', 'SOXL',
           'SOXS', 'SPY', 'TSLA', 'XAG', 'XAU', 'XPT']
CN_NAME = {'AMZN': '亚马逊', 'COIN': 'Coinbase', 'CRCL': 'Circle', 'EWJ': '日本ETF',
           'GOOGL': '谷歌', 'HOOD': 'Robinhood', 'INTC': '英特尔', 'META': 'Meta',
           'MSTR': '微策略', 'MU': '美光', 'NVDA': '英伟达', 'PAYP': 'PayPal',
           'PLTR': 'Palantir', 'QQQ': '纳指ETF', 'SAMSUNG': '三星', 'SKHYNIX': 'SK海力士',
           'SOXL': '半导体3倍多', 'SOXS': '半导体3倍空', 'SPY': '标普ETF',
           'TSLA': '特斯拉', 'XAG': '白银', 'XAU': '黄金', 'XPT': '铂金'}


def sym_of(name):
    return name + '/USDT:USDT'


def sma(closes, w):
    return sum(closes[-w:]) / w if closes is not None and len(closes) >= w else None


# ------------------------------------------------------------------ 信号纯函数
# 入参 ctx: {'o','h','l','c' 为 1h 序列, 'd' 为日线收盘, 'ma20','ma50','ma200',
#            'entry'(持仓时), 'price'}；holding: 'long'/'short'/None。
# 返回：持仓时返回同向表示继续持有、None 表示离场；空仓时返回开仓方向或 None。
# 全部与 backtest/arena.py 的 sim_* 一一对应，改一边必须同步另一边。

def sig_hybrid(ctx, holding):
    """S1 日线 20 根 ±2% 定方向 + 1h 12 根 ±1% 且过 SMA200。

    默认只做多（ARENA_S1_SHORT=1 恢复双向）：信号本质是 20 日动量追势，
    跌了 20~30% 才转空，正好空在反弹起点（2026-12-18~22 实测 9 笔空单亏 -10.24U）。
    关闭时已有空单也返回 None，让它们按信号离场。
    """
    daily = isig.daily_dir(ctx['d'], short_ok=S1_SHORT_OK)
    ex = isig.exec_signal(ctx['c'])
    if daily.get('dir') is None and holding is None:
        return None
    tgt = isig.target(daily, ex, holding_side=holding)
    if tgt == 'short' and not S1_SHORT_OK:
        return None
    return tgt


def sig_daily_trend(ctx, holding):
    """S2 只做多：日线 20 根动量 > 2% 且收盘在日线 SMA50 上方。

    持仓时再用实时价防守一次：盘中跌破日线 SMA50 就先离场。
    否则一根 -18% 的 K 线要等到第二天日线收盘才反应（2026-11-12 SOXS 实例）。
    """
    d = ctx['d']
    if len(d) < 21:
        return None
    mom = d[-1] / d[-21] - 1
    ma50d = sma(d, 50)
    ok = mom > 0.02 and (ma50d is None or d[-1] > ma50d)
    if ok and holding == 'long' and ma50d:
        px = ctx.get('price')
        if px and px < ma50d:
            return None
    return 'long' if ok else None


def sig_trend_ma(ctx, holding):
    """S3 1h SMA20 vs SMA50 双向（回测垫底，默认不上线，保留以便对比）。"""
    fast, slow, px = ctx['ma20'], ctx['ma50'], ctx['price']
    if fast is None or slow is None:
        return None
    if holding == 'long':
        return 'long' if (fast > slow and px >= fast) else None
    if holding == 'short':
        return 'short' if (fast < slow and px <= fast) else None
    if fast > slow:
        return 'long'
    return 'short' if fast < slow else None


def sig_rebound(ctx, holding):
    """S4 1h 收盘低于 SMA20 达 4% 且收阳做多；回 SMA20 或 +3% 离场。"""
    ma20, c, o, px = ctx['ma20'], ctx['c'], ctx['o'], ctx['price']
    if ma20 is None or len(c) < 2:
        return None
    if holding == 'long':
        entry = ctx.get('entry') or 0
        gain = (px / entry - 1) * 100 if entry else 0.0
        if px >= ma20 or gain >= 3.0:
            return None
        return 'long'
    if c[-1] < o[-1] and px / ma20 - 1 <= -0.04:
        return 'long'
    return None


def sig_breakout(ctx, holding):
    """S5 1h 收盘破前 24 根高/低 0.2% 追单；回中轨（SMA50）或反向破位离场。"""
    c, h, l, px, ma50 = ctx['c'], ctx['h'], ctx['l'], ctx['price'], ctx['ma50']
    if len(c) < 26:
        return None
    hi, lo = max(h[-25:-1]), min(l[-25:-1])
    if holding == 'long':
        if px < lo * 0.998 or (ma50 is not None and px < ma50):
            return None
        return 'long'
    if holding == 'short':
        if px > hi * 1.002 or (ma50 is not None and px > ma50):
            return None
        return 'short'
    if px > hi * 1.002:
        return 'long'
    if px < lo * 0.998:
        return 'short'
    return None


def sig_grid(ctx, holding):
    """S6 只做多：跌到 SMA200 下沿 -5% 买入，回到 -3% 或冲出 ±7% 离场。"""
    ma200, px = ctx['ma200'], ctx['price']
    if ma200 is None:
        return None
    low, high, out_lo, out_hi = ma200 * 0.95, ma200 * 0.97, ma200 * 0.93, ma200 * 1.07
    if holding == 'long':
        if px >= high or px < out_lo or px > out_hi:
            return None
        return 'long'
    if out_lo <= px <= low:
        return 'long'
    return None


# 权重来自 23 标全池回测（60/20/8/7/5），S3 权重 0 = 不上线。
# 2026-11-17 方案 B：S2/S4/S6 换成统一多因素打分器（都能自由多空，权重配比区分性格），
# S1/S5 保留各自验证过的最强参数。回测（unified_compare.py）组合 +13.2% / OOS +15.6%，
# 优于现状 +11.2% / +13.3%；详见 direction_score.py 与 backtest/unified_compare.py。
_sig_s2, _sl_s2 = dscore.make_score_signal('S2')
_sig_s6, _sl_s6 = dscore.make_score_signal('S6')
_sig_s4, _sl_s4 = dscore.make_score_signal('S4')
STRATS = [
    dict(id='S1', name='日内择时', weight=0.60, max_pos=6, sl=0.02, risk=1.0, fn=sig_hybrid,
         note='日线定方向 + 1h 择时，多空双向' if S1_SHORT_OK
              else '日线定方向 + 1h 择时，只做多（空头腿关闭）'),
    dict(id='S5', name='区间突破', weight=0.20, max_pos=2, sl=0.025, risk=0.5, fn=sig_breakout,
         note='破前 24 根高/低追单，半仓'),
    dict(id='S2', name='趋势打分', weight=0.08, max_pos=2, sl=_sl_s2, risk=1.0, fn=_sig_s2,
         note='统一打分·趋势权重(1,0,2,2,0)，双向'),
    dict(id='S6', name='均衡打分', weight=0.07, max_pos=2, sl=_sl_s6, risk=1.0, fn=_sig_s6,
         note='统一打分·均衡权重(1,1,1,1,1)，双向'),
    dict(id='S4', name='反转打分', weight=0.05, max_pos=1, sl=_sl_s4, risk=0.5, fn=_sig_s4,
         note='统一打分·反转权重(0,0,0,0,3)，半仓双向'),
]
STRAT_BY_ID = {s['id']: s for s in STRATS}

# 同一 23 标的池、同一 2026-06-20~12-18 半年窗口的历史对照。
# 这些字段只用于状态页展示，不参与当前开平仓决策。
BACKTEST_STATS = {
    'S1': {'window': '半年', 'return_pct': 0.4, 'mdd_pct': 13.8, 'sharpe': 0.16},
    'S5': {'window': '半年', 'return_pct': -17.1, 'mdd_pct': 26.0, 'sharpe': -0.42},
    'S2': {'window': '半年', 'return_pct': -30.8, 'mdd_pct': 41.3, 'sharpe': -0.70},
    'S6': {'window': '半年', 'return_pct': 16.3, 'mdd_pct': 8.2, 'sharpe': 1.17},
    'S4': {'window': '半年', 'return_pct': -11.4, 'mdd_pct': 28.7, 'sharpe': -0.37},
    'S3': {'window': '半年', 'return_pct': -25.3, 'mdd_pct': 42.3, 'sharpe': None},
}


def strat_notional(st, strat):
    """单笔名义 = 该策略资金份额 / 并发上限 × 杠杆 × 仓位系数。"""
    return START_EQUITY * strat['weight'] / strat['max_pos'] * LEV * strat['risk']


# ------------------------------------------------------------------ 交易所
def make_fex():
    # PAPER 模式：只用主网公开行情，不传 API Key、不启用 demo，也不调用任何私有接口
    api_key = '' if PAPER else os.environ.get('BN_API_KEY', '')
    secret = '' if PAPER else os.environ.get('BN_SECRET', '')
    ex = ccxt.binance({
        'apiKey': api_key,
        'secret': secret,
        'enableRateLimit': True,
        'timeout': 60000,   # demo-api 的 exchangeInfo 实测 14.5s，默认超时会抛 NetworkError
        'proxies': {'http': PROXY, 'https': PROXY},
        'options': {'defaultType': 'future', 'adjustForTimeDifference': True,
                # 只拉 linear；demo-api / demo-dapi 常超时，会让 load_markets 整体失败
                'fetchMarkets': ['linear']},
    })
    ex.session.headers['Connection'] = 'close'
    if PAPER:
        return ex
    if BN_DEMO:
        ex.enable_demo_trading(True)
    return ex


def fetch_ctx(ex, name):
    """取已收 1h（240 根）+ 日线（80 根），组装信号上下文。"""
    sym = sym_of(name)
    now = ex.milliseconds()
    r1h = [r for r in ex.fetch_ohlcv(sym, '1h', limit=260) if r[0] + 3600000 <= now]
    r1d = [r for r in ex.fetch_ohlcv(sym, '1d', limit=90) if r[0] + 86400000 <= now]
    if len(r1h) < 30:
        raise RuntimeError('1h K 线不足 (%d)' % len(r1h))
    c = [r[4] for r in r1h]
    return {'o': [r[1] for r in r1h], 'h': [r[2] for r in r1h],
            'l': [r[3] for r in r1h], 'c': c, 'd': [r[4] for r in r1d],
            'ma20': sma(c, 20), 'ma50': sma(c, 50), 'ma200': sma(c, 200),
            'price': c[-1]}


def set_sl(ex, sym, qty, entry, sl_pct, side):
    """挂 reduceOnly 服务器端止损（多：-sl%，空：+sl%）。"""
    price = round(entry * (1 - sl_pct) if side == 'long' else entry * (1 + sl_pct), 6)
    try:
        r = algo_tools.place_stop_market(sym, 'sell' if side == 'long' else 'buy', qty, price)
        log.info('挂止损 %s %s @ %s (%.1f%%) algoId=%s', sym, side, price,
                 sl_pct * 100, r.get('algoId'))
        return r.get('algoId'), price
    except Exception as e:
        log.warning('挂止损失败 %s: %s', sym, str(e)[:150])
        return None, price


def cancel_sl(ex, sym):
    try:
        algo_tools.cancel_all_algo(sym)
    except Exception as e:
        log.warning('撤 algo 单失败 %s: %s', sym, str(e)[:100])


# ------------------------------------------------------------------ 状态
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            st = json.load(open(STATE_FILE))
            st.setdefault('real_pos', {})
            st.setdefault('trades', [])
            st.setdefault('log', [])
            return st
        except Exception:
            log.warning('state_arena.json 损坏，重建')
    return {'start': START_EQUITY, 'real_pos': {}, 'trades': [], 'log': [],
            'created': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}


def save_state(st):
    tmp = STATE_FILE + '.tmp'
    json.dump(st, open(tmp, 'w'), indent=2, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def note(st, msg):
    log.info(msg)
    st['log'].append(datetime.now().strftime('%Y-%m-%d %H:%M:%S') + ' · ' + msg)
    del st['log'][:-200]


def record_skip(st, sid, name, reason):
    """记一条「本可以开仓但没开」的事件。

    2026-12-22：之前被门槛/槽位/冷却挡掉的信号完全不落账，看统计时会误以为
    某策略「没有信号」，实际是信号被静默丢弃。现在统一记到 st['skips']，
    同一 (策略, 标的, 原因) 30 分钟内只记一次，避免 15min 循环刷屏。
    """
    now = time.time()
    sk = st.setdefault('skips', [])
    key = '%s|%s|%s' % (sid, name, reason)
    last = st.setdefault('skip_seen', {}).get(key, 0)
    if now - float(last) < 1800:
        return
    st['skip_seen'][key] = now
    sk.append({'ts': int(now), 'strategy': sid, 'name': name, 'reason': reason})
    del sk[:-300]


def pos_count(st, sid):
    return sum(1 for p in st['real_pos'].values() if p.get('strategy') == sid)


def in_cooldown(st, sym, now=None):
    """刚平过仓的标的一段时间内不再开仓（避免止损后立刻重开、再止损）。"""
    t = (st.get('last_exit') or {}).get(sym) or 0
    return (now or time.time()) - float(t) < COOLDOWN_MIN * 60


# ------------------------------------------------ 账户级连亏熔断（2026-12-22）
# 只拦开仓，不拦平仓：熔断期间止损、策略离场、同族收敛照常执行。
# 计数口径 = 连续「已平仓且 pnl<=0」的笔数，win 即清零；熔断解除后从解除时刻重新计数。
def trailing_losses(st):
    """自上次熔断解除以来的连续亏损笔数。"""
    reset = float((st.get('cb') or {}).get('resume_ts') or 0)
    n = 0
    for t in reversed(st.get('trades') or []):
        if float(t.get('ts_out') or 0) <= reset:
            break
        if float(t.get('pnl_usd') or 0) > 0:
            break
        n += 1
    return n


def breaker_blocked(st, now=None):
    """返回 (是否停开仓, 原因)。首次启用时以当前时刻为基准，不追溯历史亏损。"""
    now = now or time.time()
    cb = st.setdefault('cb', {})
    if not cb.get('resume_ts'):
        cb['resume_ts'] = now
    until = float(cb.get('halt_until') or 0)
    if until and now < until:
        return True, '连亏熔断中，至 %s' % datetime.fromtimestamp(until).strftime('%m-%d %H:%M')
    if until:
        cb['resume_ts'] = until
        cb.pop('halt_until', None)
        note(st, '连亏熔断解除，恢复开仓')
    n = trailing_losses(st)
    cb['streak'] = n
    if n >= CB_LOSS_N:
        cb['halt_until'] = now + CB_PAUSE_H * 3600
        note(st, '连亏 %d 笔 → 停开仓 %.0fh（已有仓位照常止损/离场）' % (n, CB_PAUSE_H))
        return True, '连亏 %d 笔，停开仓 %.0fh' % (n, CB_PAUSE_H)
    return False, ''


def breaker_info(st, now=None):
    """状态页展示用（只读）。"""
    now = now or time.time()
    until = float((st.get('cb') or {}).get('halt_until') or 0)
    return {'streak': trailing_losses(st), 'lossN': CB_LOSS_N, 'pauseH': CB_PAUSE_H,
            'halted': until > now,
            'haltUntil': datetime.fromtimestamp(until).strftime('%Y-%m-%d %H:%M') if until > now else None}


def skips_info(st):
    """被静默丢弃的开仓信号汇总：按策略/原因计数 + 最近 8 条明细。"""
    sk = st.get('skips') or []
    by = {}
    for s in sk:
        k = '%s·%s' % (s.get('strategy'), s.get('reason'))
        by[k] = by.get(k, 0) + 1
    top = sorted(by.items(), key=lambda kv: kv[1], reverse=True)[:6]
    return {'total': len(sk), 'byReason': [{'key': k, 'n': n} for k, n in top],
            'recent': [dict(s, when=datetime.fromtimestamp(s['ts']).strftime('%m-%d %H:%M'))
                       for s in sk[-8:][::-1]]}


# ------------------------------------------------ 同族对冲互斥（2026-11-16）
# SOXL（半导体3x正向）与 SOXS（半导体3x反向）是同一底层主题的镜像工具：
# 经济方向可同向（做多SOXS=做空SOXL净值），同持=重复押注同一主题，白白放大暴露。
# 规则：同族同时最多一笔（二选一，留策略优先级高者，同级留先开的）。
PAIR_FAMILY = {'SOXL': 'SOX', 'SOXS': 'SOX'}
STRAT_RANK = {s['id']: i for i, s in enumerate(STRATS)}   # S1=0 最高


def family_of(name):
    return PAIR_FAMILY.get(name)


def family_conflicts(st, name):
    """族内已有持仓的 [(name, pos)]（不含自己）。"""
    fam = family_of(name)
    if not fam:
        return []
    out = []
    for s, p in (st.get('real_pos') or {}).items():
        n = s.split('/')[0]
        if n != name and PAIR_FAMILY.get(n) == fam:
            out.append((n, p or {}))
    return out


def converge_families(ex, st, dry=None):
    """同族收敛：族内 >1 笔时只留策略优先级高者（同级留先开），其余平掉。返回平掉的名字列表。"""
    by_fam = {}
    for s, p in (st.get('real_pos') or {}).items():
        fam = PAIR_FAMILY.get(s.split('/')[0])
        if fam:
            by_fam.setdefault(fam, []).append((s.split('/')[0], p or {}))
    closed = []
    for fam, group in by_fam.items():
        if len(group) < 2:
            continue
        group.sort(key=lambda x: (STRAT_RANK.get(x[1].get('strategy') or 'S1', 0),
                                  float(x[1].get('ts') or 0)))
        keep = group[0][0]
        for n, p in group[1:]:
            log.info('同族对冲二选一：%s 族只留 %s（%s），平 %s（%s）',
                     fam, keep, group[0][1].get('strategy'), n, p.get('strategy'))
            close_position(ex, st, n, why='同族对冲二选一（%s只留%s）' % (fam, keep), dry=dry)
            closed.append(n)
    return closed


def stats_of(st):
    """按策略聚合：笔数 / 胜率 / 累计盈亏 / 平均盈亏。"""
    out = {}
    for s in STRATS + SHADOW_STRATS:
        shadow = bool(s.get('shadow'))
        book = st.get('shadow_trades', []) if shadow else st['trades']
        ts = [t for t in book if t.get('strategy') == s['id']]
        wins = [t for t in ts if t.get('pnl_usd', 0) > 0]
        pnl = sum(t.get('pnl_usd', 0) for t in ts)
        gw = sum(t['pnl_usd'] for t in wins)
        gl = -sum(t['pnl_usd'] for t in ts if t.get('pnl_usd', 0) <= 0)
        # 收益率分母用「分到该策略的资金份额」：影子策略按 size_weight（5%）折算
        share = s.get('size_weight', s['weight']) if shadow else s['weight']
        n_open = shadow_pos_count(st, s['id']) if shadow else pos_count(st, s['id'])
        out[s['id']] = {
            'name': s['name'], 'weight': s['weight'], 'trades': len(ts),
            'size_weight': share,
            'wins': len(wins),
            'win_rate': round(len(wins) / len(ts) * 100, 1) if ts else None,
            'pnl_usd': round(pnl, 2),
            'pnl_pct': round(pnl / (START_EQUITY * share) * 100, 2) if share else 0,
            'avg_win': round(gw / len(wins), 2) if wins else 0,
            'avg_loss': round(-gl / max(1, len(ts) - len(wins)), 2) if ts else 0,
            'pf': round(gw / gl, 2) if gl > 0 else None,
            'open': n_open, 'max_pos': s['max_pos'],
            'notional': round(shadow_notional(st, s) if shadow else strat_notional(st, s), 1),
            'backtest': BACKTEST_STATS.get(s['id']),
            'shadow': shadow,
        }
    return out


# ------------------------------------------------------------------ 下单
def open_position(ex, st, name, side, strat, dry=None):
    """按策略开仓并登记 strategy 标签；成交后立刻落盘再挂止损。"""
    sym = sym_of(name)
    notional = strat_notional(st, strat)
    if notional < MIN_NOTIONAL:
        record_skip(st, strat['id'], name, '名义 %.1fU < 门槛 %.0fU' % (notional, MIN_NOTIONAL))
        note(st, '%s 名义 %.1fU 低于门槛 %.0fU，跳过' % (name, notional, MIN_NOTIONAL))
        return 0.0
    # 只在完全空仓时开：绝不与已有仓位反向叠加
    # 2026-11-17：demo-fapi 偶发 SSL/NetworkError，开仓前查询失败不该拖垮整轮
    # （旧版直接抛异常 → decide 中断 → write_status 不执行 → 状态滞后 40min）
    try:
        positions = ex.fetch_positions([sym])
    except Exception as e:
        log.warning('开仓前查仓位失败(%s)，跳过本次开仓', str(e)[:100])
        return 0.0
    for p in positions:
        if float(p.get('contracts') or 0):
            log.error('开仓前发现 %s 已有仓位(%s)，中止', name, pos_guard.side_of(p))
            return 0.0
    try:
        ex.set_leverage(int(LEV), sym)
        cancel_sl(ex, sym)
        px = float(ex.fetch_ticker(sym)['last'])
        qty = float(ex.amount_to_precision(sym, notional / px))
    except Exception as e:
        # demo-fapi 偶发 SSL/超时：单票准备阶段失败只跳过该票，不中断整轮
        log.warning('%s 开仓准备失败(%s)，跳过该票', name, str(e)[:100])
        return 0.0
    if qty * px < MIN_NOTIONAL:
        note(st, '%s 精度后名义 %.1fU 低于门槛，跳过' % (name, qty * px))
        return 0.0
    if (DRY if dry is None else dry):
        log.info('[dry] 开%s %s 名义~%.0f 策略=%s', side, name, notional, strat['id'])
        return 0.0
    o = ex.create_order(sym, 'market', 'buy' if side == 'long' else 'sell', qty, None,
                        {'reduceOnly': False})
    filled = float(o.get('filled') or qty)
    avg = float(o.get('average') or px)
    st['real_pos'][sym] = {'strategy': strat['id'], 'side': side, 'amt': filled,
                           'entry': avg, 'ts': time.time(), 'notional': notional,
                           'margin': notional / LEV, 'name': name}
    save_state(st)
    aid, slp = set_sl(ex, sym, filled, avg, strat['sl'], side)
    st['real_pos'][sym]['sl'] = slp
    st['real_pos'][sym]['sl_pct'] = strat['sl']
    st['real_pos'][sym]['algo'] = aid
    save_state(st)
    note(st, '开%s %s %s %.6f 张 @%.2f 名义~%.0fU 策略=%s 止损%.1f%%'
         % ('多' if side == 'long' else '空', strat['id'], name, filled, avg,
            notional, strat['id'], strat['sl'] * 100))
    return filled


def close_position(ex, st, name, why='信号离场', dry=None):
    """按登记方向平仓（reduceOnly），记一笔 trade。"""
    sym = sym_of(name)
    pos = st['real_pos'].get(sym) or {}
    side = pos.get('side') or 'long'
    sid = pos.get('strategy') or 'S1'
    cancel_sl(ex, sym)
    try:
        ex.cancel_all_orders(sym)
    except Exception:
        pass
    real_amt, real_entry, real_side = 0.0, 0.0, 'flat'
    try:
        for p in ex.fetch_positions([sym]):
            if float(p.get('contracts') or 0):
                real_amt = abs(float(p['contracts']))
                real_entry = float(p['entryPrice'])
                real_side = pos_guard.side_of(p)
    except Exception as e:
        # 查不到真实仓位时绝不能当「空仓」假平仓（会 pop 本地登记但交易所仓位还在，
        # 下轮 sync 又登记成 S1 adopted，白丢策略标签）。放弃本次平仓，下轮重试。
        log.warning('查持仓失败 %s(%s)，放弃本次平仓', name, str(e)[:100])
        return 0
    if real_side not in ('flat', side):
        log.error('%s 方向不符（登记 %s / 实际 %s），拒绝平仓，交方向守卫', name, side, real_side)
        return 0
    if (DRY if dry is None else dry) or real_amt <= 0:
        log.info('[dry] 平%s %s %s', side, name, why)
        st['real_pos'].pop(sym, None)
        save_state(st)
        return 0
    o = ex.create_order(sym, 'market', 'sell' if side == 'long' else 'buy',
                        ex.amount_to_precision(sym, real_amt), None, {'reduceOnly': True})
    avg = float(o.get('average') or (o.get('info') or {}).get('avgPrice') or 0) or \
        float(ex.fetch_ticker(sym).get('last') or 0)
    pnl = float((o.get('info') or {}).get('realizedPnl') or 0)
    if not pnl:
        pnl = (avg - real_entry) * real_amt * (1 if side == 'long' else -1)
    ret_pct = (avg / real_entry - 1) * 100 * (1 if side == 'long' else -1) if real_entry else 0
    st['trades'].append({'strategy': sid, 'name': name, 'side': side,
                         'entry': round(real_entry, 6), 'exit': round(avg, 6),
                         'amt': round(real_amt, 8), 'pnl_usd': round(pnl, 4),
                         'pnl_pct': round(ret_pct, 2),
                         'ts_in': int(pos.get('ts') or 0), 'ts_out': int(time.time()),
                         'why': why})
    st.setdefault('last_exit', {})[sym] = time.time()
    st['real_pos'].pop(sym, None)
    save_state(st)
    note(st, '平%s %s %s @%.2f 盈亏 %+.2fU (%+.2f%%) ｜%s'
         % (side, sid, name, avg, pnl, ret_pct, why))
    return real_amt


def sync_from_real(ex, st):
    """以交易所为准对齐：消失的仓位清掉；交易所多出来的仓位登记为 S1 并告警。"""
    syms = [sym_of(n) for n in SYMBOLS]
    try:
        positions = ex.fetch_positions(syms)
    except Exception as e:
        log.warning('同步持仓失败: %s', str(e)[:120])
        return
    alive = {}
    for p in positions:
        if not float(p.get('contracts') or 0):
            continue
        sym = p['symbol']
        alive[sym] = {'amt': abs(float(p['contracts'])), 'entry': float(p['entryPrice']),
                      'side': pos_guard.side_of(p)}
    for sym in list(st['real_pos'].keys()):
        if sym not in alive:
            note(st, '交易所已无 %s 仓位，本地记录清理' % sym)
            st.setdefault('last_exit', {})[sym] = time.time()
            st['real_pos'].pop(sym, None)
    for sym, real in alive.items():
        if sym not in st['real_pos']:
            # 接管旧仓位：名义/保证金按「张数 × 入场价」补算，止损口径取接管策略默认值，
            # 否则状态页会显示名义 0U（错把「有 5x 杠杆的小仓」看成「没上杠杆」）。
            _notional = real['amt'] * real['entry']
            st['real_pos'][sym] = {'strategy': 'S1', 'side': real['side'],
                                   'amt': real['amt'], 'entry': real['entry'],
                                   'ts': time.time(), 'name': sym.split('/')[0],
                                   'notional': round(_notional, 2),
                                   'margin': round(_notional / LEV, 2),
                                   'sl_pct': STRAT_BY_ID['S1']['sl'],
                                   'adopted': True}
            note(st, '发现未登记仓位 %s %s，登记为 S1' % (sym, real['side']))
        else:
            rec = st['real_pos'][sym]
            rec['amt'] = real['amt']
            rec['entry'] = real['entry']
            if not rec.get('notional'):      # 旧版本接管时没记名义，补算
                rec['notional'] = round(real['amt'] * real['entry'], 2)
                rec['margin'] = round(rec['notional'] / LEV, 2)
            if not rec.get('sl_pct'):
                rec['sl_pct'] = STRAT_BY_ID.get(rec.get('strategy') or 'S1',
                                                STRAT_BY_ID['S1'])['sl']
            if not rec.get('sl'):   # 接管来的旧仓没记本地止损价，从服务器端 algo 单补回
                try:
                    _stops = algo_tools.algo_stops_for(
                        sym, 'SELL' if rec.get('side') == 'long' else 'BUY')
                    if _stops:
                        rec['sl'] = float(_stops[0]['triggerPrice'])
                except Exception:
                    pass


# ------------------------------------------------------------------ 决策
def decide(ex, st, dry=DRY, echo_progress=True):
    sync_from_real(ex, st)
    converge_families(ex, st, dry=dry)   # 同族对冲收敛：SOX 族内只留优先级高者
    ctxs = {}
    fails = 0                            # 连续取行情失败计数（熔断用）
    for i, name in enumerate(SYMBOLS, 1):
        # 23 标 × 2 个 K 线请求连发会撞 demo 限流（实测 CRCL 偶发 -1122/超时），
        # 每标之间留间隔，失败再重试一次。
        ok = False
        for attempt in (1, 2):
            try:
                _ctx = fetch_ctx(ex, name)
                ctxs[name] = _ctx
                # 当日涨幅 = 现价 / 上一根已收日线收盘 - 1（即相对昨收）
                try:
                    st.setdefault('day_change', {})[name] = round(
                        (_ctx['price'] / float(_ctx['d'][-1]) - 1) * 100, 2)
                except Exception:
                    pass
                ok = True
                break
            except Exception as e:
                if attempt == 2:
                    log.warning('取 %s 行情失败(已重试): %s', name, str(e)[:120])
                else:
                    time.sleep(1.2)
        fails = 0 if ok else fails + 1
        if fails >= 5:
            # 代理/接口整体挂了时，逐个 60s 超时会把一轮拖到几十分钟（心跳中断）。
            # 连续 5 个标的失败即熔断本轮：保留已有仓位判断，不再硬等剩余标的。
            log.warning('行情接口连续失败 %d 个标的，熔断本轮（避免逐个超时拖垮心跳）', fails)
            break
        time.sleep(0.25)
        if echo_progress and (i % 5 == 0 or i == len(SYMBOLS)):
            print('[progress] %d/%d' % (i, len(SYMBOLS)), flush=True)

    # 1) 已有仓位：只由开仓策略决定去留
    for name in list(ctxs.keys()):
        sym = sym_of(name)
        pos = st['real_pos'].get(sym)
        if not pos:
            continue
        sid = pos.get('strategy') or 'S1'
        strat = STRAT_BY_ID.get(sid) or STRAT_BY_ID['S1']
        side = pos.get('side') or 'long'
        ctx = dict(ctxs[name])
        ctx['entry'] = float(pos.get('entry') or 0)
        try:
            keep = strat['fn'](ctx, side)
        except Exception as e:
            log.error('%s 策略 %s 信号异常: %s', name, sid, str(e)[:120])
            continue
        if keep != side:
            close_position(ex, st, name, why='%s 离场' % sid, dry=dry)

    # 2) 空仓：按优先级仲裁，每只票只归一个策略
    blocked, why = breaker_blocked(st)
    if blocked:
        record_skip(st, '全部策略', '—', '连亏熔断：%s' % why)
        log.info('连亏熔断：本轮停开仓（%s），已有仓位照常离场', why)
        save_state(st)
        return 0
    opened = 0
    for name in ctxs:
        if sym_of(name) in st['real_pos']:
            continue
        if family_conflicts(st, name):
            continue   # 同族互斥：族内已有持仓不再开镜像标的
        ctx = ctxs[name]
        if in_cooldown(st, sym_of(name)):
            continue
        for strat in STRATS:
            try:
                side = strat['fn'](ctx, None)
            except Exception as e:
                log.error('%s 策略 %s 开仓信号异常: %s', name, strat['id'], str(e)[:120])
                continue
            if not side:
                continue
            if pos_count(st, strat['id']) >= strat['max_pos']:
                record_skip(st, strat['id'], name, '%s 槽位满 %d/%d'
                            % (side, pos_count(st, strat['id']), strat['max_pos']))
                continue
            try:
                placed = open_position(ex, st, name, side, strat, dry=dry)
            except Exception as e:
                # demo-fapi 偶发 SSL 断连：单票下单失败只跳过该票，
                # 不中断整轮（否则后续持仓离场判断 + write_status 全丢）
                log.warning('%s 开仓异常(%s)，跳过该票', name, str(e)[:100])
                placed = 0.0
            if placed:
                opened += 1
            break
    # 影子账本（S3 等不上线策略）：只写本地账，不下单
    shadow_decide(st, ctxs, {n: ctxs[n]['price'] for n in ctxs})
    save_state(st)
    return opened


def paper_open(st, name, side, strat, px):
    """PAPER 虚拟开仓：按当前价成交，记本地仓位；不触碰交易所。"""
    sym = sym_of(name)
    notional = strat_notional(st, strat)
    if notional < MIN_NOTIONAL:
        record_skip(st, strat['id'], name, '名义 %.1fU < 门槛 %.0fU' % (notional, MIN_NOTIONAL))
        note(st, '%s 名义 %.1fU 低于门槛 %.0fU，跳过' % (name, notional, MIN_NOTIONAL))
        return 0.0
    qty = round(notional / px, 8)
    st['real_pos'][sym] = {'strategy': strat['id'], 'side': side, 'amt': qty,
                           'entry': round(px, 6), 'ts': time.time(), 'notional': round(notional, 2),
                           'margin': round(notional / LEV, 2), 'name': name,
                           'sl_pct': strat['sl'], 'paper': True}
    note(st, '模拟开%s %s %s @%.2f 名义~%.0fU 策略=%s 止损%.1f%%'
         % ('多' if side == 'long' else '空', strat['id'], name, px, notional,
            strat['id'], strat['sl'] * 100))
    return qty


def paper_close(st, name, px, why='信号离场'):
    """PAPER 虚拟平仓：按当前价结算，扣双边 FEE，记一笔 trade。"""
    sym = sym_of(name)
    pos = st['real_pos'].get(sym)
    if not pos:
        return 0.0
    side = pos.get('side') or 'long'
    entry = float(pos.get('entry') or px)
    qty = float(pos.get('amt') or 0)
    sid = pos.get('strategy') or 'S1'
    sign = 1 if side == 'long' else -1
    gross = (px - entry) * qty * sign
    fee = (entry + px) * qty * FEE
    pnl = gross - fee
    ret_pct = (px / entry - 1) * 100 * sign if entry else 0.0
    st['trades'].append({'strategy': sid, 'name': name, 'side': side,
                         'entry': round(entry, 6), 'exit': round(px, 6),
                         'amt': round(qty, 8), 'pnl_usd': round(pnl, 4),
                         'pnl_pct': round(ret_pct, 2),
                         'ts_in': int(pos.get('ts') or 0), 'ts_out': int(time.time()),
                         'why': why})
    st.setdefault('last_exit', {})[sym] = time.time()
    st['real_pos'].pop(sym, None)
    note(st, '模拟平%s %s %s @%.2f 盈亏 %+.2fU (%+.2f%%) ｜%s'
         % (side, sid, name, px, pnl, ret_pct, why))
    return qty


# ------------------------------------------------- 影子账本：不上线的策略也记账
# 2026-12-22 用户要求「不记账的策略也要记账」。S3 双均线权重 0、不参与开仓仲裁，
# 但给它一本独立影子账：每轮按自己的信号在本地虚拟开平，只写 state，绝不下单、
# 不占槽位、不影响主账户权益。仓位口径与 S4 相同（5% 份额、1 槽、5x、半仓），
# 收益率可直接与其他策略横比。
SHADOW_STRATS = [
    dict(id='S3', name='双均线', weight=0.0, size_weight=0.05, max_pos=1, sl=0.025,
         risk=0.5, fn=sig_trend_ma, shadow=True),
]
SHADOW_BY_ID = {s['id']: s for s in SHADOW_STRATS}


def shadow_notional(st, strat):
    """影子仓名义：按「若给它 5% 份额」折算，便于和其他策略比收益率。"""
    w = strat.get('size_weight') or 0.05
    return START_EQUITY * w / max(1, strat['max_pos']) * LEV * strat['risk']


def shadow_pos_count(st, sid):
    return sum(1 for p in st.get('shadow_pos', {}).values() if p.get('strategy') == sid)


def shadow_open(st, name, side, strat, px):
    sym = sym_of(name)
    if not px:
        return 0.0
    notional = shadow_notional(st, strat)
    qty = round(notional / px, 8)
    if not qty:
        return 0.0
    st.setdefault('shadow_pos', {})[sym] = {
        'strategy': strat['id'], 'side': side, 'amt': qty, 'entry': round(px, 6),
        'ts': time.time(), 'notional': round(notional, 2), 'name': name,
        'sl_pct': strat['sl'], 'shadow': True}
    return qty


def shadow_close(st, name, px, why='影子离场'):
    sym = sym_of(name)
    pos = st.setdefault('shadow_pos', {}).pop(sym, None)
    if not pos:
        return 0.0
    side = pos.get('side') or 'long'
    entry = float(pos.get('entry') or px)
    qty = float(pos.get('amt') or 0)
    sign = 1 if side == 'long' else -1
    gross = (px - entry) * qty * sign
    fee = (entry + px) * qty * FEE
    pnl = gross - fee
    ts = st.setdefault('shadow_trades', [])
    ts.append({'strategy': pos['strategy'], 'name': name, 'side': side, 'shadow': True,
               'entry': round(entry, 6), 'exit': round(px, 6), 'amt': round(qty, 8),
               'pnl_usd': round(pnl, 4),
               'pnl_pct': round((px / entry - 1) * 100 * sign, 2) if entry else 0.0,
               'ts_in': int(pos.get('ts') or 0), 'ts_out': int(time.time()), 'why': why})
    del ts[:-500]
    # 影子自己的冷却（不写 last_exit，免得影子平仓把实盘开仓也挡住）
    st.setdefault('shadow_last_exit', {})[sym] = time.time()
    return qty


def shadow_decide(st, ctxs, px_map):
    """影子策略每轮：先止损/信号离场，再按信号开仓。只写本地账，不下单。"""
    if not SHADOW_STRATS:
        return 0
    st.setdefault('shadow_pos', {})
    for name in list(ctxs.keys()):
        pos = st['shadow_pos'].get(sym_of(name))
        if not pos:
            continue
        strat = SHADOW_BY_ID.get(pos.get('strategy')) or SHADOW_STRATS[0]
        side = pos.get('side') or 'long'
        px = float((px_map or {}).get(name) or ctxs[name]['price'])
        entry = float(pos.get('entry') or 0)
        slp = float(pos.get('sl_pct') or strat['sl'])
        hit = px <= entry * (1 - slp) if side == 'long' else px >= entry * (1 + slp)
        if hit:
            shadow_close(st, name, px, why='止损 %.1f%%' % (slp * 100))
            continue
        ctx = dict(ctxs[name])
        ctx['entry'] = entry
        try:
            keep = strat['fn'](ctx, side)
        except Exception:
            continue
        if keep != side:
            shadow_close(st, name, px, why='%s 离场' % strat['id'])
    opened = 0
    for name, ctx in ctxs.items():
        sym = sym_of(name)
        if sym in st['shadow_pos']:
            continue
        if time.time() - float((st.get('shadow_last_exit') or {}).get(sym) or 0) < COOLDOWN_MIN * 60:
            continue
        for strat in SHADOW_STRATS:
            if shadow_pos_count(st, strat['id']) >= strat['max_pos']:
                continue
            try:
                side = strat['fn'](ctx, None)
            except Exception:
                continue
            if not side:
                continue
            if shadow_open(st, name, side, strat, float((px_map or {}).get(name) or ctx['price'])):
                opened += 1
            break
    return opened


def paper_decide(ex, st, echo_progress=True):
    """PAPER 模式一轮决策：主网公开 K 线 → 6 策略 → 虚拟开平仓，流程与 decide 一致但绝不下单。"""
    ctxs = {}
    fails = 0
    for i, name in enumerate(SYMBOLS, 1):
        ok = False
        for attempt in (1, 2):
            try:
                ctxs[name] = fetch_ctx(ex, name)
                ok = True
                break
            except Exception as e:
                if attempt == 2:
                    log.warning('取 %s 行情失败(已重试): %s', name, str(e)[:120])
                else:
                    time.sleep(1.2)
        fails = 0 if ok else fails + 1
        if fails >= 5:
            log.warning('行情接口连续失败 %d 个标的，熔断本轮', fails)
            break
        time.sleep(0.25)
        if echo_progress and (i % 5 == 0 or i == len(SYMBOLS)):
            print('[progress] %d/%d' % (i, len(SYMBOLS)), flush=True)
    px_map = dict(st.get('paper_px') or {})
    # 现价（主网公开 ticker）：用于成交与止损判断；策略信号仍用已收 1h/日线
    tickers = {}
    try:
        tickers = ex.fetch_tickers([sym_of(n) for n in SYMBOLS]) or {}
    except Exception as e:
        log.warning('PAPER 取 tickers 失败(用 1h 收盘价代替): %s', str(e)[:120])
    for name, ctx in ctxs.items():
        tk = tickers.get(sym_of(name)) or {}
        last = tk.get('last') or tk.get('close')
        px_map[name] = float(last) if last else float(ctx['price'])
        try:
            st.setdefault('day_change', {})[name] = round((ctx['price'] / float(ctx['d'][-1]) - 1) * 100, 2)
        except Exception:
            pass
    st['paper_px'] = px_map

    # 1) 已有虚拟持仓：先查止损，再让开仓策略决定去留
    for name in list(ctxs.keys()):
        sym = sym_of(name)
        pos = st['real_pos'].get(sym)
        if not pos:
            continue
        side = pos.get('side') or 'long'
        entry = float(pos.get('entry') or 0)
        px = float(px_map.get(name) or ctxs[name]['price'])
        slp = float(pos.get('sl_pct') or (STRAT_BY_ID.get(pos.get('strategy') or 'S1') or STRAT_BY_ID['S1'])['sl'])
        hit = px <= entry * (1 - slp) if side == 'long' else px >= entry * (1 + slp)
        if hit:
            paper_close(st, name, px, why='止损 %.1f%%' % (slp * 100))
            continue
        strat = STRAT_BY_ID.get(pos.get('strategy') or 'S1') or STRAT_BY_ID['S1']
        ctx = dict(ctxs[name])
        ctx['entry'] = entry
        try:
            keep = strat['fn'](ctx, side)
        except Exception as e:
            log.error('%s 策略 %s 信号异常: %s', name, pos.get('strategy'), str(e)[:120])
            continue
        if keep != side:
            paper_close(st, name, px, why='%s 离场' % pos.get('strategy'))

    # 2) 开仓：空仓标的按优先级仲裁（S1>S5>S2>S6>S4），每标的最多一个策略
    blocked, why = breaker_blocked(st)
    if blocked:
        record_skip(st, '全部策略', '—', '连亏熔断：%s' % why)
        log.info('连亏熔断：本轮停开仓（%s），已有仓位照常离场', why)
        save_state(st)
        return 0
    opened = 0
    for name, ctx in ctxs.items():
        sym = sym_of(name)
        if sym in st['real_pos']:
            continue
        if family_conflicts(st, name):
            continue
        if in_cooldown(st, sym):
            continue
        for strat in STRATS:
            try:
                side = strat['fn'](ctx, None)
            except Exception as e:
                log.error('%s 策略 %s 开仓信号异常: %s', name, strat['id'], str(e)[:120])
                continue
            if not side:
                continue
            if pos_count(st, strat['id']) >= strat['max_pos']:
                record_skip(st, strat['id'], name, '%s 槽位满 %d/%d'
                            % (side, pos_count(st, strat['id']), strat['max_pos']))
                continue
            try:
                fill_px = float(px_map.get(name) or ctx['price'])
                if paper_open(st, name, side, strat, fill_px):
                    opened += 1
            except Exception as e:
                log.warning('%s PAPER 开仓异常(%s)，跳过该票', name, str(e)[:100])
            break
    shadow_decide(st, ctxs, px_map)
    save_state(st)
    return opened


def equity_report(ex, st):
    """总权益 = 起始 + 已平仓盈亏 + 当前持仓未实现盈亏（PAPER：按本地虚拟价格算，不碰交易所）。"""
    realized = sum(t.get('pnl_usd', 0) for t in st['trades'])
    unreal = 0.0
    if PAPER:
        px_map = st.get('paper_px') or {}
        for sym, rec in (st.get('real_pos') or {}).items():
            name = rec.get('name') or sym.split('/')[0]
            entry = float(rec.get('entry') or 0)
            px = float(px_map.get(name) or entry)
            qty = float(rec.get('amt') or 0)
            sign = 1 if (rec.get('side') or 'long') == 'long' else -1
            unreal += (px - entry) * qty * sign
    else:
        try:
            for p in ex.fetch_positions([sym_of(n) for n in SYMBOLS]):
                if float(p.get('contracts') or 0):
                    unreal += float(p.get('unrealizedPnl') or 0)
        except Exception as e:
            log.warning('取未实现盈亏失败: %s', str(e)[:100])
    return {'realized': round(realized, 2), 'unrealized': round(unreal, 2),
            'equity': round(START_EQUITY + realized + unreal, 2)}


def write_status(ex, st):
    """写 data/binance_arena.json 给状态页读。"""
    eq = equity_report(ex, st)
    stats = stats_of(st)
    ranked = sorted((dict(v, id=k) for k, v in stats.items()),
                    key=lambda x: (x['pnl_pct'], x['win_rate'] or 0), reverse=True)
    now = time.time()
    dchg = st.get('day_change') or {}

    def _htxt(h):
        h = max(0.0, float(h))
        return ('%dd%dh' % (int(h / 24), int(h % 24))) if h >= 24 else ('%dh%02dm' % (int(h), int(h % 1 * 60)))

    pos_list = []
    for k, v in st['real_pos'].items():
        p = dict(v, symbol=k.split('/')[0])
        p['holdHours'] = round((now - float(v.get('ts') or now)) / 3600, 2)
        p['holdText'] = _htxt(p['holdHours'])
        p['dayChange'] = dchg.get(p['symbol'])
        p['cn'] = CN_NAME.get(p['symbol'], '')
        entry = float(v.get('entry') or 0)
        side = v.get('side') or 'long'
        slp = float(v.get('sl_pct') or (STRAT_BY_ID.get(v.get('strategy') or 'S1') or STRAT_BY_ID['S1'])['sl'])
        if entry:
            p['sl'] = round(entry * (1 + slp) if side == 'short' else entry * (1 - slp), 6)
        if PAPER:
            px = float((st.get('paper_px') or {}).get(p['symbol']) or entry)
            qty = float(v.get('amt') or 0)
            sign = 1 if side == 'long' else -1
            p['price'] = px
            p['pnl'] = round((px - entry) * qty * sign, 4)
            p['pnlPct'] = round((px / entry - 1) * 100 * sign, 2) if entry else 0.0
        pos_list.append(p)
    gross = sum(float(p.get('notional') or 0) for p in pos_list)
    margin_used = sum(float(p.get('margin') or 0) for p in pos_list)
    holds = [p['holdHours'] for p in pos_list]
    changes = [p['dayChange'] for p in pos_list if p['dayChange'] is not None]
    slots = sum(int(s['max_pos']) for s in STRATS)
    n_trades = sum(int(v.get('trades') or 0) for v in stats.values() if not v.get('shadow'))
    n_wins = sum(int(v.get('wins') or 0) for v in stats.values() if not v.get('shadow'))
    # 当日基线：上线首日以 100U 本金为基线；跨自然日则用首次巡检时的权益锚定，
    # 这样「当日收益」只反映当日发生的变化（含当日平仓与当日浮动）。
    today = datetime.now().strftime('%Y-%m-%d')
    anchor = st.get('day_anchor')
    if not anchor:
        anchor = {'date': today, 'equity': START_EQUITY}
    elif anchor.get('date') != today:
        anchor = {'date': today, 'equity': eq['equity']}
    st['day_anchor'] = anchor
    save_state(st)
    day_pnl = eq['equity'] - float(anchor['equity'])
    cum_pnl = eq['equity'] - START_EQUITY
    payload = {
        'generatedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'start': START_EQUITY, 'lev': LEV, 'loopMin': LOOP_MIN, 'dry': DRY,
        'paper': PAPER, 'mode': 'paper' if PAPER else ('dry' if DRY else ('demo' if BN_DEMO else 'live')),
        'equity': eq['equity'], 'realized': eq['realized'], 'unrealized': eq['unrealized'],
        'returnPct': round((eq['equity'] / START_EQUITY - 1) * 100, 2),
        'cumPnl': round(cum_pnl, 4), 'cumPnlPct': round(cum_pnl / START_EQUITY * 100, 2),
        'dayDate': today, 'dayPnl': round(day_pnl, 4),
        'dayPnlPct': round(day_pnl / max(float(anchor['equity']), 1) * 100, 2),
        'holdMax': _htxt(max(holds)) if holds else '—',
        'holdAvg': _htxt(sum(holds) / len(holds)) if holds else '—',
        'dayChangeAvg': round(sum(changes) / len(changes), 2) if changes else None,
        'symbols': len(SYMBOLS), 'slots': slots,
        'grossNotional': round(gross, 2), 'marginUsed': round(margin_used, 2),
        'winRate': round(n_wins / n_trades * 100, 1) if n_trades else None,
        'stats': stats, 'ranked': ranked,
        'positions': pos_list,
        'breaker': breaker_info(st),
        'trades': len(st['trades']),
        'tradeList': st['trades'][-30:][::-1],
        'shadowTrades': len(st.get('shadow_trades', [])),
        'shadowPositions': [dict(v, symbol=k) for k, v in (st.get('shadow_pos') or {}).items()],
        'skips': skips_info(st),
        'log': st['log'][-30:],
    }
    try:
        os.makedirs(os.path.dirname(STATUS_JSON), exist_ok=True)
        tmp = STATUS_JSON + '.tmp'
        json.dump(payload, open(tmp, 'w'), indent=2, ensure_ascii=False)
        os.replace(tmp, STATUS_JSON)
    except Exception as e:
        log.warning('写状态 JSON 失败: %s', e)
    return payload


# ------------------------------------------------ 实盘前置闸门（只读，不下单）
# 2026-12-22：key 能通、IP 白名单也放行，不代表账户配置能跑这套引擎。
# 配置和假设不符时开仓必然失败（或风控失真），宁可拒绝启动也不带病下单。
def live_preflight(ex):
    """返回 (problems, warnings, snap)。problems 非空 = 禁止进入交易循环。

    只读：账户、持仓模式、保证金模式三个查询接口，不碰任何下单/撤单。
    """
    problems, warns, snap = [], [], {}
    try:
        acct = ex.fapiPrivateV2GetAccount()
    except Exception as e:
        return ['读账户失败（IP 白名单 / key 权限 / 代理）：%s' % str(e)[:140]], warns, snap
    avail = float(acct.get('availableBalance') or 0)
    snap.update(availableBalance=round(avail, 2),
                totalWalletBalance=round(float(acct.get('totalWalletBalance') or 0), 2),
                unrealized=round(float(acct.get('totalUnrealizedProfit') or 0), 2))

    try:
        dual = bool(ex.fapiPrivateGetPositionSideDual().get('dualSidePosition'))
        snap['hedgeMode'] = dual
    except Exception as e:
        problems.append('读持仓模式失败：%s' % str(e)[:100])
        dual = False
    if dual:
        problems.append('账户是双向持仓(hedge mode)：引擎按单向持仓下单（不带 positionSide、'
                        '平仓用 reduceOnly），双向模式下会被 -4061 拒绝。'
                        '需先平掉全部仓位，再把持仓模式改成「单向」')

    try:
        multi = bool(ex.fapiPrivateGetMultiAssetsMargin().get('multiAssetsMargin'))
        snap['multiAssetsMargin'] = multi
    except Exception as e:
        problems.append('读保证金模式失败：%s' % str(e)[:100])
        multi = False
    # 多资产只在「真持有非 USDT 抵押物」时才影响保证金折算；纯 USDT 时按单一保证金算等价
    others = ['%s=%s' % (a.get('asset'), a.get('walletBalance'))
              for a in (acct.get('assets') or [])
              if a.get('asset') != 'USDT' and float(a.get('walletBalance') or 0) > 0]
    if multi and others:
        problems.append('多资产保证金已开且持有非 USDT 抵押物（%s）：引擎按 USDT 单一保证金折算'
                        '名义与强平，会失真。需关掉多资产模式或把其它资产换回 USDT'
                        % ', '.join(others))
    elif multi:
        warns.append('多资产保证金已开（钱包里只有 USDT，当前影响有限）；'
                     '以后若入金 BNB/BFUSD 等抵押物，保证金算法会变，建议顺手关掉')

    # key 权限看 apiRestrictions.enableWithdrawals；/fapi/v2/account 的 canWithdraw 是账户属性，不是 key 权限
    try:
        r = ex.sapiGetAccountApiRestrictions()
        snap['keyWithdrawals'] = bool(r.get('enableWithdrawals'))
        snap['keyIpRestrict'] = bool(r.get('ipRestrict'))
        if r.get('enableWithdrawals'):
            warns.append('API key 开了提现权限：机器人 key 应关闭提现，只保留合约交易')
        if r.get('ipRestrict') is False:
            warns.append('API key 未设 IP 白名单：建议绑定固定出口 IP')
    except Exception as e:
        warns.append('读 key 权限失败（不影响交易）：%s' % str(e)[:80])

    ours = {sym_of(n) for n in SYMBOLS}
    foreign = ['%s %s' % (p.get('symbol'), p.get('positionAmt'))
               for p in (acct.get('positions') or [])
               if abs(float(p.get('positionAmt') or 0)) > 0 and p.get('symbol') not in ours]
    if foreign:
        snap['foreignPositions'] = foreign
        warns.append('账户有池外持仓（引擎不管理但占用保证金）：%s' % ', '.join(foreign))

    need = sum(strat_notional({}, s) / LEV for s in STRATS) * 1.05
    snap['marginNeeded'] = round(need, 2)
    if avail < need:
        wallet = float(snap['totalWalletBalance'])
        ratio = need / START_EQUITY          # 满仓保证金 / 起始权益
        if wallet * ratio <= avail:
            hint = '把 ARENA_START 改成实际权益 %.0fU（现在按 %.0fU 算，仓位放大了 %.1f 倍）' % (
                wallet, START_EQUITY, START_EQUITY / max(wallet, 1))
        else:
            hint = '可用保证金 %.2fU 连按实际权益 %.0fU 也不够（需 %.2fU），先减仓或入金' % (
                avail, wallet, wallet * ratio)
        problems.append('可用保证金 %.2fU < 满仓所需 %.2fU（ARENA_START=%.0fU / %gx）：%s'
                        % (avail, need, START_EQUITY, LEV, hint))

    equity = float(snap['totalWalletBalance'])
    if equity > 0:
        ratio = START_EQUITY / equity
        snap['equityRatio'] = round(ratio, 2)
        if ratio > 1.15:
            problems.append('ARENA_START=%.0fU 与实际权益 %.2fU 不符（放大 %.1f 倍）：'
                            '单笔名义按 %.0fU 算，真实风险是账户的 %.1f 倍。把 ARENA_START 设为 %.0fU'
                            % (START_EQUITY, equity, ratio, START_EQUITY, ratio, equity))
        elif ratio < 0.5:
            warns.append('ARENA_START=%.0fU 远小于实际权益 %.2fU（只用 %.0f%%），资金利用率偏低'
                         % (START_EQUITY, equity, ratio * 100))
    return problems, warns, snap


def main():
    ex = make_fex()
    # load_markets 退避重试：代理短时抽风不应立刻退出，否则 watchdog 每分钟拉起 → 重启风暴
    # （2026-11-16 实测一天 826 次重启，行情失败退出 824 次）。总重试 ~8min。
    delay = 5
    for _i in range(8):
        try:
            ex.load_markets()
            break
        except Exception as _e:
            log.warning('load_markets 失败(第 %d 次): %s', _i + 1, str(_e)[:120])
            time.sleep(delay)
            delay = min(delay * 2, 120)
    if not getattr(ex, 'markets', None):
        log.error('load_markets 多次失败，退出等 watchdog 拉起（已退避约 8min，避免重启风暴）')
        return
    # 行情已加载：交易循环里单请求超时降到 20s（exchangeInfo 才需要 60s）。
    # 配合 decide 的熔断，一轮最坏 ≈ 5 标 × 2 次 × 20s ≈ 3min，不会再拖到几十分钟。
    ex.timeout = int(os.environ.get('BN_LOOP_TIMEOUT_MS', '20000'))
    algo_tools.set_symbol_map(ex.markets)
    # 真单模式（非 paper）先过只读闸门：账户配置与引擎假设不符就拒绝启动
    if not PAPER:
        probs, warns, snap = live_preflight(ex)
        log.info('前置检查: %s', json.dumps(snap, ensure_ascii=False))
        for _w in warns:
            log.warning('前置提醒: %s', _w)
        if probs:
            for _p in probs:
                log.error('前置不通过: %s', _p)
            log.error('拒绝进入交易循环（未下任何单）；修完账户配置后重启')
            return
    st = load_state()
    mode = sys.argv[1] if len(sys.argv) > 1 else 'loop'
    if PAPER:
        if mode == 'once':
            paper_decide(ex, st)
            p = write_status(ex, st)
            print(json.dumps({'equity': p['equity'], 'returnPct': p['returnPct'],
                              'positions': len(p['positions']), 'trades': p['trades'],
                              'paper': p.get('paper')}, indent=2, ensure_ascii=False))
            return
        log.info('竞技场启动[PAPER 模拟]：主网公开行情 + 本地虚拟账本（不调用下单接口）')
        log.info('每 %.0fmin 决策，状态每 %.0fs 刷新；策略 %s',
                 LOOP_MIN, STATUS_SEC,
                 ' / '.join('%s(%d%%)' % (s['id'], s['weight'] * 100) for s in STRATS))
        last_decide = 0.0
        while True:
            try:
                now = time.time()
                do_decide = (now - last_decide) >= LOOP_MIN * 60
                if do_decide:
                    paper_decide(ex, st)
                    last_decide = now
                p = write_status(ex, st)
                if do_decide:
                    log.info('PAPER 权益 %.2fU (%+.2f%%) 持仓 %d 笔 成交 %d 笔',
                             p['equity'], p['returnPct'], len(p['positions']), p['trades'])
            except Exception as e:
                log.exception('本轮异常: %s', str(e)[:200])
                time.sleep(min(STATUS_SEC, 60))
                continue
            time.sleep(STATUS_SEC)
    if mode == 'once':
        decide(ex, st, dry=(DRY or '--dry' in sys.argv))
        p = write_status(ex, st)
        print(json.dumps({'equity': p['equity'], 'returnPct': p['returnPct'],
                          'stats': p['stats']}, indent=2, ensure_ascii=False))
        return
    log.info('竞技场启动: %.0fU / %d 标 / %gx / 每 %.0fmin；策略 %s',
             START_EQUITY, len(SYMBOLS), LEV, LOOP_MIN,
             ' / '.join('%s(%d%%)' % (s['id'], s['weight'] * 100) for s in STRATS))
    log.info('状态刷新每 %.0fs，交易决策每 %.0fmin', STATUS_SEC, LOOP_MIN)
    last_decide = 0.0
    while True:
        try:
            ex.options['adjustForTimeDifference'] = True
            now = time.time()
            do_decide = (now - last_decide) >= LOOP_MIN * 60
            if do_decide:
                decide(ex, st)
                last_decide = now
            p = write_status(ex, st)   # 每 STATUS_SEC 重写快照（含实时浮动盈亏）
            if do_decide:
                log.info('权益 %.2fU (%+.2f%%) 持仓 %d 笔 成交 %d 笔',
                         p['equity'], p['returnPct'], len(p['positions']), p['trades'])
        except Exception as e:
            log.exception('本轮异常: %s', str(e)[:200])
            time.sleep(min(STATUS_SEC, 60))
            continue
        time.sleep(STATUS_SEC)


if __name__ == '__main__':
    main()
