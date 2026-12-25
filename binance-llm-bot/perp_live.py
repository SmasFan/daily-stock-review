#!/usr/bin/env python3
"""全天候双向盘 · 实盘执行层（真实资金，主网 USD-M 永续）
=========================================================
信号与仓位口径完全沿用 perp_sim.py：
  1h×12 动量美股 ±8%、港股/中概 ±5% 开仓、±1% 离场、8% 止损 / 12% 止盈 / 峰值回吐 50%、
  5x、risk 1.0（满仓，PERP_LIVE_RISK 可调）、最多 12 仓、总名义 = 权益 × 5；
  UTC 0/1 点不开新仓，空仓时优先选美股。

与影子盘的区别只有执行：
  * 真实市价单开平（单向持仓，不带 positionSide）
  * 开仓后立刻挂服务器端 reduceOnly STOP_MARKET（引擎挂了也有止损）
  * 每轮先对账：交易所仓位 ← → 本地账本，服务器止损打掉后自动补记交易
  * 启动前置闸门（只读）：单向持仓、非多资产、key 无提现、名义 ≥ 5U
  * 日亏刹车：当日亏损 ≥ PERP_DAY_STOP（默认 8%）锁定至北京时间次日
  * 新仓受总名义和单方向名义约束，单向上限为总预算的 2/3

状态：state_perp_live.json；输出：data/binance_perp.json（页面同一张卡）
用法：python3 perp_live.py --check   # 只读自检
     python3 perp_live.py --loop    # 实盘循环（15min 决策）
"""
import os
import sys
import json
import time
import uuid
import math
import argparse
import datetime as dt

import ccxt
from dotenv import load_dotenv

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
load_dotenv(os.path.join(BASE, '.env'))
os.environ.setdefault('FAPI_URL', 'https://fapi.binance.com')   # algo_tools 主网
sys.path.insert(0, BASE)

import perp_sim as P          # noqa: E402  信号/标的池/时段（与影子盘同源）
import perp_shadow as SH      # noqa: E402  实盘同步模拟对照（不触碰交易所）
import perp_risk as R
import algo_tools             # noqa: E402  服务器端条件单

STATE = os.path.join(BASE, 'state_perp_live.json')
OUT = os.path.join(ROOT, 'data', 'binance_perp.json')
LEDGER = os.path.join(ROOT, 'data', 'binance_perp_live.json')   # 实盘完整记录（不截断）
PROXY = os.environ.get('PROXY', '')
LEV = P.LEV
RISK = float(os.environ.get('PERP_LIVE_RISK', '1.0'))   # 实盘总名义 = 权益 × LEV × RISK（满仓）
MAX_POS = int(os.environ.get('PERP_MAX_POS', '12'))
SL_PCT, TP_PCT, GIVE_BACK, FEE = P.SL_PCT, P.TP_PCT, P.GIVE_BACK, P.FEE
TRAIL_ON = P.TRAIL_ON
TRAIL_AT, TRAIL_DD, TRAIL_MIN_GAIN = P.TRAIL_AT, P.TRAIL_DD, P.TRAIL_MIN_GAIN
DAY_STOP = float(os.environ.get('PERP_DAY_STOP', '0.08'))
MIN_NOTIONAL = float(os.environ.get('MIN_NOTIONAL', '5'))
OPEN_COOLDOWN_MIN = float(os.environ.get('PERP_COOLDOWN_MIN', '60'))

NAME = dict((c[0], c[1]) for c in P.CONTRACTS)
GROUP = dict((c[0], c[2]) for c in P.CONTRACTS)
SYMS = [c[0] for c in P.CONTRACTS]
CSYM = dict((s, s[:-4] + '/USDT:USDT') for s in SYMS)     # TSLAUSDT -> TSLA/USDT:USDT


def log(msg):
    print('%s %s' % (dt.datetime.now().strftime('%m-%d %H:%M:%S'), msg), flush=True)


def exchange_net_realized(ex, since_ms):
    """交易所侧 since 以来的净已实现盈亏（含手续费与资金费）。

    本地账本靠 15min 轮询估算，服务器止损打掉的仓位只能拿到上一轮价格，
    会系统性少记亏损；本金若按本地 realized 反推，就会被误判成出入金。
    这里直接读交易所流水，作为本金与收益的唯一口径。
    """
    total = 0.0
    for typ in ('REALIZED_PNL', 'COMMISSION', 'FUNDING_FEE'):
        rows = ex.fapiPrivateGetIncome({'incomeType': typ, 'startTime': int(since_ms),
                                        'limit': 1000})
        total += sum(float(r.get('income') or 0) for r in rows)
    return round(total, 6)


def exchange_transfers(ex, since_ms, *, strict=False):
    """交易所侧 since 以来的净入金（转入为正、转出为负）。"""
    total = 0.0
    for typ in ('TRANSFER', 'INTERNAL_TRANSFER', 'CROSS_COLLATERAL_TRANSFER'):
        rows = ex.fapiPrivateGetIncome({'incomeType': typ, 'startTime': int(since_ms),
                                        'limit': 1000})
        if strict and (len(rows) >= 1000 or any(
                r.get('asset') != 'USDT' or int(r['time']) < since_ms + 1000
                for r in rows)):
            raise ValueError('划转历史不完整或无法确认起点秒内的划转')
        total += sum(float(r.get('income') or 0) for r in rows)
    return round(total, 6)


def shadow_transfer_flow(ex, shadow, live):
    """核实旧影子账本起点以来的资金流，失败时保留待迁移状态。"""
    try:
        if live.get('income_error') or live.get('net_deposit') is None:
            return None
        if not live.get('created') or shadow.get('linked_live_created') != live['created']:
            return None
        created = dt.datetime.fromisoformat(shadow['created']).timestamp()
        live_created = dt.datetime.fromisoformat(live['created']).timestamp()
        now = time.time()
        if not max(live_created, now - 89 * 86400) <= created <= now:
            return None
        return exchange_transfers(ex, int(created * 1000), strict=True)
    except Exception as e:
        log('！影子现金流历史无法核实: %s' % str(e)[:120])
        return None


