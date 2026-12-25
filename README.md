# 每日股票复盘工作台

A股每日复盘系统：技术分析、多因子选股推荐、板块轮动、网格均值回归回测。

> 本版本已基于股票分析项目（daily_stock_analysis）的分析逻辑全面重构：
> 趋势七档判断、百分制评分、五档信号、买卖点位、多因子选股；
> 回测策略移植自 dividend_grid_strategy 的「均衡偏低均值线 + 不对称网格」。

## 快速开始

```bash
# 一键全流程：拉取数据 -> 技术分析 -> 复盘 -> 推荐 -> 回测
python run_review.py

# 可选参数
python run_review.py --top 15          # 推荐输出前15
python run_review.py --no-backtest     # 跳过回测（更快）
python run_review.py --offline         # 仅用缓存数据
  python run_review.py --mode metals     # 仅生成有色金属期货页面

# 本地查看（LaunchAgent 常驻，端口 7584）
# 打开 http://localhost:7584/
```

## 自动化（GitHub Actions）

云端自动执行每日复盘/推荐并部署 GitHub Pages，无需本地定时任务：

- 周一至周五 **09:05**（北京）自动生成开盘推荐
- 周一至周五 **15:40**（北京）自动生成盘后复盘 + 网格回测 + 板块估值
- 也支持在 **Actions → Daily Stock Review → Run workflow** 手动触发

完整说明见 [docs/github-actions.md](docs/github-actions.md)。

## 本机 A 股调度与离线复跑

`bash scripts/mac/install_launchd.sh install-a-share` 安装盘前推荐、盘中更新、模拟盘巡检、收盘复盘、外部因子和本地健康检查。日历触发按 macOS 本机时区，交易时段判断使用北京时间。健康告警写入 `data/logs/a-share-health.log` 和 `data/auto_run.log`，可用 `bash scripts/mac/install_launchd.sh status` 查看任务及数据更新时间。

以下命令使用已有缓存，结果可写到临时目录。

```bash
python3 scripts/backtest_a_share_offline.py grid --start 2024-01-02 --end 2026-12-24 > /tmp/dsr-grid.json
python3 scripts/backtest_a_share_offline.py sim --start 2024-01-02 --end 2026-12-24 > /tmp/dsr-sim.json
python3 scripts/backtest_a_share_offline.py events --start 2024-01-02 --end 2026-12-24 \
  --billboard data/billboard_inst_history.json > /tmp/dsr-events.json
python3 strategy_compare.py --end 2026-12-24 --output /tmp/dsr-classic.json
python3 sim_pool_replay.py --no-fetch --end 2026-12-24 --output-dir /tmp/dsr-pool-replay
```

- 网格离线结果使用价格锚点，含窗口前预热持仓。估值和股息历史需要独立数据。
- 机构、资金流和股东事件在信号公开后首个可用开盘买入。持有 1 日表示隔夜至下一交易日收盘。资金流可传 `--flows`（代码映射到包含 `items` 的历史对象），股东事件可传 `--holders`（代码映射到公告行列表）。缺少公告日的季报样本会跳过。持有期重叠时按事件收益汇总。
- 两套模拟历史回放复用 2 万本金和账户基础配置。日线成交、静态标的池及指数代理均为近似，历史快照无法重建盘中逐笔成交、实时外部因子和模型决策。

## 页面入口（新版）

- [工作台首页](index.html) —— 四合一入口
- [每日复盘](review.html) —— 按板块分组、点击展开股票；信号一览、趋势评分、买卖点位、大盘温度计
- [每日推荐](recommend.html) —— 自选 TopN + 大盘 Top5 + 板块推荐（估值+动量）+ 网格策略操作提醒
- [持仓跟踪](holdings.html) —— 盘中实时跟踪 + 盘后复盘 + 网格策略操作提醒（配置见 holdings.json）
- [网格回测](backtest.html) —— 均衡偏低均值线 + 不对称网格回测
- [有色金属期货](metals.html) —— SHFE 主力连续合约（铜/铝/锌/铅/镍/锡）行情、走势与技术因子，点击展开各品种
- [产业跟踪](industry.html) —— 染料·中间体涨价周期 与 钻石·超硬材料（AI 芯片金刚石散热）：产业逻辑、价格/催化跟踪表、证伪信号、成分股全览与个股弹卡
- [币安 · 竞技场 & 全天候盘](binance.html) —— 币安统一入口：竞技场 / 全天候双向盘 / 15m 短线观察 / 策略说明四个标签（原美股模拟盘已下线合并至此）

## 币安统一页与本机方案 2（2026-12-18）

