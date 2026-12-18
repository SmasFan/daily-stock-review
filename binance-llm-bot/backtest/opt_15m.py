#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""15m 保留策略参数优化（MACD+KDJ+AI代理，23 标的，两窗口验证）。"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from backtest_15m_ai import simulate, ALL23, US8

WINDOWS = [('全期 2026-07-16起', ALL23, '2026-07-16'), ('近3月 2026-09-18起', ALL23, '2026-09-18')]
base = dict(mode='align', sl=0.015, tp=0.03, ai_th=0.875, ai_exit=0, cooldown_bars=96, exit_on_signal=False)
variants = [
    ('baseline SL1.5 TP3 cd96 AI.875', {}),
    ('SL1.0 TP2.0', dict(sl=0.01, tp=0.02)),
    ('SL1.5 TP2.5', dict(tp=0.025)),
    ('SL1.5 TP4.0', dict(tp=0.04)),
    ('SL2.0 TP4.0', dict(sl=0.02, tp=0.04)),
    ('SL2.0 TP3.0', dict(sl=0.02)),
    ('cooldown 8h (32)', dict(cooldown_bars=32)),
    ('cooldown 48h (192)', dict(cooldown_bars=192)),
    ('AI 0.75', dict(ai_th=0.75)),
    ('AI 1.0', dict(ai_th=1.0)),
    ('AI 0.875 信号离场', dict(exit_on_signal=True)),
]
for wlabel, syms, start in WINDOWS:
    print('\n=== %s（23 标的）===' % wlabel)
    for lab, kw in variants:
        p = dict(base); p.update(kw)
        try:
            r = simulate(syms, start, **p)
            print('%-30s 收益%+7.1f%% MDD%5.1f%% Sh%5.2f 交易%4d 胜率%5.1f%% PF%4.2f | 样本外%+7.1f%% Sh%5.2f' % (
                lab, r['total'] * 100, r['mdd'] * 100, r['sharpe'], r['trades'], r['win_rate'],
                r['pf'], r['oos'] * 100, r['oos_sh']), flush=True)
        except Exception as e:
            print('ERR', lab, str(e)[:150], flush=True)
EOF_MARKER_NOT_USED = None
