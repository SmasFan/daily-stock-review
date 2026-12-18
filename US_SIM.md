# 美股模拟盘已归档并合并至币安统一页

> 2026-12-18 起，原 100 美元美股碎股模拟盘不再作为独立页面/账户运行。
> 入口、策略说明与美股方向的模拟交易统一收敛到 [binance.html](binance.html) 的「策略说明」标签；
> 打开 `us-sim.html` 会自动跳转到该页面。

## 归档内容

- 原页面：`us-sim.html`（仅跳转，不再渲染账户）
- 原后端：`usim/`、`scripts/us_sim.py`（保留代码作为归档，不再由 LaunchAgent 调度）
- 原任务：`com.smas.dsr.ussim` 已从 `scripts/mac/install_launchd.sh` 中移除
- 原策略说明：SPY > SMA50 过滤、45 日新高突破、RSI14 < 78、1.75×ATR 初始止损、2R 后 2.5×ATR 移动止损；完整文字已合并到币安统一页「策略说明」标签

## 当前美股模拟在哪里看

打开 [binance.html](binance.html)，可看到：

- 竞技场：6 策略纸面模拟（含 TradFi 美股永续）
- 全天候双向盘：主网公开行情 + 虚拟记账
- 15m 短线观察：MACD + KDJ + AI 代理过滤，独立 PAPER 账户
- 策略说明：原美股模拟盘策略归档与当前币安策略全览

所有账户均为 PAPER 模拟，不连接券商、不使用真实资金。