- **页面**：`binance.html` 统一展示竞技场、全天候双向盘、15m 短线观察、三个策略的完整说明；`us-sim.html` 仅保留跳转，不再作为独立账户运行。
- **架构**：所有策略、账本、页面和模型决策都在 Mac 上运行；VPS 只做固定 IP 出口（sshd + tinyproxy，仅监听 `127.0.0.1:8888`），不跑策略、不存密钥。
- **代理隧道**：LaunchAgent `com.smas.dsr.vpstunnel` 建立 `127.0.0.1:7899 → VPS:8888`，经隧道出口 IP 固定为 `209.97.163.182`；`binance-llm-bot/.env` 设置 `PROXY=http://127.0.0.1:7899`。
- **开机自启**：`com.smas.dsr.vpstunnel` / `bn-arena` / `bn-perp` / `bn-short15m` / `serve7584` / `awake` 均为 `RunAtLoad + KeepAlive`；bot 服务启动前用 `scripts/mac/wait_proxy_run.sh` 等待代理就绪。旧的 `com.smas.dsr.bnvps` 拉状态任务已移除。可用 `bash scripts/mac/install_binance_local.sh` 一键重建这些 LaunchAgent。
- **模型路由**：所有决策模型已切换至 CommandCode 路由组（经本机 Magpie）：宏观 `auto/deepseek-v4.1-flash`、闸门/消息 `auto/glm-5.3-flash`、选股/复盘 `auto/deepseek-v4-pro`。直连 `commandcode/*` 会被 Cloudflare 403，`auto/*` 可用。
- **LLM 驱动回测**：`binance-llm-bot/backtest/llm_decision_backtest.py` 用模型直接输出目标组合；最近 3 个月 deepseek-v4-pro +24.5% / MDD 24.2% / Sharpe 1.22，详见 [LLM_DECISION.md](binance-llm-bot/backtest/LLM_DECISION.md)。
- **数据合规**：`data/`、`.env`、`state*.json`、`backtest/data_binance/` 等运行数据均不入库；仓库只放代码与业务逻辑。

## 持仓配置（holdings.json）

在项目根目录 `holdings.json` 维护持仓（代码/名称/成本价/股数），运行
`python run_review.py --mode holdings` 生成 `data/holdings_data.json`：

```json
{
  "holdings": [
    {"name": "长江电力", "code": "600900", "cost": 28.5, "shares": 1000},
    {"name": "中证A500ETF景顺", "code": "159353", "cost": 1.15, "shares": 10000},
    {"name": "中概互联网ETF易方达", "code": "513050", "cost": 1.2, "shares": 10000}
  ]
}
```

页面展示总市值/总成本/总盈亏、各持仓现价涨跌与盈亏、以及基于均值线偏离度的网格操作提醒。

## 架构

```
run_review.py            # 统一入口（拉数→分析→复盘→推荐→回测→持仓）
src/
├── indicators.py        # MA/MACD/RSI/布林带/乖离率/量比/ATR/ADX（纯Python）
├── analyzer.py          # 趋势七档 + 百分制评分 + 五档信号 + 买卖点位（含ATR止损）
├── screener.py          # 多因子选股（动量/价值[板块内分位]/流动性/活跃度/稳定性）
├── backtest.py          # 旧信号回测引擎（保留，不再默认使用）
├── grid_backtest.py     # 网格均值回归回测引擎（默认）：
│                        #   均值线(PE40分位/PB60分位/ROE60分位加权几何平均，
│                        #   无估值→价格锚) + 不对称网格(ATR动态步长1%~3%，
│                        #   涨抛1%/跌买1.04%) + 半永久锁仓(偏离≤-5%锁定下限,
│                        #   ≥+5%解锁；ADX闸门为默认关闭的实验开关)
│                        #   + 单边成本0.05% + 滑点0.05% + 真实分红序列(除息日)
├── grid_signal.py       # 网格策略操作信号（均值线偏离 → 加仓/减仓/清仓/持有）
├── holdings.py          # 持仓分析（实时行情 + 盈亏 + 网格提醒）
├── data_provider.py     # 腾讯行情快照 + 日K线(支持长历史翻页) + 本地缓存
├── market_breadth.py    # 全市场涨跌家数（东财，温度计去偏）
├── dividends.py         # 真实分红序列（东财 RPT_SHAREBONUS_DET）
├── stock_pool.py        # 自选池/大盘池/回测标的(31只) + code→板块映射
├── futures.py           # 有色金属期货数据（新浪期货日线 SHFE 主力连续）+ 趋势/技术因子
└── report.py            # 汇总生成前端 JSON
scripts/
└── walk_forward.py      # walk-forward 参数敏感性（31只×3折×10组合 → data/walk_forward_data.json）
usim/                    # 已下线归档：原美股模拟盘代码（入口与策略说明已合并至币安统一页）
scripts/us_sim.py        # 已下线归档：原美股模拟盘更新入口（不再调度）
tests/                   # 单元测试：python -m unittest discover -s tests
assets/
├── css/common.css       # 统一设计语言（含板块分组/展开样式）
└── js/common.js         # RV.API 数据层 + RV.fmt 格式化 + RV.ui 组件
data/
├── review_data.json     # 复盘数据
├── recommend_data.json  # 推荐数据
├── backtest_data.json   # 网格回测数据
├── holdings_data.json   # 持仓数据
├── metals_data.json     # 有色金属期货行情/技术因子数据
├── industry_track.json  # 产业跟踪（染料化工 / 钻石超硬：逻辑+催化+成分股）
├── walk_forward_data.json # walk-forward 参数敏感性结果
├── us-sim.json          # 已下线归档：原美股模拟盘网页快照
├── us-sim/              # 已下线归档：原美股独立账本、回测与行情缓存
├── binance_arena.json   # 币安竞技场状态（PAPER 模拟，Mac 本机生成）
├── binance_perp.json    # 币安全天候双向盘实盘快照
├── binance_perp_shadow.json # 同信号同步模拟对照
├── binance_short15m.json # 15m 短线独立观察（不占主账户）
└── cache/               # K线/估值/分红/涨跌家数缓存（不入库）
index.html / review.html / recommend.html / holdings.html / backtest.html / metals.html / industry.html   # 数据驱动页面
```

