# LLM 决策路由（2026-12-21：交易 9B，辅助分析 27B）

## 结论依据

`2026-12-21` 完成了本地 9B/27B 的币安半年对照和 A 股半年候选过滤对照。交易结果显示 9B 的风险收益优于 27B，因此采用交易 9B、辅助分析 27B 的固定分工。

## 路由表

交易类路由不使用 27B 直接下单；27B 只生成宏观、消息和复盘辅助信息。


配置文件：`config/llm_routing.json`，实现：`llm_router.py`。

| kind | 用途 | model | tier | web |
| --- | --- | --- | --- | --- |
| macro | 宏观辅助分析 | ollama/qwen3.8:27b-q4_K_M | local | 否 |
| gate | A股盘中成交前复核 | ollama/qwen3.5:9b | local | 否 |
| bn_gate | 币安成交前复核 | ollama/qwen3.5:9b | local | 否 |
| candidates | A股候选股交易决策 | ollama/qwen3.5:9b | local | 否 |
| stock_news | 个股消息辅助分析 | ollama/qwen3.8:27b-q4_K_M | local | 否 |
| bn_review | 币安事后辅助复盘 | ollama/qwen3.8:27b-q4_K_M | local | 否 |

- 未知 kind 一律按本地短决策处理，**绝不出网**。
- 交易路由始终由 9B 返回开平仓复核，27B 的宏观、消息和复盘结果只作为上下文或报告。
- 本地模型调用失败时，交易闸门按原有安全逻辑放行或保持规则结果，不切换到 27B 直接下单。
- 每次调用写 `data/llm_route_log.jsonl`（kind/model/served/backend/耗时/成功与否）。

## 宏观「联网」

模型本身不联网。`web_brief.py` 把联网抓到的数据拼成带时间戳的【联网简报】注入
`macro_llm.py` 的 prompt：

1. `data/external_data.json` — `build_external.py` 每 3 小时抓的美股/纳指/VIX/板块偏好/
   风险偏好（launchd `com.smas.dsr.external`）；超过 24h 标注「可能过期」。
2. `src.macro.fetch_news_international(page_size=30)` — 新浪国际财经，实时抓 16 条。

`SYSTEM` 已要求优先引用简报里的具体数据（指数涨跌幅、VIX、PMI、板块偏好）并在
`summary` 里点明。`data/macro_llm_data.json` 里 `route.web_meta` 记录本次简报是否成功、
外部因子时间戳、国际新闻条数。人工检查：`python3 web_brief.py`。

## 人工接管（Agent 文件队列）

`data/llm_queue/pending/` 只保留「人工预置答案」能力，不再空等：

- 各类决策优先读 `done/` 里已有答案（确定性 id，同问题同日复用）。
- `wait=0`：登记问题但不等待，立即由固定路由兜底，不卡定时任务。
- 宏观默认连登记都跳过（`data/llm_queue/pending/` 此前堆了大量无人应答的 macro 提问）；
  `DSR_MACRO_AGENT=1` 可恢复。
- 付费 commandcode 云端仍是最后兜底，`AGENT_LLM_ALLOW_CLOUD=1` 才开（默认关，且无 key）。

## 开关

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `DSR_LLM_LOCAL_ONLY` | `0` | `1` 时连宏观也强制纯本地（`group/local-all`），断网/隐私场景 |
| `DSR_MACRO_MODEL` | — | 覆盖宏观模型 |
| `DSR_DECISION_MODEL` | — | 覆盖 gate / bn_gate / candidates 的 9B 交易模型 |
| `DSR_AUX_MODEL` | — | 覆盖 macro / stock_news / bn_review 的辅助模型 |
| `DSR_LOCAL_MODEL` | `qwen3.8:27b-q4_K_M` | 未知路由的本地兜底模型 |
| `DSR_MAGPIE_URL` | `http://127.0.0.1:3425/v1` | Magpie 端点 |
| `DSR_MACRO_AGENT` | `0` | 恢复宏观的人工队列登记 |
| `BN_LLM_GATE_ROUTER` | `1` | 币安成交前复核是否走本地模型 |
| `BN_LLM_GATE_WAIT` | `0` | 币安 gate 等队列秒数 |
| `BN_REVIEW_ROUTER` | `1` | 币安复盘是否走本地模型 |
| `BN_REVIEW_WAIT` | `0` | 币安复盘等队列秒数（原为 2100） |
| `AGENT_LLM_WAIT_CANDIDATES` | `0` | 模拟盘候选评审等队列秒数 |

`binance-llm-bot/.env` 已写入上述开关；`config/llm_routing.json` 也可用文本直接改模型。

## 接线点

| 文件 | 改动 |
| --- | --- |
| `macro_llm.py` | macro / stock_news → 本地 27B 辅助分析；`out.route` 记录路由与简报元数据 |
| `sim_live.py` | `gate` / `candidates` 先走 `llm_router`，失败退 ollama 直连 |
| `binance-llm-bot/llm_gate.py` | 新增 `_call_local()`，队列 → 本地模型 →（可选）云端 |
| `binance-llm-bot/review.py` | 新增 `_review_local()`，队列等 35 分钟改为 0 |
| `binance-llm-bot/trader100.py` / `trader_short.py` | `load_dotenv()` 提前到 `import llm_gate` 之前，`.env` 开关才生效 |
| `scripts/mac/dsr.py` | `DEFAULT_ENV` 补 `DSR_LOCAL_MODEL` / `DSR_MACRO_AGENT` |

## 验证

```bash
python3 llm_router.py                 # 打印当前路由表
python3 web_brief.py                  # 打印联网简报
python3 -m unittest discover -s tests
cd binance-llm-bot && python3 -m unittest discover -s tests
```

测试覆盖：`tests/test_llm_router.py`（路由分流 / 配置覆盖 / 强制纯本地 / 云端失败降级）、
`binance-llm-bot/tests/test_llm_gate.py`（本地通道接线 / 熔断 / 开关）。
