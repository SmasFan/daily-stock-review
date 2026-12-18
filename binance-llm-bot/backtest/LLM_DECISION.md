# LLM 驱动决策回测（2026-12-18）

## 目标与架构

把“模型判断”真正接入选股和买卖决策，而不是用纯规则代理打分。

- **VPS**：只做固定 IP 出口（`sshd` + `tinyproxy`），不跑策略、不存 API Key、不调模型。
- **Mac**：跑所有行情获取、指标计算、模型调用、账本/回测、页面。
- **模型通道**：Mac 本机 Magpie OpenAI 兼容端点 `127.0.0.1:3425/v1`，路由到 CommandCode 组 `auto/*`。
- **数据**：VPS 返回的币安 TradFi 永续日线副本（回测时已拉回 Mac 本地 `binance-llm-bot/backtest/data_binance/`，该目录不入库）。

直连 `commandcode/deepseek-*` 会被 Cloudflare 403（错误 1010），通过 Magpie 的 `auto/*` 路由组可用。

## 模型分工

| 用途 / kind | 模型 | 理由 |
|---|---|---|
| `macro` 宏观长文本 | `auto/deepseek-v4.1-flash` | 长上下文、便宜、响应快 |
| `gate` / `bn_gate` 交易闸门 | `auto/glm-5.3-flash` | 短 JSON 决策快（实测约 2 秒） |
| `candidates` 选股/买卖 | `auto/deepseek-v4-pro` | 推理更强，回测收益最好 |
| `stock_news` 消息面 | `auto/glm-5.3-flash` | 低成本快速过滤 |
| `bn_review` 复盘 | `auto/deepseek-v4-pro` | 需要较强分析能力 |

## 回测方法

脚本：`binance-llm-bot/backtest/llm_decision_backtest.py`

- 窗口：2026-09-18 → 2026-12-17（最近 3 个月，23 只币安 TradFi 永续日线）
- 每 3 个交易日收盘后，把当前权益、当前组合、23 只标的的日线指标（1/5/20 日收益、20 日波动率、RSI14、MACD 柱、KDJ、相对 SMA20/50、ATR%）交给模型
- 模型输出下一交易日开盘的目标组合：最多 5 个标的，单标的名义 0.05~0.50，总 gross ≤ 2.0
- 执行：次日开盘调仓、按日收盘盯市；双边手续费各 0.04%
- 模型失败时保持原仓位（本次 30 次决策 0 失败）

## 结果

| 决策模型 | 收益 | 最大回撤 | 日 Sharpe | 平均 gross | 手续费 | 平均延迟 |
|---|---:|---:|---:|---:|---:|---:|
| **`auto/deepseek-v4-pro`** | **+24.5%** | 24.2% | 1.22 | 0.93x | 0.41U | 3.1s |
| `auto/glm-5.3-flash` | +7.9% | 8.2% | 1.13 | 0.60x | 0.34U | 4.8s |
| `auto/deepseek-v4.1-flash` | -10.2% | 18.7% | -1.43 | 0.60x | 0.18U | 2.7s |

同窗口规则策略参考：候选 A 日线动量 +24.5% / MDD 11.7% / Sharpe 1.73；候选 C RSI2 +20.3% / MDD 6.1% / Sharpe 2.09；15m 观察策略 +20.3% / MDD 16.9% / Sharpe 1.48；优化后的 S6 均衡 +17.8% / MDD 12.1% / Sharpe 1.40。

## 结论与限制

- 真正由模型做选股/买卖时，`auto/deepseek-v4-pro` 最优；但收益主要来自少数几段半导体/反向 ETF 行情，回撤高于候选 A/C。
- 3 个月、单次输出、23 只标的，仍属于短样本验证；不能当作未来收益保证。
- 当前 VPS 三个 PAPER 服务仍是规则执行，尚未把这套 LLM 目标组合接入实盘 PAPER 循环；如接入，应由 Mac 定时拉行情 → 调模型 → 记录目标组合与虚拟成交，VPS 仍只做中转。
- 所有测试均为 PAPER 模拟，不真实下单。

## 复现

```bash
cd /Users/smas/code/daily-stock-review
python3 binance-llm-bot/backtest/llm_decision_backtest.py --model auto/deepseek-v4-pro --every 3
```

输出保存在 `data/llm_bt_*.json`（不入库）。