## 分析逻辑口径

- **趋势**：MA5>MA10>MA20 为多头，分七档（强势多头→强势空头）
- **评分**：百分制 = 趋势30 + 乖离率20 + 量能15 + 支撑10 + MACD15 + RSI10
- **信号**：80+强烈买入 / 60+买入 / 40+观望 / 20+减仓 / <20卖出（含趋势过滤）
- **买卖点位**：理想买点=MA5、次优=MA10、止损=MA20、止盈=前高；另提供 **ATR止损**（收盘价−2×ATR14，波动自适应）
- **交易纪律**：乖离>5% 严禁追高；只做多头排列
- **RSI 口径（2026-08 修正）**：奖励强势（10分），超买给中性分，超卖不再高分——与趋势跟随系统一致
- **普涨过热日闸门（2026-08-07）**：上涨家数占比 ≥65%（全市场或自选池任一）
  视为过热日，当日只有跑赢沪深300 的买入信号保留，其余降为观望
  （`market_regime` 字段 + 推荐页横幅；避免普涨日推荐买入泛滥）

## 网格回测策略口径（2026-08 优化版，移植自 dividend_grid_strategy）

1. **均值线（均衡偏低估值锚）**：近 3 年（750 交易日）滚动窗口分位锚
   - PE-TTM 取 40 分位、股息率/ROE 取 60 分位，各自折算成公允价格锚
   - 复合均值线 = 加权几何平均（PE 0.5 / DY 0.3 / ROE 0.2，缺因子自动归一）
   - 偏离度 `dev = close / anchor - 1`；窗口样本 < 500 天视为不可用
   - 个股用东财 PE/PB 历史做估值锚（缓存带 TTL：空结果 6h 自动重试，
     不再因一次网络失败永久退化为价格锚）；无估值数据的 ETF 退化为价格均值线
2. **不对称网格仓位**：`pos = 0.70 − 斜率×dev`
   - 每上涨一格抛总资产 1%；每下跌一格买 1.04%（斜率不对称偏防守）
   - **ATR 动态步长（默认）**：步长 = 1.2×ATR14/收盘价（近 250 日中位数，
     夹在 1%~3%），替代固定 0.5%，大幅减少过度交易
   - 仓位下限 10%、上限 100%（不融资）
3. **半永久锁仓（真正生效）**：偏离 ≤ −5% 后的加仓累入锁仓下限，
   反弹时仓位不低于下限（不回吐）；偏离 ≥ +5% 解锁
4. **ADX 趋势闸门（实验开关，默认关闭）**：开启后 ADX>25 视为趋势市冻结调仓；
   回测显示在低波 ETF 上过度冻结拖累收益，故默认关闭
5. **回测口径**：交易触发 = dev 每跨越一个 grid_step 边界才调仓；
   收益 = 价格 + 日股息（真实分红序列映射除息日，个股 2026-08-07 起）；
   单边成本 = 佣金 0.05% + 滑点 0.05%；基准 = 满仓买入持有（含股息）；
   指标含年化/波动/夏普/最大回撤/卡玛/超额
6. **优化前后回测对比 + 近半年窗口校验**：见 [docs/project-review-2026-08-06.md](docs/project-review-2026-08-06.md)
7. **walk-forward 参数敏感性**：`python scripts/walk_forward.py`
   31 只 × 3 折 × 10 参数组合，训练段选参 + OOS 评估，
   结果见 data/walk_forward_data.json（结论：所有组合样本外均跑输持有，
   网格定位为辅助仓位管理工具）

## 项目审查与优化报告

2026-08-06 对全项目做了代码审查与优化（网格策略、回测引擎、选股因子、复盘跟踪等），
含优化前后完整回测对比和近半年窗口校验结论：
[查看报告](docs/project-review-2026-08-06.md)（docs.html 策略说明页也有入口）

## 免责声明

本项目仅供学习和研究使用，不构成任何投资建议。股市有风险，投资需谨慎。