def exchange_fees(ex, since_ms):
    """交易所侧 since 以来的手续费合计（负数，单位 U）。"""
    rows = ex.fapiPrivateGetIncome({'incomeType': 'COMMISSION', 'startTime': int(since_ms),
                                    'limit': 1000})
    return round(sum(float(r.get('income') or 0) for r in rows), 6)


def sync_principal(st, wallet, ex=None, max_age=0):
    """本金 = 期初本金 + 累计净入金；已实现盈亏只做统计，绝不参与本金推导。

    旧口径「本金 = 钱包 − 已实现」有两个致命问题：服务器止损的亏损会被当成出金
    把本金改小；本地补记又用上一轮价格估价少记亏损，两边一起漂。
    """
    fresh = (time.time() - float(st.get('realized_at') or 0)) < max_age
    if ex is not None and st.get('created') and not fresh:
        since = int(dt.datetime.fromisoformat(st['created']).timestamp() * 1000)
        try:
            realized = exchange_net_realized(ex, since)
            deposits = exchange_transfers(ex, since)
            fees = exchange_fees(ex, since)
            st.update(realized=realized, net_deposit=deposits, fees_realized=fees)
            st.pop('income_error', None)
            st['realized_at'] = time.time()
        except Exception as e:
            st['income_error'] = True
            log('！读交易所流水失败，沿用上次口径：%s' % str(e)[:120])
    base = st.get('base_equity')
    if base is None:
        base = round(float(wallet) - float(st.get('net_deposit') or 0) -
                     float(st.get('realized') or 0), 4)
        st['base_equity'] = base
    principal = round(float(base) + float(st.get('net_deposit') or 0), 4)
    old = st.get('start_equity')
    if old is None:
        st['start_equity'] = principal
        return 0.0
    flow = round(principal - float(old), 4)
    st['start_equity'] = principal
    if not flow:
        return 0.0
    day = st.get('day') or {}
    if day.get('open_equity'):
        day['open_equity'] = round(float(day['open_equity']) + flow, 4)
        st['day'] = day
    log('检测到资金变动 %+.2fU，本金调整为 %.2fU' % (flow, principal))
    return flow


# ------------------------------------------------------------------ 交易所
def make_ex():
    ex = ccxt.binance({
        'apiKey': os.environ.get('BN_API_KEY', ''),
        'secret': os.environ.get('BN_SECRET', ''),
        'enableRateLimit': True,
        'timeout': 20000,
        'proxies': {'http': PROXY, 'https': PROXY} if PROXY else None,
        'options': {'defaultType': 'future', 'adjustForTimeDifference': True,
                    'fetchMarkets': ['linear']},
    })
    ex.session.headers['Connection'] = 'close'
    ex.load_markets(['linear'])
    algo_tools.set_symbol_map(ex.markets)
    missing = [s for s in SYMS if CSYM.get(s) not in ex.markets]
    if missing:
        log('！主网缺这些合约，将跳过：%s' % ', '.join(missing))
    return ex


def preflight(ex):
    """只读检查：返回 (problems, warnings, snap)。problems 非空 = 禁止交易。"""
    probs, warns, snap = [], [], {}
    try:
        acct = ex.fapiPrivateV2GetAccount()
    except Exception as e:
        return ['读账户失败（IP 白名单 / key 权限 / 代理）：%s' % str(e)[:140]], warns, snap
    wallet = float(acct.get('totalWalletBalance') or 0)
    margin_bal = float(acct.get('totalMarginBalance') or 0) or wallet
    avail = float(acct.get('availableBalance') or 0)
    snap.update(wallet=round(wallet, 2), marginBalance=round(margin_bal, 2),
                available=round(avail, 2))

    try:
        dual = ex.fapiPrivateGetPositionSideDual()
        snap['positionSideDual'] = dual
        if dual.get('dualSidePosition'):
            probs.append('账户是双向持仓（hedge mode）：本引擎不带 positionSide，会被 -4061 拒。'
                         '先平掉全部仓位，再把持仓模式改成「单向」。')
    except Exception as e:
        warns.append('读持仓模式失败（按单向继续）：%s' % str(e)[:100])

    try:
        ma = ex.fapiPrivateGetMultiAssetsMargin()
        snap['multiAssetsMargin'] = ma
        if ma.get('multiAssetsMargin'):
            probs.append('账户开了多资产保证金：按 USDT 单一口径算仓位会失真，先关掉。')
    except Exception as e:
        warns.append('读多资产保证金模式失败：%s' % str(e)[:100])

    try:
        r = ex.sapiGetAccountApiRestrictions()
        snap['keyWithdrawals'] = bool(r.get('enableWithdrawals'))
        snap['ipRestrict'] = bool(r.get('ipRestrict'))
        if r.get('enableWithdrawals'):
            warns.append('key 带提现权限：建议关掉（交易不需要）。')
    except Exception as e:
        warns.append('读 key 权限失败：%s' % str(e)[:100])

    notional = margin_bal * LEV * RISK / max(MAX_POS, 1)
    snap['perSlotNotional'] = round(notional, 2)
    snap['maxGrossNotional'] = round(notional * MAX_POS, 2)
    snap['marginNeeded'] = round(notional * MAX_POS / LEV, 2)
    if notional < MIN_NOTIONAL:
        probs.append('单笔名义 %.2fU < 交易所最小 %.0fU：权益 %.2fU 撑不起 %d 仓，'
                     '先降 MAX_POS 或加资金。' % (notional, MIN_NOTIONAL, margin_bal, MAX_POS))
    # 满仓保证金是「总占用」，已有仓位时 available 已被扣掉，不能拿它比；
    # 应看钱包/保证金余额能否覆盖全部仓位的初始保证金。
    # 满仓时两者理论相等；账户原始余额与展示值有分位以下差异，留 0.01U 舍入容差
    if snap['marginNeeded'] > round(max(wallet, margin_bal), 2) + 0.01:
        probs.append('钱包 %.2fU / 保证金余额 %.2fU < 满仓所需 %.2fU。'
                     % (wallet, margin_bal, snap['marginNeeded']))

    try:
        poss = [p for p in ex.fetch_positions() if abs(float(p.get('contracts') or 0)) > 0]
        snap['openPositions'] = len(poss)
        outside = [((p.get('info') or {}).get('symbol') or p['symbol']) for p in poss
                   if ((p.get('info') or {}).get('symbol') or '') not in NAME]
        if outside:
            warns.append('账户有 %d 笔池外持仓（不归本引擎管，占保证金）：%s'
                         % (len(outside), ', '.join(outside[:6])))
    except Exception as e:
        warns.append('读持仓失败：%s' % str(e)[:100])
    return probs, warns, snap


