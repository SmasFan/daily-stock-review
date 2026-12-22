#!/usr/bin/env python3
"""全天候双向盘 · 实盘执行层（真实资金，主网 USD-M 永续）
=========================================================
信号与仓位口径完全沿用 perp_sim.py：
  1h×12 动量 ±3% 开仓、±1% 离场、8% 止损 / 12% 止盈 / 峰值回吐 50%、
  5x、risk 0.5、最多 12 仓、总名义 = 权益 × 5 × 0.5。

与影子盘的区别只有执行：
  * 真实市价单开平（单向持仓，不带 positionSide）
  * 开仓后立刻挂服务器端 reduceOnly STOP_MARKET（引擎挂了也有止损）
  * 每轮先对账：交易所仓位 ← → 本地账本，服务器止损打掉后自动补记交易
  * 启动前置闸门（只读）：单向持仓、非多资产、key 无提现、名义 ≥ 5U
  * 日亏刹车：当日亏损 ≥ PERP_DAY_STOP（默认 8%）停开新仓，只管已有仓位

状态：state_perp_live.json；输出：data/binance_perp.json（页面同一张卡）
用法：python3 perp_live.py --check   # 只读自检
     python3 perp_live.py --loop    # 实盘循环（15min 决策）
"""
import os
import sys
import json
import time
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
import algo_tools             # noqa: E402  服务器端条件单

STATE = os.path.join(BASE, 'state_perp_live.json')
OUT = os.path.join(ROOT, 'data', 'binance_perp.json')
LEDGER = os.path.join(ROOT, 'data', 'binance_perp_live.json')   # 实盘完整记录（不截断）
PROXY = os.environ.get('PROXY', '')
LEV = P.LEV
RISK = P.RISK
MAX_POS = int(os.environ.get('PERP_MAX_POS', '12'))
SL_PCT, TP_PCT, GIVE_BACK, FEE = P.SL_PCT, P.TP_PCT, P.GIVE_BACK, P.FEE
DAY_STOP = float(os.environ.get('PERP_DAY_STOP', '0.08'))
MIN_NOTIONAL = float(os.environ.get('MIN_NOTIONAL', '5'))
OPEN_COOLDOWN_MIN = float(os.environ.get('PERP_COOLDOWN_MIN', '60'))

NAME = dict((c[0], c[1]) for c in P.CONTRACTS)
GROUP = dict((c[0], c[2]) for c in P.CONTRACTS)
SYMS = [c[0] for c in P.CONTRACTS]
CSYM = dict((s, s[:-4] + '/USDT:USDT') for s in SYMS)     # TSLAUSDT -> TSLA/USDT:USDT


def log(msg):
    print('%s %s' % (dt.datetime.now().strftime('%m-%d %H:%M:%S'), msg), flush=True)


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
    if snap['marginNeeded'] > avail:
        probs.append('可用保证金 %.2fU < 满仓所需 %.2fU。' % (avail, snap['marginNeeded']))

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
        except Exception:
            pass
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


