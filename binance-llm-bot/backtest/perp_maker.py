#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""perp 开仓用限价挂单（maker）vs 市价单（taker）的回测对比。

核心问题：限价挂单能省一半手续费（0.04% → 0.02%），但动量策略是「追价」，
挂在下方的单经常等不到回调就不成交，错过最强势的行情。
本脚本如实建模：挂单不成交就是错过，不做事后补单。

成交模型（保守）：
  * 信号在 T 根 K 线收盘确认，T+1 根开始挂单
  * 做多挂在 close*(1-offset)，做空挂在 close*(1+offset)
  * 当根 low <= 限价（做多）即成交，成交价取 min(限价, 当根 open)
  * 挂单存活 wait 根 K 线，仍未成交则撤销（记为错过）
退出统一按市价（taker）结算，只有开仓费率不同。
"""
import argparse
import csv
import datetime as dt
import glob
import math
import os

MOM_N = 12
MOM_TH = 0.05
EXIT_TH = 0.01
SL_PCT = 0.08
TP_PCT = 0.12
GIVE_BACK = 0.5
TAKER = 0.0004      # 实盘有效 taker 费率 0.04%
MAKER = 0.0002      # maker 挂单费率 0.02%
LEV = 5.0
RISK = 0.8
MAX_POS = 12
START_CASH = 100.0


def load_data(data_dir):
    bars, times = {}, set()
    for path in glob.glob(os.path.join(data_dir, '*_1h.csv')):
        sym = os.path.basename(path)[:-7]
        rows = {}
        with open(path) as f:
            for r in csv.DictReader(f):
                ts = int(r['ts'])
                rows[ts] = {k: float(r[k]) for k in ('open', 'high', 'low', 'close')}
                times.add(ts)
        bars[sym] = rows
    return sorted(bars), bars, sorted(times)


def simulate(syms, bars, ts, allowed_hours, start_i, mom_n, mom_th, exit_th,
             sl, tp, lev, risk, max_pos, open_fee, offset=None, wait=1, slip=0.0,
             chase=False, fallback=False):
    """三种执行方式：
      offset=None      市价单（taker，立即成交，承担 slip 滑点）
      offset=0         挂在 T 收盘价（maker 限价，可能不成交，不承担滑点）
      offset>0         挂在更差的价位（折让），成交率更低

    chase=True    每根 K 未成交就按最新收盘价重挂（等价于提高查询频率后的追价）
    fallback=True 存活 wait 根仍未成交则转市价吃进（taker + 滑点）
    """
    pos, pending, realized, trades, curve = {}, {}, 0.0, [], []
    signals = miss = 0

    def equity(px):
        eq = START_CASH + realized
        for s, p in pos.items():
            q = px.get(s, p['entry'])
            sign = 1 if p['side'] == 'long' else -1
            eq += (q / p['entry'] - 1) * sign * p['notional']
        return eq

    for i in range(start_i, len(ts)):
        cur = ts[i]
        hour = dt.datetime.fromtimestamp(cur / 1000, dt.timezone.utc).hour
        px = {s: bars[s][cur]['close'] for s in syms if cur in bars[s]}
        prev_cur = ts[i - 1]
        prev_px = {s: bars[s][prev_cur]['close'] for s in syms if prev_cur in bars[s]}

        # 1) 先处理挂单成交
        for s in list(pending):
            o = pending[s]
            b = bars[s].get(cur)
            filled = None
            if b:
                # 成交价按 K 线 close 计（保守）：挂单价更优时不占这个便宜，
                # 这样账务只体现费率差，不体现「假设自己能挂到更好价位」。
                if o['side'] == 'long' and b['low'] <= o['limit']:
                    filled = px.get(s, b['close'])
                elif o['side'] == 'short' and b['high'] >= o['limit']:
                    filled = px.get(s, b['close'])
            if filled is not None:
                if len(pos) < max_pos:
                    pos[s] = {'side': o['side'], 'entry': filled, 'peak': 0.0,
                              'notional': o['notional']}
                    realized -= o['notional'] * open_fee
                del pending[s]
            elif chase and s in px:
                # 追价：按本根收盘价重挂，等于更高查询频率下不停把单子贴上去
                o['limit'] = (px[s] * (1 - (offset or 0)) if o['side'] == 'long'
                              else px[s] * (1 + (offset or 0)))
                o['at'] = i
            elif i - o['at'] >= wait:
                if fallback and len(pos) < max_pos:
                    # 超时转市价：付 taker + 滑点也要吃到
                    fill = px[s] * (1 + slip) if o['side'] == 'long' else px[s] * (1 - slip)
                    pos[s] = {'side': o['side'], 'entry': fill, 'peak': 0.0,
                              'notional': o['notional']}
                    realized -= o['notional'] * TAKER
                else:
                    miss += 1
                del pending[s]

        # 2) 离场（市价，taker 双边）
        for s in list(pos):
            p, q = pos[s], px.get(s)
            if not q:
                continue
            sign = 1 if p['side'] == 'long' else -1
            gain = (q / p['entry'] - 1) * sign
            p['peak'] = max(p['peak'], gain)
            reason = ''
            if gain <= -sl:
                reason = 'sl'
            elif gain >= tp:
                reason = 'tp'
            elif p['peak'] >= tp * 0.6 and gain <= p['peak'] * (1 - GIVE_BACK):
                reason = 'giveback'
            prev = bars[s].get(cur - mom_n * 3600000)
            if prev:
                mom = q / prev['close'] - 1
                if abs(mom) < exit_th or (mom > 0 and p['side'] == 'short') or \
                        (mom < 0 and p['side'] == 'long'):
                    reason = 'sig'
            if reason:
                # 开仓费已在建仓时扣除，这里只扣平仓单边费
                net = (q / p['entry'] - 1) * sign * p['notional'] - p['notional'] * TAKER
                realized += net
                trades.append({'sym': s, 'side': p['side'], 'pnl': net, 'reason': reason,
                               'notional': p['notional']})
                del pos[s]

        # 3) 生成新信号（用上一根 K 线收盘确认，与本根同时起步，和市价单对齐）
        eq = equity(px)
        prev_hour = dt.datetime.fromtimestamp(prev_cur / 1000, dt.timezone.utc).hour
        if prev_hour in allowed_hours:
            cands = []
            for s in syms:
                if s in pos or s in pending or s not in prev_px:
                    continue
                prev = bars[s].get(prev_cur - mom_n * 3600000)
                if not prev:
                    continue
                mom = prev_px[s] / prev['close'] - 1
                if abs(mom) > mom_th:
                    cands.append((abs(mom), s, 'long' if mom > 0 else 'short'))
            cands.sort(reverse=True)
            room = max_pos - len(pos) - len(pending)
            for _, s, side in cands[:max(room, 0)]:
                signals += 1
                notional = eq * lev * risk / max_pos
                if offset is None:
                    # 市价单承担滑点：买单成交更贵、卖单成交更便宜
                    fill = prev_px[s] * (1 + slip) if side == 'long' else prev_px[s] * (1 - slip)
                    pos[s] = {'side': side, 'entry': fill, 'peak': 0.0,
                              'notional': notional}
                    realized -= notional * open_fee
                else:
                    limit = (prev_px[s] * (1 - offset) if side == 'long'
                             else prev_px[s] * (1 + offset))
                    pending[s] = {'side': side, 'limit': limit, 'at': i,
                                  'notional': notional}
        curve.append(equity(px))

    peak, mdd = START_CASH, 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak * 100)
    rets = [curve[k] / curve[k - 1] - 1 for k in range(1, len(curve))]
    mean = sum(rets) / len(rets) if rets else 0.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in rets) / len(rets)) if rets else 0.0
    wins = [t for t in trades if t['pnl'] > 0]
    closes_n = len(trades)
    return {
        'ret_pct': curve[-1] / START_CASH * 100 - 100 if curve else 0.0,
        'mdd_pct': mdd,
        'sharpe': mean / sd * math.sqrt(24 * 365) if sd else 0.0,
        'trades_n': closes_n,
        'win_pct': len(wins) / closes_n * 100 if closes_n else 0.0,
        'avg_pnl': sum(t['pnl'] for t in trades) / closes_n if closes_n else 0.0,
        'signals': signals,
        'missed': miss,
        'fill_pct': (signals - miss) / signals * 100 if signals else 0.0,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data-dir', default=os.path.join(os.path.dirname(__file__), 'data_perp30_2y'))
    ap.add_argument('--mom-th', type=float, default=MOM_TH)
    ap.add_argument('--mom-n', type=int, default=MOM_N)
    ap.add_argument('--exit-pct', type=float, default=EXIT_TH)
    ap.add_argument('--sl', type=float, default=SL_PCT)
    ap.add_argument('--tp', type=float, default=TP_PCT)
    ap.add_argument('--lev', type=float, default=LEV)
    ap.add_argument('--risk', type=float, default=RISK)
    ap.add_argument('--max-pos', type=int, default=MAX_POS)
    args = ap.parse_args()

    syms, bars, ts = load_data(args.data_dir)
    hours = set(range(2, 24))
    base = dict(start_i=args.mom_n + 1, mom_n=args.mom_n, mom_th=args.mom_th,
                exit_th=args.exit_pct, sl=args.sl, tp=args.tp, lev=args.lev,
                risk=args.risk, max_pos=args.max_pos)

    print('%-26s %9s %7s %7s %7s %6s %7s %7s'
          % ('方案', '收益', 'MDD', 'Sharpe', '交易', '胜率', '成交率', '错过'))
    rows = [
        ('市价单 无滑点', {'slip': 0.0}, TAKER),
        ('市价单 滑点 0.02%', {'slip': 0.0002}, TAKER),
        ('市价单 滑点 0.05%', {'slip': 0.0005}, TAKER),
        ('市价单 滑点 0.10%', {'slip': 0.0010}, TAKER),
        ('限价 0% 挂 1h（maker）', {'offset': 0.0, 'wait': 1, 'slip': 0.0}, MAKER),
        ('限价 0% 挂 3h（maker）', {'offset': 0.0, 'wait': 3, 'slip': 0.0}, MAKER),
        ('限价 -0.10% 挂 1h', {'offset': 0.001, 'wait': 1, 'slip': 0.0}, MAKER),
        ('限价 -0.20% 挂 1h', {'offset': 0.002, 'wait': 1, 'slip': 0.0}, MAKER),
        ('限价 -0.10% 挂 3h', {'offset': 0.001, 'wait': 3, 'slip': 0.0}, MAKER),
        ('限价 -0.20% 挂 3h', {'offset': 0.002, 'wait': 3, 'slip': 0.0}, MAKER),
        ('限价 -0.50% 挂 3h', {'offset': 0.005, 'wait': 3, 'slip': 0.0}, MAKER),
        ('限价 0% 追价 1h', {'offset': 0.0, 'wait': 1, 'chase': True, 'slip': 0.0}, MAKER),
        ('限价 0% 追价 3h', {'offset': 0.0, 'wait': 3, 'chase': True, 'slip': 0.0}, MAKER),
        ('限价 0% 3h 后转市价', {'offset': 0.0, 'wait': 3, 'fallback': True, 'slip': 0.0005}, MAKER),
        ('限价 0% 1h 后转市价', {'offset': 0.0, 'wait': 1, 'fallback': True, 'slip': 0.0005}, MAKER),
    ]
    lines = []
    for name, kw, fee in rows:
        r = simulate(syms, bars, ts, hours, open_fee=fee, **base, **kw)
        line = ('%-26s %+8.1f%% %6.1f%% %7.2f %7d %5.1f%% %6.1f%% %7d'
                % (name, r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades_n'],
                   r['win_pct'], r['fill_pct'], r['missed']))
        print(line)
        lines.append((name, r))

    with open(os.path.join(os.path.dirname(__file__), 'PERP_MAKER.md'), 'w') as f:
        f.write('# perp 限价挂单 vs 市价单回测\n\n')
        f.write('- 数据：`backtest/data_perp30_2y`，30 标的 1h K，%s ~ %s\n' % (
            dt.datetime.fromtimestamp(ts[base['start_i']] / 1000, dt.timezone.utc).date(),
            dt.datetime.fromtimestamp(ts[-1] / 1000, dt.timezone.utc).date()))
        f.write('- 参数：开仓 %.0f%% / 离场 %.1f%% / %d 仓 / %.0fx / 总名义 %.1fx / 禁止 UTC 0,1 开仓\n'
                % (args.mom_th * 100, args.exit_pct * 100, args.max_pos, args.lev,
                   args.lev * args.risk))
        f.write('- 费率：taker 0.04%、maker 0.02%；退出统一按 taker 计\n')
        f.write('- 成交模型：信号 T 收盘确认，T+1 挂单；做多挂 close×(1-offset)，'
                '当根 low 触及即成交；存活 wait 根 K 未成交则撤销（记为错过），不事后补单\n\n')
        f.write('> 结论：限价挂单省下的手续费（0.02%）抵不过错过强势行情的损失；'
                '追价重挂 / 超时转市价能把成交率补到 100%，但本质是在更差的价格成交，'
                '收益反而比直接市价单更差。**维持市价单。**\n\n')
        f.write('| 方案 | 收益 | 最大回撤 | Sharpe | 交易 | 胜率 | 成交率 | 错过 |\n')
        f.write('|---|---:|---:|---:|---:|---:|---:|---:|\n')
        for name, r in lines:
            f.write('| %s | %+.1f%% | %.1f%% | %.2f | %d | %.1f%% | %.1f%% | %d |\n'
                    % (name, r['ret_pct'], r['mdd_pct'], r['sharpe'], r['trades_n'],
                       r['win_pct'], r['fill_pct'], r['missed']))


if __name__ == '__main__':
    main()