# ------------------------------------------------------------------ 账本
def load_state():
    if os.path.exists(STATE):
        try:
            with open(STATE) as f:
                s = json.load(f)
            s.setdefault('positions', {})
            s.setdefault('trades', [])
            s.setdefault('equity_curve', [])
            return s
        except (OSError, ValueError) as exc:
            raise RuntimeError('无法读取实盘账本，停止执行') from exc
    return {'created': dt.datetime.now().isoformat(timespec='seconds'), 'positions': {},
            'trades': [], 'equity_curve': [], 'day': {}}


def save_state(st):
    tmp = STATE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def record_trade(st, **kw):
    st['trades'].append(kw)
    del st['trades'][:-400]


def ledger_payload(st, margin_bal, wallet, positions=None, shadow=None):
    """实盘完整账本：成交流水 + 统计 + 按日汇总 + 权益曲线（页面/顶栏卡直接读）。"""
    trades = st.get('trades') or []
    closes = [t for t in trades if t.get('action') == 'close']
    opens = [t for t in trades if t.get('action') == 'open']
    wins = [t for t in closes if float(t.get('pnl') or 0) > 0]
    losses = [t for t in closes if float(t.get('pnl') or 0) <= 0]
    gw = sum(float(t['pnl']) for t in wins)
    gl = abs(sum(float(t['pnl']) for t in losses))
    fees = sum(float(t.get('fee', float(t.get('notional') or 0) * FEE))
               for t in opens + closes)
    if st.get('fees_realized') is not None:
        fees = abs(float(st['fees_realized']))
    start = float(st.get('start_equity') or margin_bal)
    if st.get('realized') is not None:
        realized = round(float(st.get('realized') or 0), 4)
    else:
        realized = round(sum(float(t.get('pnl') or 0) for t in closes), 4)
    day = st.get('day') or {}
    day_open = float(day.get('open_equity') or 0)
    today_ret = round((margin_bal / day_open - 1) * 100, 2) if day_open else None
    day_pnl = round(margin_bal - day_open, 4) if day_open else None
    days = {}
    for t in closes:
        d = (t.get('ts') or '')[:10]
        v = days.setdefault(d, {'date': d, 'pnl': 0.0, 'trades': 0, 'wins': 0})
        v['pnl'] = round(v['pnl'] + float(t.get('pnl') or 0), 4)
        v['trades'] += 1
        v['wins'] += 1 if float(t.get('pnl') or 0) > 0 else 0
    day_rows = sorted(days.values(), key=lambda x: x['date'], reverse=True)
    out = {'generatedAt': dt.datetime.now().isoformat(timespec='seconds'),
            'mode': '实盘 · 真实下单 · 主网 USD-M',
            'account': {'start_equity': round(start, 4), 'equity': round(margin_bal, 4),
                        'wallet': round(wallet, 4), 'realized': realized,
                        'returnPct': round((margin_bal / start - 1) * 100, 2) if start else 0,
                        'today_ret': today_ret, 'day_pnl': day_pnl,
                        'unrealized': round(margin_bal - wallet, 4)},
            'stats': {'trades': len(closes), 'opens': len(opens), 'wins': len(wins),
                      'losses': len(losses),
                      'win_rate': round(len(wins) / len(closes) * 100, 1) if closes else None,
                      'pf': round(gw / gl, 2) if gl > 0 else None,
                      'avg_win': round(gw / len(wins), 4) if wins else 0,
                      'avg_loss': round(-gl / len(losses), 4) if losses else 0,
                      'gross_win': round(gw, 4), 'gross_loss': round(-gl, 4),
                      'fees': round(fees, 4)},
            'days': day_rows,
            'risk_alerts': risk_alerts(st),
            'positions': positions or [],
            'trades': trades[::-1],
            'equity_curve': st.get('equity_curve', [])[-120:]}
    if shadow:
        out['shadow'] = shadow
    return out


def write_ledger(st, margin_bal, wallet, positions=None, shadow=None):
    d = ledger_payload(st, margin_bal, wallet, positions, shadow)
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    tmp = LEDGER + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LEDGER)


def ex_positions(ex):
    """返回 {合约id: {...}}，键与本地账本一致（NVDAUSDT，不是 NVDA）。"""
    out = {}
    for p in ex.fetch_positions():
        amt = abs(float(p.get('contracts') or 0))
        if amt <= 0:
            continue
        sym = (p.get('info') or {}).get('symbol') or p['symbol'].replace('/', '').split(':')[0]
        out[sym] = {'side': 'long' if p.get('side') == 'long' else 'short',
                    'qty': amt, 'entry': float(p.get('entryPrice') or 0),
                    'notional': abs(float(p.get('notional') or 0))}
    return out


