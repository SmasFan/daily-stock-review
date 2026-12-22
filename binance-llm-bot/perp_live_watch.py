#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全天候双向盘 · 实盘心跳自愈监控。

每 3 分钟由 LaunchAgent 调起一次：
  * 实盘进程（perp_live.py --loop）不存在 → 交给 launchd KeepAlive 拉起
  * 进程在，但账本 data/binance_perp_live.json 或状态 state_perp_live.json
    超过 STALE_MIN（默认 26 分钟，正常 15 分钟一轮 + 余量）没更新 → 判定心跳停了，
    kill 实盘进程让 launchd 重建交易所 session（15s 后重连）
  * 每次只能动作一次，10 分钟冷却 + restart_streak，避免代理整体故障时重启风暴

用法：
  python3 perp_live_watch.py            # 检查一次，异常才动作
  python3 perp_live_watch.py --dry      # 只诊断，不重启
  python3 perp_live_watch.py --status   # 打印诊断并退出
"""
import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
STATE = os.environ.get('PERP_LIVE_STATE', os.path.join(BASE, 'state_perp_live.json'))
LEDGER = os.environ.get('PERP_LIVE_LEDGER', os.path.join(ROOT, 'data', 'binance_perp_live.json'))
WATCH_STATE = os.environ.get('PERP_LIVE_WATCH_STATE', os.path.join(BASE, '.perp_live_watch_state.json'))
EVENT_LOG = os.environ.get('PERP_LIVE_WATCH_LOG', os.path.join(BASE, 'perp_live_watch.log'))

STALE_MIN = float(os.environ.get('PERP_LIVE_STALE_MIN', '26'))
COOLDOWN_MIN = float(os.environ.get('PERP_LIVE_WATCH_COOLDOWN', '10'))
MAX_RESTARTS_HOUR = int(os.environ.get('PERP_LIVE_WATCH_MAX_PER_HOUR', '3'))


def log(msg):
    line = f'{dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")} {msg}'
    print(line)
    try:
        with open(EVENT_LOG, 'a') as f:
            f.write(line + '\n')
    except OSError:
        pass


def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


def save_json(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def process_pids():
    """返回正在跑的 perp_live.py --loop 进程 PID（排除本监控脚本自己）。"""
    try:
        r = subprocess.run(['pgrep', '-f', 'perp_live.py --loop'],
                           capture_output=True, text=True)
        pids = [int(p) for p in r.stdout.split() if p.isdigit()]
    except Exception:
        pids = []
    return [p for p in pids if p != os.getpid()]


def file_age_min(path):
    try:
        return max(0.0, (time.time() - os.path.getmtime(path)) / 60.0)
    except OSError:
        return None


def diagnose(now_ts=None):
    """返回 {alive, ledger_age, state_age, dead, reason}。不执行任何动作。"""
    now_ts = time.time() if now_ts is None else now_ts
    pids = process_pids()
    ledger_age = file_age_min(LEDGER)
    state_age = file_age_min(STATE)
    # 账本由每轮 run_once 末尾写入；状态由 save_state 同步写。
    ages = [a for a in (ledger_age, state_age) if a is not None]
    oldest = max(ages) if ages else None
    if not pids:
        return {'alive': False, 'pids': [], 'ledger_age': ledger_age,
                'state_age': state_age, 'dead': False,
                'reason': '进程未运行（交给 launchd KeepAlive）'}
    dead = oldest is not None and oldest > STALE_MIN
    if dead:
        reason = f'账本/状态 {oldest:.0f} 分钟未更新（阈值 {STALE_MIN:.0f} 分钟）'
    else:
        reason = '正常'
    return {'alive': True, 'pids': pids, 'ledger_age': ledger_age,
            'state_age': state_age, 'dead': dead, 'reason': reason}


def hourly_restarts(wst, now_ts):
    cutoff = now_ts - 3600
    hist = [t for t in (wst.get('restarts') or []) if isinstance(t, (int, float)) and t >= cutoff]
    return hist


def restart_process(pids, dry=False):
    if dry:
        log(f'[dry] 将重启 perp_live 进程 {pids}')
        return False
    own = os.getpgrp()
    for pid in pids:
        try:
            if os.getpgid(pid) == own:
                log(f'  跳过同进程组 PID {pid}（避免误杀监控自身）')
                continue
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        try:
            os.kill(pid, signal.SIGTERM)
            log(f'  已 kill perp_live PID {pid}（launchd 将自动重建连接）')
        except ProcessLookupError:
            pass
        except Exception as e:
            log(f'  kill {pid} 失败: {e}')
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--status', action='store_true')
    args = ap.parse_args()

    now_ts = time.time()
    info = diagnose(now_ts)
    wst = load_json(WATCH_STATE)
    last_action = wst.get('last_action_ts') or 0
    cooling = (now_ts - last_action) < COOLDOWN_MIN * 60 if last_action else False
    hist = hourly_restarts(wst, now_ts)

    print(f'[诊断] 进程={"运行 " + ",".join(map(str, info["pids"])) if info["alive"] else "未运行"} '
          f'账本={info["ledger_age"] if info["ledger_age"] is None else round(info["ledger_age"], 1)}min前 '
          f'状态={info["state_age"] if info["state_age"] is None else round(info["state_age"], 1)}min前 '
          f'判定={"心跳停止" if info["dead"] else "正常"}')
    if args.status:
        return 0
    if not info['alive']:
        print('  交给 launchd KeepAlive 拉起；本脚本不重复启动')
        return 0
    if not info['dead']:
        if wst.get('restart_streak'):
            wst['restart_streak'] = 0
            save_json(WATCH_STATE, wst)
        return 0
    if cooling:
        log(f'[跳过] 距上次恢复不足 {COOLDOWN_MIN:.0f} 分钟，避免重启风暴')
        return 0
    if len(hist) >= MAX_RESTARTS_HOUR:
        log(f'[跳过] 最近 1 小时已重启 {len(hist)} 次，达到上限；请检查代理/网络')
        return 0
    if args.dry:
        log(f'[dry] 检测到心跳停止：{info["reason"]}')
        return 0

    log(f'[恢复] 检测到心跳停止：{info["reason"]}')
    restart_process(info['pids'])
    hist.append(now_ts)
    wst.update({
        'last_action_ts': now_ts,
        'last_action': dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'restarts': hist,
        'restart_streak': int(wst.get('restart_streak') or 0) + 1,
        'last_reason': info['reason'],
    })
    save_json(WATCH_STATE, wst)
    log('[完成] 已触发重启，等待 launchd 拉起')
    return 0


if __name__ == '__main__':
    sys.exit(main())