def ledger_payload(st, margin_bal, wallet, positions=None):
    """实盘完整账本：成交流水 + 统计 + 按日汇总 + 权益曲线（页面/顶栏卡直接读）。"""
    trades = st.get('trades') or []
    closes = [t for t in trades if t.get('action') == 'close']
    opens = [t for t in trades if t.get('action') == 'open']
    wins = [t for t in closes if float(t.get('pnl') or 0) > 0]
    losses = [t for t in closes if float(t.get('pnl') or 0) <= 0]
    gw = sum(float(t['pnl']) for t in wins)
    gl = abs(sum(float(t['pnl']) for t in losses))
    fees = sum(float(t.get('notional') or 0) * FEE * 2 for t in closes) \
        + sum(float(t.get('notional') or 0) * FEE for t in opens)
    start = float(st.get('start_equity') or margin_bal)
    realized = round(sum(float(t.get('pnl') or 0) for t in closes), 4)
    days = {}
    for t in closes:
        d = (t.get('ts') or '')[:10]
        v = days.setdefault(d, {'date': d, 'pnl': 0.0, 'trades': 0, 'wins': 0})
        v['pnl'] = round(v['pnl'] + float(t.get('pnl') or 0), 4)
        v['trades'] += 1
        v['wins'] += 1 if float(t.get('pnl') or 0) > 0 else 0
    day_rows = sorted(days.values(), key=lambda x: x['date'], reverse=True)
    return {'generatedAt': dt.datetime.now().isoformat(timespec='seconds'),
            'mode': '实盘 · 真实下单 · 主网 USD-M',
            'account': {'start_equity': round(start, 4), 'equity': round(margin_bal, 4),
                        'wallet': round(wallet, 4), 'realized': realized,
                        'returnPct': round((margin_bal / start - 1) * 100, 2) if start else 0,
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
            'positions': positions or [],
            'trades': trades[::-1],
            'equity_curve': st.get('equity_curve', [])[-120:]}


def write_ledger(st, margin_bal, wallet, positions=None):
    d = ledger_payload(st, margin_bal, wallet, positions)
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


def reconcile(ex, st):
    """交易所 ← → 本地。服务器止损打掉的仓位在这里补记；池外持仓只警告不动。"""
    live = ex_positions(ex)
    changed = []
    for sym, p in list(st['positions'].items()):
        if sym not in live:
            px = float(p.get('last_px') or p.get('entry') or 0)
            sign = 1 if p['side'] == 'long' else -1
            gross = (px / p['entry'] - 1) * sign * p['notional'] if p.get('entry') else 0.0
            net = gross - p['notional'] * FEE * 2
            record_trade(st, ts=dt.datetime.now().isoformat(timespec='seconds'), sym=sym,
                         cn=NAME.get(sym, sym), action='close', side=p['side'],
                         entry=p.get('entry'), price=px, notional=p.get('notional'),
                         pnl=round(net, 4), reason='交易所侧平仓（服务器止损/外部）',
                         session=p.get('session', ''))
            st.setdefault('realized', 0.0)
            st['realized'] += net
            st['positions'].pop(sym, None)
            changed.append('平 %s %s' % (sym, p['side']))
            continue
        # 交易所数量/均价为准（可能有部分成交或手动加减仓）
        p['qty'] = live[sym]['qty']
        if live[sym]['entry']:
            p['entry'] = live[sym]['entry']
        p['notional'] = round(live[sym]['notional'] or p.get('notional') or 0, 4)
    for sym, p in live.items():
        if sym in st['positions']:
            continue
        if sym not in NAME:
            continue          # 池外持仓不接管，只在 preflight 里提醒
        st['positions'][sym] = {'side': p['side'], 'entry': p['entry'], 'qty': p['qty'],
                                'notional': round(p['notional'], 4), 'peak': 0.0,
                                'opened': dt.datetime.now().isoformat(timespec='seconds'),
                                'session': P.session_label()[1], 'desc': '外部持仓（已接管）',
                                'external': True}
        changed.append('接管 %s %s %.6g' % (sym, p['side'], p['qty']))
    if changed:
        log('对账：' + '；'.join(changed))
    return live


# ------------------------------------------------------------------ 下单
def market_order(ex, sym, side, qty, reduce=False):
    o = ex.create_order(CSYM[sym], 'market', 'buy' if side == 'long' else 'sell', qty,
                        None, {'reduceOnly': bool(reduce)})
    return ex.fetch_order(o['id'], CSYM[sym]) if o.get('id') else o


def place_stop(ex, st, sym, side, qty, entry):
    raw = entry * (1 - SL_PCT) if side == 'long' else entry * (1 + SL_PCT)
    trigger = float(ex.price_to_precision(CSYM[sym], raw))
    qstr = ex.amount_to_precision(CSYM[sym], qty)
    try:
        algo_tools.cancel_all_algo(CSYM[sym])
    except Exception:
        pass
    try:
        r = algo_tools.place_stop_market(CSYM[sym], 'sell' if side == 'long' else 'buy',
                                         qstr, trigger)
        st['positions'][sym]['stop'] = trigger
        st['positions'][sym]['algoId'] = r.get('algoId')
        log('挂止损 %s %s @%s (%.0f%%) algoId=%s' % (sym, side, trigger, SL_PCT * 100, r.get('algoId')))
        return True
    except Exception as e:
        log('！挂止损失败 %s: %s' % (sym, str(e)[:140]))
        st['positions'][sym]['stop'] = None
        return False


def open_position(ex, st, sym, side, notional, reason):
    mkt = ex.market(CSYM[sym])
    if not mkt.get('active', True):
        log('跳过 %s：合约未开放交易' % sym)
        return False
    try:
        ex.set_leverage(int(LEV), CSYM[sym])
    except Exception as e:
        log('跳过 %s：设 %gx 杠杆失败 %s' % (sym, LEV, str(e)[:100]))
        return False
    px = float(ex.fetch_ticker(CSYM[sym])['last'])
    qty = float(ex.amount_to_precision(CSYM[sym], notional / px))
    if qty * px < MIN_NOTIONAL:
        log('跳过 %s：数量取整后名义 %.2fU < %.0fU' % (sym, qty * px, MIN_NOTIONAL))
        return False
    o = market_order(ex, sym, side, qty)
    filled = float(o.get('filled') or qty)
    avg = float(o.get('average') or px)
    fee = float((o.get('fee') or {}).get('cost') or 0) or filled * avg * 0.0004
    st['positions'][sym] = {'side': side, 'entry': avg, 'qty': filled,
                            'notional': round(filled * avg, 4), 'peak': 0.0,
                            'opened': dt.datetime.now().isoformat(timespec='seconds'),
                            'session': P.session_label()[1], 'desc': reason,
                            'entry_fee': round(fee, 6), 'last_px': avg, 'logged': True}
    ok = place_stop(ex, st, sym, side, filled, avg)
    record_trade(st, ts=dt.datetime.now().isoformat(timespec='seconds'), sym=sym,
                 cn=NAME.get(sym, sym), action='open', side=side, entry=avg, price=avg,
                 notional=round(filled * avg, 4), pnl=0, reason=reason,
                 session=st['positions'][sym]['session'])
    log('开%s %s %.6g @%.4f 名义 %.2fU %s%s'
        % ('多' if side == 'long' else '空', sym, filled, avg, filled * avg,
           reason, '' if ok else ' ⚠仅本地止损'))
    return True


def close_position(ex, st, sym, px, why):
    p = st['positions'].get(sym)
    if not p:
        return
    try:
        algo_tools.cancel_all_algo(CSYM[sym])
    except Exception:
        pass
    qty = float(p['qty'])
    o = market_order(ex, sym, 'short' if p['side'] == 'long' else 'long', qty, reduce=True)
    fill = float(o.get('average') or px)
    gross = (fill / p['entry'] - 1) * (1 if p['side'] == 'long' else -1) * p['notional']
    fee = p['notional'] * FEE * 2 + float(p.get('entry_fee') or 0)
    net = gross - fee
    st.setdefault('realized', 0.0)
    st['realized'] += net
    record_trade(st, ts=dt.datetime.now().isoformat(timespec='seconds'), sym=sym,
                 cn=NAME.get(sym, sym), action='close', side=p['side'], entry=p['entry'],
                 price=fill, notional=p['notional'], pnl=round(net, 4), reason=why,
                 session=p.get('session', ''))
    st['positions'].pop(sym, None)
    log('平%s %s @%.4f 盈亏 %+.2fU ｜%s' % (p['side'] == 'long' and '多' or '空', sym, fill, net, why))


# ------------------------------------------------------------------ 主循环
def run_once(ex, st):
    live = reconcile(ex, st)
    # 启动/断线恢复：本地有仓但没挂上服务器止损的，立刻补挂（幂等）
    for sym, p in list(st['positions'].items()):
        if not p.get('logged'):
            record_trade(st, ts=p.get('opened') or dt.datetime.now().isoformat(timespec='seconds'),
                         sym=sym, cn=NAME.get(sym, sym), action='open', side=p['side'],
                         entry=p.get('entry'), price=p.get('entry'), notional=p.get('notional'),
                         pnl=0, reason=p.get('desc') or '接管/补记', session=p.get('session', ''))
            p['logged'] = True
        if p.get('algoId') and p.get('stop'):
            continue
        try:
            place_stop(ex, st, sym, p['side'], float(p['qty']), float(p['entry']))
        except Exception as e:
            log('！补挂止损失败 %s: %s' % (sym, str(e)[:120]))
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
    price, sigs, chg = {}, {}, {}
    for s in SYMS:
        b = bars.get(s)
        if not b or len(b) < 3:
            continue
        price[s] = b[-1]['c']
        ref = b[-25]['c'] if len(b) >= 25 else b[0]['c']
        chg[s] = (b[-1]['c'] / ref - 1) * 100 if ref else 0.0
        sigs[s] = P.calc_signal([x['c'] for x in b])

    acct = ex.fapiPrivateV2GetAccount()
    wallet = float(acct.get('totalWalletBalance') or 0)
    margin_bal = float(acct.get('totalMarginBalance') or wallet)
    st.setdefault('start_equity', round(margin_bal, 4))

    # 1) 离场：先看服务器止损是否已成交（对账已处理），再判本地规则
    for sym, p in list(st['positions'].items()):
        px = price.get(sym)
        if not px:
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
        else:
            s = sigs.get(sym, ('flat', 0, ''))[0]
            if p.get('external'):
                continue
            mom = sigs.get(sym, ('flat', 0, ''))[1]
            if (s == 'flat' and abs(mom) < P.EXIT_TH) or (s != 'flat' and s != p['side']):
                reason = '信号反转/动量归零'
        if reason:
            try:
                close_position(ex, st, sym, px, reason)
            except Exception as e:
                log('！平仓失败 %s: %s' % (sym, str(e)[:140]))

    # 2) 日亏刹车 + 开仓
    today = dt.datetime.now().strftime('%Y-%m-%d')
    day = st.setdefault('day', {})
    if day.get('date') != today:
        day = st['day'] = {'date': today, 'open_equity': round(margin_bal, 4)}
    day_ret = (margin_bal / float(day['open_equity'] or margin_bal) - 1) if day.get('open_equity') else 0.0
    if day_ret <= -DAY_STOP:
        log('日亏刹车：今日 %+.2f%% ≤ -%.0f%%，本轮只离场不开仓' % (day_ret * 100, DAY_STOP * 100))
    else:
        notional = margin_bal * LEV * RISK / max(MAX_POS, 1)
        slots = max(0, MAX_POS - len(st['positions']))
        cands = [s for s in SYMS if s in sigs and sigs[s][0] != 'flat'
                 and s not in st['positions'] and s not in live]
        cands.sort(key=lambda s: abs(sigs[s][1]), reverse=True)
        now = time.time()
        for sym in cands[:slots]:
            last = float((st.get('last_exit') or {}).get(sym) or 0)
            if last and now - last < OPEN_COOLDOWN_MIN * 60:
                continue
            try:
                open_position(ex, st, sym, sigs[sym][0], notional, sigs[sym][2])
            except Exception as e:
                log('！开仓失败 %s: %s' % (sym, str(e)[:140]))
            time.sleep(0.4)

    # 3) 权益与输出
    equity = margin_bal
    ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    curve = [x for x in st['equity_curve'] if x.get('date') == today]
    others = [x for x in st['equity_curve'] if x.get('date') != today]
    day_open = curve[0]['equity'] if curve else None
    pts = ([curve[0], {'date': today, 'ts': ts, 'equity': round(equity, 4)}]
           if day_open is not None else [{'date': today, 'ts': ts, 'equity': round(equity, 4)}])
    st['equity_curve'] = (others + pts)[-40:]
    day_ret_out = (equity / day_open - 1) * 100 if day_open else 0.0

    positions = []
    for sym, p in st['positions'].items():
        px = price.get(sym, p.get('last_px') or p['entry'])
        sign = 1 if p['side'] == 'long' else -1
        positions.append({'sym': sym, 'cn': NAME.get(sym, sym), 'group': GROUP.get(sym, ''),
                          'side': p['side'], 'entry': p['entry'], 'price': px,
                          'notional': p.get('notional'), 'lev': LEV,
                          'pnl': round((px / p['entry'] - 1) * sign * (p.get('notional') or 0), 4),
                          'pnl_pct': round((px / p['entry'] - 1) * sign * 100, 2),
                          'dayChange': round(chg[sym], 2) if sym in chg else None,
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
    out = {'generatedAt': ts, 'session': P.session_label()[0], 'session_key': P.session_label()[1],
           'mode': '实盘 · 真实下单 · 主网 USD-M', 'live': True,
           'note': '真实资金：%d 仓 × 单笔 %.2fU 名义，5x，服务器端 reduceOnly 止损 %.0f%%。'
                   % (MAX_POS, margin_bal * LEV * RISK / max(MAX_POS, 1), SL_PCT * 100),
           'account': {'start_cash': round(float((st.get('day') or {}).get('open_equity') or margin_bal), 2),
                       'equity': round(equity, 4), 'wallet': round(wallet, 4),
                       'realized': round(st.get('realized', 0.0), 4),
                       'today_ret': round(day_ret_out, 2), 'lev': LEV, 'risk': RISK,
                       'max_pos': MAX_POS, 'sl_pct': SL_PCT, 'tp_pct': TP_PCT,
                       'mom_n': P.MOM_N, 'mom_th': P.MOM_TH, 'tf': P.TIMEFRAME,
                       'positions': len(st['positions'])},
           'positions': positions, 'contracts': rows,
           'star50_proxy': {'label': '科创50代理 · 中国科技等权篮子', 'chg': None, 'mom': None,
                            'note': '仅方向参考，不单独下单'},
           'trades': st['trades'][-40:][::-1], 'equity_curve': st['equity_curve'][-40:],
           'errors': errs}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    save_state(st)
    write_ledger(st, margin_bal, wallet, positions)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--loop', action='store_true')
    ap.add_argument('--interval', type=int, default=900)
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
    log('实盘启动：%d 仓 × %.2fU 名义 / 5x / 止损 %.0f%%' %
        (MAX_POS, snap['perSlotNotional'], SL_PCT * 100))
    if not a.loop:
        o = run_once(ex, st)
        print('净值 %.2fU 持仓 %d' % (o['account']['equity'], o['account']['positions']))
        return 0
    while True:
        try:
            o = run_once(ex, st)
            log('[progress] 净值 %.2fU 今日 %+.2f%% 持仓 %d'
                % (o['account']['equity'], o['account']['today_ret'], o['account']['positions']))
        except Exception as e:
            log('本轮失败: %s' % str(e)[:200])
        time.sleep(a.interval)


if __name__ == '__main__':
    sys.exit(main())