def close_fill(ex, sym, p, qty):
    """Read only unused closing executions, bounded by the observed size decrease."""
    opened = p.get('opened')
    if not opened:
        return None
    now = int(time.time() * 1000)
    since = max(int(dt.datetime.fromisoformat(opened).timestamp() * 1000),
                now - 6 * 86400000, int(p.get('last_fill_ms') or 0))
    try:
        rows = ex.fapiPrivateGetUserTrades({'symbol': sym, 'startTime': since, 'limit': 1000})
    except Exception:
        return None
    close_side = 'SELL' if p['side'] == 'long' else 'BUY'
    used = set(p.get('close_fill_ids', []))
    rows = sorted((r for r in rows if r.get('id') is not None
                   and str(r['id']) not in used and r.get('side') == close_side),
                  key=lambda r: (int(r['time']), int(r['id'])))
    filled = value = fee = 0.0
    ids = []
    for row in rows:
        amount = float(row['qty'])
        if filled + amount > qty + max(1e-10, qty * 1e-7):
            break
        filled += amount
        value += amount * float(row['price'])
        fee += (float(row['commission']) if row.get('commissionAsset') == 'USDT'
                else amount * float(row['price']) * FEE)
        ids.append(str(row['id']))
        if math.isclose(filled, qty, rel_tol=1e-7, abs_tol=1e-10):
            return value / filled, fee, ids, int(row['time'])
    return None


def reconcile(ex, st):
    live = ex_positions(ex)
    for sym, p in list(st['positions'].items()):
        current = live.get(sym)
        same_side = current and current['side'] == p['side']
        remaining = current['qty'] if same_side else 0
        qty = p['qty'] - remaining
        if qty > max(1e-10, p['qty'] * 1e-7):
            fill = close_fill(ex, sym, p, qty)
            if not fill and p.get('opened'):
                # Keep the old basis until exchange trade history catches up.
                st.setdefault('unsettled', {})[sym] = True
                if not remaining:
                    st.setdefault('last_exit', {}).setdefault(sym, time.time())
                continue
            fill_time = time.time()
            if fill:
                px, fee, ids, stamp = fill
                fill_time = stamp / 1000
                p['last_fill_ms'] = stamp
                p.setdefault('close_fill_ids', []).extend(ids)
            else:
                px = p.get('last_px') or p['entry']
                fee = qty * px * FEE
            entry_fee = float(p.get('entry_fee', p['entry'] * p['qty'] * FEE))
            allocated = entry_fee * qty / p['qty']
            sign = 1 if p['side'] == 'long' else -1
            net = (px - p['entry']) * sign * qty - fee - allocated
            record_trade(st, ts=dt.datetime.fromtimestamp(fill_time).isoformat(timespec='seconds'),
                         sym=sym, cn=NAME.get(sym, sym), action='close', side=p['side'],
                         entry=p['entry'], price=px, notional=qty * p['entry'], qty=qty,
                         pnl=round(net, 4), fee=fee, estimated=not bool(fill),
                         reason=st.get('pending', {}).get(sym, {}).get('reason')
                         or '交易所侧平仓（服务器止损/外部）', session=p.get('session', ''))
            if not st.get('realized_at'):
                st['realized'] = st.get('realized', 0) + net
            p['entry_fee'] = entry_fee - allocated
            if not remaining:
                st['positions'].pop(sym)
                st.setdefault('last_exit', {})[sym] = fill_time
                if p.get('algoId'):
                    st.setdefault('stop_cleanup', {})[str(p['algoId'])] = sym
        st.setdefault('unsettled', {}).pop(sym, None)
        if same_side:
            p['qty'] = current['qty']
            p['entry'] = current['entry'] or p['entry']
            p['notional'] = p['qty'] * p['entry']
    for sym, p in live.items():
        if sym in st['positions'] or sym not in NAME:
            continue
        intent = st.get('pending', {}).get(sym, {})
        adopted = st['positions'][sym] = {
            **p, 'notional': p['qty'] * p['entry'], 'peak': 0.0,
            'opened': intent.get('opened') or dt.datetime.now().isoformat(timespec='milliseconds'),
            'session': P.session_label()[1],
            'desc': intent.get('reason') or '外部持仓（已接管）',
        }
        adopted['entry_fee'] = adopted['notional'] * FEE
        record_trade(st, ts=adopted['opened'], sym=sym, cn=NAME[sym], action='open',
                     side=p['side'], entry=p['entry'], price=p['entry'],
                     notional=adopted['notional'], pnl=0, fee=adopted['entry_fee'],
                     reason=adopted['desc'], session=adopted['session'])
        adopted['logged'] = True
    return live


def stop_spec(ex, sym, p):
    side = 'SELL' if p['side'] == 'long' else 'BUY'
    raw = p['entry'] * (1 - SL_PCT if side == 'SELL' else 1 + SL_PCT)
    trigger = float(ex.price_to_precision(CSYM[sym], raw))
    qty = ex.amount_to_precision(CSYM[sym], p['qty'])
    return side, qty, trigger


def matching_stop(orders, sym, side, qty, trigger):
    for o in orders:
        if (o.get('symbol') == sym and o.get('side') == side
                and o.get('orderType', o.get('type')) == 'STOP_MARKET'
                and o.get('algoStatus') == 'NEW'
                and str(o.get('reduceOnly')).lower() == 'true'
                and o.get('positionSide', 'BOTH') == 'BOTH'
                and o.get('workingType', 'CONTRACT_PRICE') == 'CONTRACT_PRICE'
                and float(o.get('quantity') or 0) == float(qty)
                and float(o.get('triggerPrice') or 0) == trigger
                and o.get('algoId')):
            return o
    return None


def verify_stop(ex, sym, p, cleanup=None):
    old_id = p.get('algoId')
    p['stop'] = None
    try:
        side, qty, trigger = stop_spec(ex, sym, p)
        if float(qty) <= 0 or not math.isclose(float(qty), p['qty'], rel_tol=1e-9):
            raise ValueError('止损数量精度与实际仓位不符')
        orders = algo_tools.open_algo_orders(CSYM[sym])
        match = matching_stop(orders, sym, side, qty, trigger)
        if not match:
            try:
                algo_tools.place_stop_market(CSYM[sym], side, qty, trigger)
            except Exception as exc:
                log('！提交保护单结果待核对 %s: %s' % (sym, str(exc)[:100]))
            orders = algo_tools.open_algo_orders(CSYM[sym])
            match = matching_stop(orders, sym, side, qty, trigger)
        if not match:
            raise ValueError('未核实到方向、数量、触发价均匹配的服务器保护单')
        p.update(stop=trigger, algoId=match['algoId'])
        if old_id and str(old_id) != str(match['algoId']):
            try:
                algo_tools.cancel_algo(CSYM[sym], algo_id=old_id)
            except Exception as exc:
                if cleanup is not None:
                    cleanup[str(old_id)] = sym
                log('！旧保护单待清理 %s: %s' % (sym, str(exc)[:100]))
        return True
    except Exception as exc:
        log('！保护未验证，禁止开仓 %s: %s' % (sym, str(exc)[:140]))
        return False


def update_protection(ex, st, live):
    unprotected = st['unprotected'] = []
    cleanup = st.setdefault('stop_cleanup', {})
    for old_id, sym in list(cleanup.items()):
        if sym in live and not st['positions'].get(sym, {}).get('stop'):
            continue
        try:
            orders = algo_tools.open_algo_orders(CSYM[sym])
            if any(str(o.get('algoId')) == str(old_id) for o in orders):
                algo_tools.cancel_algo(CSYM[sym], algo_id=old_id)
            cleanup.pop(old_id)
        except Exception as exc:
            log('！清理已平仓止损失败 %s: %s' % (sym, str(exc)[:100]))
    for sym, current in live.items():
        if sym not in NAME:
            # External positions count against exposure and require operator review.
            unprotected.append(sym)
            continue
        local = st['positions'].get(sym)
        if not local or sym in st.get('unsettled', {}):
            actual = {**current, 'algoId': (local or {}).get('algoId')}
            ok = verify_stop(ex, sym, actual, cleanup)
            if local:
                local.update(stop=actual['stop'], algoId=actual.get('algoId'))
        else:
            ok = verify_stop(ex, sym, local, cleanup)
        if not ok:
            unprotected.append(sym)


def risk_alerts(st):
    alerts = []
    for key, title in (('unprotected', '保护未验证'), ('pending', '订单待核对'),
                       ('unsettled', '成交待核对'), ('stop_cleanup', '旧保护待清理')):
        if st.get(key):
            affected = st[key].values() if key == 'stop_cleanup' else st[key]
            alerts.append(title + ' · ' + ' / '.join(sorted(set(affected))))
    if st.get('income_error'):
        alerts.append('账户流水待核对')
    if (st.get('day') or {}).get('locked'):
        alerts.append('日亏锁定')
    return alerts


def sync_open_fee(ex, st, sym, intent, order_id):
    p = st['positions'].get(sym)
    if not p or p.get('opened') != intent['opened'] or p.get('entry_fee_exact'):
        return
    try:
        rows = ex.fapiPrivateGetUserTrades({'symbol': sym, 'orderId': order_id, 'limit': 1000})
        rows = [r for r in rows if str(r.get('orderId')) == str(order_id)]
        if (not rows or not math.isclose(sum(float(r['qty']) for r in rows), p['qty'], rel_tol=1e-7)
                or any(r.get('commissionAsset') != 'USDT' for r in rows)):
            return
        fee = sum(float(r['commission']) for r in rows)
    except Exception:
        return
    p.update(entry_fee=fee, entry_fee_exact=True)
    for trade in reversed(st['trades']):
        if trade.get('action') == 'open' and trade.get('sym') == sym and trade.get('ts') == p['opened']:
            trade['fee'] = fee
            break


def resolve_orders(ex, st, live):
    for sym, intent in list(st.get('pending', {}).items()):
        try:
            order = ex.fapiPrivateGetOrder({'symbol': sym,
                                            'origClientOrderId': intent['id']})
            status = order.get('status')
            if not intent['reduce'] and order.get('orderId'):
                sync_open_fee(ex, st, sym, intent, order['orderId'])
            filled = float(order.get('executedQty') or 0)
            if status not in ('FILLED', 'CANCELED', 'EXPIRED', 'EXPIRED_IN_MATCH', 'REJECTED'):
                continue
            current = live.get(sym) or {}
            actual = current.get('qty', 0)
            if not intent['reduce'] and actual and current.get('side') != intent.get('side'):
                continue
            expected = max(0, intent['before'] + (-filled if intent['reduce'] else filled))
            if not filled or (sym not in st.get('unsettled', {})
                              and math.isclose(actual, expected, abs_tol=1e-10, rel_tol=1e-7)):
                st['pending'].pop(sym)
                continue
            if intent['reduce'] and actual < expected and sym not in st.get('unsettled', {}):
                st['pending'].pop(sym)
                continue
            if not intent['reduce'] and not actual and sym not in st['positions']:
                # An open and a server/external close can both occur between polls.
                # Use the order's executed quantity only as a cost basis for reconciliation.
                entry = float(order.get('avgPrice') or 0)
                if entry:
                    basis = {'side': intent['side'], 'qty': filled, 'entry': entry,
                             'opened': intent['opened']}
                    if close_fill(ex, sym, basis, filled):
                        st['positions'][sym] = basis
                        reconcile(ex, st)
                        if sym not in st['positions']:
                            st['pending'].pop(sym)
        except Exception as exc:
            log('！订单结果待核对 %s: %s' % (sym, str(exc)[:120]))


def market_order(ex, st, sym, side, qty, why, reduce=False):
    pending = st.setdefault('pending', {})
    if sym in pending:
        return False
    intent = pending[sym] = {
        'id': 'perp-' + uuid.uuid4().hex[:24], 'reduce': reduce, 'reason': why, 'side': side,
        'before': st['positions'].get(sym, {}).get('qty', 0),
        'opened': dt.datetime.now().isoformat(timespec='milliseconds'),
    }
    save_state(st)
    try:
        ex.create_order(CSYM[sym], 'market', 'buy' if side == 'long' else 'sell',
                        qty, None, {'reduceOnly': reduce, 'newClientOrderId': intent['id']})
    except (ccxt.InvalidOrder, ccxt.InsufficientFunds) as exc:
        pending.pop(sym)
        log('订单被拒 %s: %s' % (sym, str(exc)[:120]))
    except Exception as exc:
        log('！订单提交结果待核对 %s: %s' % (sym, str(exc)[:120]))
    live = reconcile(ex, st)
    update_protection(ex, st, live)
    resolve_orders(ex, st, live)
    save_state(st)
    return sym in st['positions']


def open_position(ex, st, sym, side, notional, reason):
    if risk_alerts(st) or sym in st['positions']:
        return False
    if not ex.market(CSYM[sym]).get('active', True):
        return False
    ex.set_leverage(int(LEV), CSYM[sym])
    px = float(ex.fetch_ticker(CSYM[sym])['last'])
    qty = float(ex.amount_to_precision(CSYM[sym], notional / px))
    if qty * px < MIN_NOTIONAL:
        return False
    return market_order(ex, st, sym, side, qty, reason)


def close_position(ex, st, sym, px, why):
    p = st['positions'].get(sym)
    if p and sym not in st.get('unsettled', {}):
        market_order(ex, st, sym, 'short' if p['side'] == 'long' else 'long',
                     p['qty'], why, reduce=True)


# ------------------------------------------------------------------ 主循环
def run_once(ex, st):
    live = reconcile(ex, st)
    update_protection(ex, st, live)
    resolve_orders(ex, st, live)
    for sym, p in st['positions'].items():
        if not p.get('logged'):
            record_trade(st, ts=p['opened'], sym=sym, cn=NAME.get(sym, sym),
                         action='open', side=p['side'], entry=p['entry'], price=p['entry'],
                         notional=p['notional'], pnl=0, fee=p.get('entry_fee', 0),
                         reason=p['desc'], session=p['session'])
            p['logged'] = True
    save_state(st)
    bars, errs = {}, {}
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _f(s, i):
        time.sleep(i * 0.08)
        return P.fetch_klines(s)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_f, s, i): s for i, s in enumerate(SYMS)}
        for f in as_completed(futs):
            s = futs[f]
            try:
                bars[s] = f.result()
            except Exception as e:
                errs[s] = str(e)[:100]
    # 持仓标的的日线：给页面补周/月涨跌（1h K 线只有约 4 天，不够算 20 日）。
    daily, daily_errs = {}, {}
    held = list(st.get('positions') or {})
    if held:
        def _f_daily(s, i):
            time.sleep(i * 0.08)
            return s, P.fetch_klines(s, interval='1d', limit=30)

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {pool.submit(_f_daily, s, i): s for i, s in enumerate(held)}
            for f in as_completed(futs):
                s = futs[f]
                try:
                    _, rows = f.result()
                    if rows:
                        daily[s] = rows
                except Exception as e:
                    daily_errs[s] = str(e)[:100]
    price, sigs, chg = {}, {}, {}
    for s in SYMS:
        b = bars.get(s)
        if not b or len(b) < 3:
            continue
        price[s] = b[-1]['c']
        ref = b[-25]['c'] if len(b) >= 25 else b[0]['c']
        chg[s] = (b[-1]['c'] / ref - 1) * 100 if ref else 0.0
        th = P.MOM_TH_US if GROUP.get(s) == 'us' else P.MOM_TH
        if len(b) >= P.MOM_N + 2:
            sigs[s] = P.calc_signal([x['c'] for x in b], th)

    acct = ex.fapiPrivateV2GetAccount()
    wallet = float(acct.get('totalWalletBalance') or 0)
    margin_bal = float(acct.get('totalMarginBalance', wallet))
    sync_principal(st, wallet, ex)
    now_utc = dt.datetime.now(dt.timezone.utc)
    locked = R.day_locked(st, now_utc, margin_bal, DAY_STOP)
    save_state(st)
    shadow = None
    try:
        sh_state = SH.advance_saved(
            st, margin_bal, price, sigs, GROUP, NAME, P.session_label()[1],
            now_utc, allow_open=P.can_open_now(now_utc),
            lookup_flow=lambda old: shadow_transfer_flow(ex, old, st))
        shadow = SH.save(sh_state)
    except Exception as e:
        log('！模拟对照本轮未更新: %s' % str(e)[:140])

    # 1) 离场：先看服务器止损是否已成交（对账已处理），再判本地规则
    for sym, p in list(st['positions'].items()):
        px = price.get(sym)
        if not px or sym in st.get('unsettled', {}):
            continue
        p['last_px'] = px
        sign = 1 if p['side'] == 'long' else -1
        gain = (px / p['entry'] - 1) * sign
        p['peak'] = max(float(p.get('peak') or 0), gain)
        peak = p['peak']
        reason = ''
        if gain <= -SL_PCT:
            reason = '止损 %.1f%%' % (gain * 100)
        elif gain >= TP_PCT:
            reason = '止盈 +%.1f%%' % (gain * 100)
        elif peak >= TP_PCT * 0.6 and gain <= peak * (1 - GIVE_BACK):
            reason = '峰值回吐 %.1f%%→%.1f%%' % (peak * 100, gain * 100)
        elif TRAIL_ON and peak >= TRAIL_AT and (peak - gain) >= TRAIL_DD and gain > TRAIL_MIN_GAIN:
            reason = '移动止盈 峰值%.1f%%→%.1f%%' % (peak * 100, gain * 100)
        elif sym in sigs:
            mom = sigs[sym][1]
            reversed_ = (mom > 0 and p['side'] == 'short') or (mom < 0 and p['side'] == 'long')
            if abs(mom) < P.EXIT_TH or reversed_:
                reason = '信号反转/动量归零'
        if reason:
            try:
                close_position(ex, st, sym, px, reason)
            except Exception as e:
                log('！平仓失败 %s: %s' % (sym, str(e)[:140]))

    # 2) 日亏刹车 + 开仓
    live = reconcile(ex, st)
    update_protection(ex, st, live)
    resolve_orders(ex, st, live)
    acct = ex.fapiPrivateV2GetAccount()
    wallet = float(acct['totalWalletBalance'])
    margin_bal = float(acct['totalMarginBalance'])
    locked = R.day_locked(st, now_utc, margin_bal, DAY_STOP) or locked
    save_state(st)
    day = st['day']
    today = day['date']
    if risk_alerts(st):
        log('禁止开仓 · ' + '；'.join(risk_alerts(st)))
    elif not locked and P.can_open_now(now_utc):
        cands = [s for s in SYMS if s in sigs and sigs[s][0] != 'flat'
                 and s not in st['positions'] and s not in live]
        for sym in P.rank_candidates(cands, sigs, GROUP):
            if risk_alerts(st) or len(st['positions']) >= MAX_POS:
                break
            last = float(st.get('last_exit', {}).get(sym) or 0)
            if last and time.time() - last < OPEN_COOLDOWN_MIN * 60:
                continue
            exposure = {s: {**p, 'notional': max(p['qty'] * price.get(s, p['entry']),
                                                 live.get(s, {}).get('notional', 0))}
                        for s, p in st['positions'].items()}
            notional = R.entry_budget(exposure, sigs[sym][0], margin_bal, LEV, RISK, MAX_POS)
            notional = min(notional, max(0, float(acct['availableBalance'])) * LEV / (1 + LEV * FEE))
            if notional < MIN_NOTIONAL:
                continue
            try:
                if open_position(ex, st, sym, sigs[sym][0], notional, sigs[sym][2]):
                    acct = ex.fapiPrivateV2GetAccount()
                    wallet = float(acct['totalWalletBalance'])
                    margin_bal = float(acct['totalMarginBalance'])
                    if R.day_locked(st, now_utc, margin_bal, DAY_STOP):
                        save_state(st)
                        break
            except Exception as e:
                log('！开仓失败 %s: %s' % (sym, str(e)[:140]))
                break
            time.sleep(0.4)

    # 3) 权益与输出
    shadow = SH.refresh_summary(shadow, margin_bal, float(st.get('net_deposit') or 0))
    equity = margin_bal
    ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    curve = [x for x in st['equity_curve'] if x.get('date') == today]
    others = [x for x in st['equity_curve'] if x.get('date') != today]
    day_open = float(day.get('open_equity') or (curve[0]['equity'] if curve else equity))
    pts = ([curve[0], {'date': today, 'ts': ts, 'equity': round(equity, 4)}]
           if curve else [{'date': today, 'ts': ts, 'equity': round(equity, 4)}])
    st['equity_curve'] = (others + pts)[-40:]
    day_ret_out = (equity / day_open - 1) * 100 if day_open else 0.0
    day_pnl = equity - day_open if day_open else 0.0

    positions = []
    for sym, p in st['positions'].items():
        if sym in st.get('unsettled', {}):
            current = live.get(sym)
            if not current or current['side'] != p['side']:
                continue
            p = {**p, **current, 'notional': current['qty'] * current['entry']}
        px = price.get(sym, p.get('last_px') or p['entry'])
        sign = 1 if p['side'] == 'long' else -1

        def day_chg(n):
            b = daily.get(sym) or []
            if len(b) <= n:
                return None
            prev, last = b[-1 - n]['c'], b[-1]['c']
            return round((last / prev - 1) * 100, 2) if prev else None

        positions.append({'sym': sym, 'cn': NAME.get(sym, sym), 'group': GROUP.get(sym, ''),
                          'side': p['side'], 'entry': p['entry'], 'price': px,
                          'notional': p.get('notional'), 'lev': LEV,
                          'pnl': round((px / p['entry'] - 1) * sign * (p.get('notional') or 0), 4),
                          'pnl_pct': round((px / p['entry'] - 1) * sign * 100, 2),
                          'dayChange': round(chg[sym], 2) if sym in chg else None,
                          'weekChange': day_chg(5), 'monthChange': day_chg(20),
                          'margin': round((p.get('notional') or 0) / LEV, 4),
                          'opened': p.get('opened'), 'session': p.get('session', ''),
                          'desc': p.get('desc', ''), 'stop': p.get('stop')})
    positions.sort(key=lambda x: -abs(x['pnl']))
    rows = [{'sym': s, 'cn': NAME[s], 'group': GROUP[s], 'group_label': P.GROUP_LABEL[GROUP[s]],
             'price': price.get(s), 'signal': sigs.get(s, ('flat', 0, ''))[0],
             'mom': round(sigs.get(s, ('flat', 0, ''))[1] * 100, 2),
             'desc': sigs.get(s, ('flat', 0, ''))[2],
             'side': st['positions'].get(s, {}).get('side', ''),
             'entry': st['positions'].get(s, {}).get('entry'),
             'err': errs.get(s, '')} for s in SYMS]
    errors = dict(errs)
    errors.update({'daily:' + s: e for s, e in daily_errs.items()})
    out = {'generatedAt': ts, 'session': P.session_label()[0], 'session_key': P.session_label()[1],
           'mode': '实盘 · 真实下单 · 主网 USD-M', 'live': True,
           'note': '真实资金：%d 仓 × 单笔 %.2fU 名义，%.0fx，risk %.2f，美股阈值 %.0f%% / 其他 %.0f%%、美股优先，服务器端 reduceOnly 止损 %.0f%%。'
                   % (MAX_POS, margin_bal * LEV * RISK / max(MAX_POS, 1), LEV, RISK,
                      P.MOM_TH_US * 100, P.MOM_TH * 100, SL_PCT * 100),
           'account': {'start_cash': round(float(st.get('start_equity') or margin_bal), 2),
                       'start_equity': round(float(st.get('start_equity') or margin_bal), 4),
                       'equity': round(equity, 4), 'wallet': round(wallet, 4),
                       'realized': round(st.get('realized', 0.0), 4),
                       'returnPct': round((equity / float(st.get('start_equity') or margin_bal) - 1) * 100, 2)
                                    if st.get('start_equity') else 0.0,
                       'today_ret': round(day_ret_out, 2), 'day_pnl': round(day_pnl, 4),
                       'lev': LEV, 'risk': RISK,
                       'max_pos': MAX_POS, 'sl_pct': SL_PCT, 'tp_pct': TP_PCT, 'trail_on': TRAIL_ON,
                       'mom_n': P.MOM_N, 'mom_th': P.MOM_TH, 'mom_th_us': P.MOM_TH_US,
                       'tf': P.TIMEFRAME,
                       'block_hours': sorted(P.OPEN_BLOCK_HOURS),
                       'positions': len(st['positions'])},
           'positions': positions, 'contracts': rows,
           'star50_proxy': {'label': '科创50代理 · 中国科技等权篮子', 'chg': None, 'mom': None,
                            'note': '仅方向参考，不单独下单'},
           'trades': st['trades'][-40:][::-1], 'equity_curve': st['equity_curve'][-40:],
           'shadow': shadow, 'risk_alerts': risk_alerts(st), 'errors': errors}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    save_state(st)
    write_ledger(st, margin_bal, wallet, positions, out.get('shadow'))
    return out


def write_out(out):
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)


def refresh_snapshot(ex, st, out):
    """轻量刷新账户与持仓现价：不重算信号、不下单、不改 15 分钟决策节奏。"""
    acct = ex.fapiPrivateV2GetAccount()
    wallet = float(acct.get('totalWalletBalance') or 0)
    margin_bal = float(acct.get('totalMarginBalance', wallet))
    flow = sync_principal(st, wallet, ex, max_age=55)
    previous_day = dict(st.get('day') or {})
    R.day_locked(st, dt.datetime.now(dt.timezone.utc), margin_bal, DAY_STOP)
    out['risk_alerts'] = risk_alerts(st)
    out['shadow'] = SH.refresh_summary(out.get('shadow'), margin_bal,
                                       float(st.get('net_deposit') or 0))
    px = {}
    try:
        for row in ex.fapiPublicGetTickerPrice():
            px[row['symbol']] = float(row['price'])
    except Exception:
        pass

    start = float(st.get('start_equity') or margin_bal)
    day = st.get('day') or {}
    day_open = float(day.get('open_equity') or margin_bal)
    out['generatedAt'] = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    out.setdefault('account', {}).update({
        'start_cash': round(start, 2), 'start_equity': round(start, 4),
        'equity': round(margin_bal, 4), 'wallet': round(wallet, 4),
        'realized': round(float(st.get('realized') or 0.0), 4),
        'returnPct': round((margin_bal / start - 1) * 100, 2) if start else 0.0,
        'today_ret': round((margin_bal / day_open - 1) * 100, 2) if day_open else 0.0,
        'day_pnl': round(margin_bal - day_open, 4) if day_open else 0.0,
        'unrealized': round(margin_bal - wallet, 4),
    })
    for p in out.get('positions') or []:
        q = px.get(p['sym'])
        if not q:
            continue
        p['price'] = q
        sign = 1 if p['side'] == 'long' else -1
        p['pnl'] = round((q / p['entry'] - 1) * sign * float(p.get('notional') or 0), 4)
        p['pnl_pct'] = round((q / p['entry'] - 1) * sign * 100, 2)
    for r in out.get('contracts') or []:
        if px.get(r['sym']):
            r['price'] = px[r['sym']]
    write_out(out)
    write_ledger(st, margin_bal, wallet, out.get('positions') or [], out.get('shadow'))
    if flow or st['day'] != previous_day:
        save_state(st)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--loop', action='store_true')
    ap.add_argument('--interval', type=int, default=900)
    ap.add_argument('--refresh-interval', type=int, default=10)
    a = ap.parse_args()
    ex = make_ex()
    probs, warns, snap = preflight(ex)
    print(json.dumps(snap, ensure_ascii=False, indent=2))
    for w in warns:
        print('! 提醒:', w)
    for p in probs:
        print('x 阻断:', p)
    if a.check:
        print('\n结论:', '可通过' if not probs else '不可进入（%d 项待修）' % len(probs))
        return 1 if probs else 0
    if probs:
        print('\n前置检查未通过，拒绝交易循环。')
        return 1
    st = load_state()
    log('实盘启动：%d 仓 × %.2fU 名义 / %.0fx / risk %.2f / 美股阈值 %.0f%% / 其他 %.0f%% / 止损 %.0f%% / 禁开 UTC %s' %
        (MAX_POS, snap['perSlotNotional'], LEV, RISK, P.MOM_TH_US * 100, P.MOM_TH * 100, SL_PCT * 100,
         ','.join(str(x) for x in sorted(P.OPEN_BLOCK_HOURS))))
    if not a.loop:
        o = run_once(ex, st)
        print('净值 %.2fU 持仓 %d' % (o['account']['equity'], o['account']['positions']))
        return 0
    out = None
    while True:
        try:
            o = run_once(ex, st)
            out = o
            log('[progress] 净值 %.2fU 今日 %+.2f%% 持仓 %d'
                % (o['account']['equity'], o['account']['today_ret'], o['account']['positions']))
        except Exception as e:
            log('本轮失败: %s' % str(e)[:200])
        deadline = time.time() + a.interval
        while a.refresh_interval > 0 and time.time() < deadline:
            time.sleep(min(a.refresh_interval, max(0.0, deadline - time.time())))
            if out is None:
                break
            try:
                refresh_snapshot(ex, st, out)
            except Exception as e:
                log('刷新快照失败: %s' % str(e)[:160])
        if a.refresh_interval <= 0:
            time.sleep(max(0.0, deadline - time.time()))


if __name__ == '__main__':
    sys.exit(main())
