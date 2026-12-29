# 项目指令

## 30 秒速览（先读这段，再决定读哪里）
- **是什么**：A股复盘/推荐/持仓 + 红利池与美股模拟盘 + 币安永续 bot（纸面与实盘）+ 静态网页看板。
- **入口**：`run_review.py --mode all`（复盘/推荐/机构/策略/持仓/期货）；单模块如 `python3 sim_dividend.py --plan`。
- **币安 bot**：`binance-llm-bot/` — `arena_engine.py` 多策略竞技场、`perp_live.py` 全天候双向盘实盘、`perp_shadow.py` 同步模拟对照、`short15m_paper.py` 15分钟短线、`rsi2_paper.py` RSI2反转、`watchdog.py` 守护。
- **页面**：`index.html`、`watchlist.html`、`binance.html`、`perp.html`、`perp_live.html`、`dsrbar_card.html`（顶栏卡片）。数据由 Python 写 `data/*.json`，前端只读。
- **测试**：`python3 -m unittest discover -s tests`；币安侧 `python3 -m pytest binance-llm-bot/tests`（或 unittest）。改完必跑对应子集。
- **铁律**：`data/`、`state*.json`、`*.log`、`.env*`、回测 CSV 一律不入库；改红利/模拟盘/币安数据口径时必须同步 `dsrbar_card.html` 并重启 `/Applications/DSR Bar.app`（只重启不重编译）。
- **坑**：本工作区是 git 仓库，推送走 `~/.local/bin/dsr-publish "提交信息"`；页面禁止缓存，改完刷新即生效。

## 推送规则（重要）
- **GitHub 只放代码与业务逻辑，不放实际数据**（用户 2026-11-11 明确要求）：`data/`、`holdings.json`、`state*.json`、`*.log`、回测 CSV、分享 zip、`reviews/` 一律不入库，`.gitignore` 已覆盖。
- 上传方式：`~/.local/bin/dsr-publish "提交信息"`。工作区 `/path/to/daily-stock-review` 不是 git 仓库，镜像在 `~/code/daily-stock-review-git`；脚本会自动排除密钥/数据、做敏感扫描、commit 并 push。
- 提交信息风格：中文、简洁，参照现有历史（如「docs/index/watchlist 导航补全 + 普涨过热日闸门」）。

## 项目约定
- 运行入口：`python3 run_review.py --mode all`（复盘/推荐/机构/策略/持仓/期货）
- 测试：`python3 -m unittest discover -s tests`（改完代码必须跑）
- 页面数据由 Python 生成 JSON 到 `data/`，前端页面读 JSON 渲染（禁止缓存，改动即时生效）
- 数据源：腾讯行情（K线/快照）、东方财富（资金流/龙虎榜/股东，push2delay 域名防 WAF 限流）、新浪（备用）
- 红利池当日涨幅：`data/sim_dividend.json` 的 `positions[].last_chg` / `plan[].chg` 是涨跌幅 %，来自 `src/data_provider.fetch_quotes()['change']`；`sim_dividend.py --plan` / `--review` 必须传实时 quotes，否则恒为旧值 / `None`。
- 红利池扩池（2026-11-12，11-17 加 515450）：`sim_dividend.py` 的 `POOL` 共 11 只，核心 6 只权重 1.0、扩池 5 只（601988 中国银行 / 601985 中国核电 / 601398 工商银行 / 601225 陕西煤业 / **515450 红利低波50ETF南方**）权重 0.5；`unit_budget(code)=start_cash*weight/WSUM`（WSUM=8.5，核心 16,667 / 扩池 5,882），`refresh_plan()` 幂等迁移老账本 `meta.pool`。**不要改成等权扩池**（25 只全等权回测只剩 +10.6%，基准 6 只 +39.2%）；筛选见 `backtest/DIVIDEND_EXPAND.md`，515450 回测（+36.7%/Sh1.53 vs 现池 +35.9%/Sh1.50）在 `sim_dividend.py` 的 BACKTEST.add_515450。
- `sim_dividend.py --intraday` 在非交易时段（`in_session()` 09:15–11:35 / 12:55–15:05）只刷行情不交易；`scripts/mac/dsr.py task_intraday()` 已挂「红利池巡检」，交易时段每 5 分钟自动更新。
- **顶栏卡片联动（用户 2026-11-12 明确规则）**：凡是改动涉及红利池 / 模拟盘 / 币安账户的数据口径，都必须同步检查并改 `dsrbar_card.html`（红利 tab / 全池 tab / 币安 tab），改完重启 `/Applications/DSR Bar.app`（只重启、不重编译，避免 TCC 失效）。例：红利池换标的要确认红利 tab 的待触发买点能看到新标的、全池 tab 的账户列表要含新策略。
- **全池红利账户**：`sim_live.py` 的 `dividend_account()` 从 `data/sim_dividend.json` 按 `20000/start_cash` 等比例派生 `pools.all.accounts.dividend`（2 万本金口径、只读、不进 `all_books()` 下单循环，收益率与红利池一致）；全池 5 个展示账户为激进/稳健/严守纪律/红利/合并·共识，`sim_live.html` 的 `ORDER`/`META`、`dsrbar_card.html` 的 `renderSim()` 与 PulseBar 8766 都必须完整展示（含 `mix` 子策略）。2026-12-25 起 A 股各模拟策略的默认本金统一为 2 万；**红利池例外，单独 10 万本金**（`sim_dividend.RULE["start_cash"]=100000`，用户 12-25 确认：2 万下整手化后每档预算 = 2 万×权重/8.5÷3 只有 392~784 元，除 4 只 1 元多的 ETF 外连一手都买不起，中行 530/工行 690/陕煤 2,160/长电 2,800/美的 8,000+；账本 `meta.capital_change` 留痕；`sim_live.dividend_account()` 仍按 `20000/start_cash` 派生全池 2 万展示子账户）。焚决重置后带 `meta.no_autoreplay=true`，避免盘中自愈把空账本回放回历史。

## 美股收盘后刷新指数（2026-11-17）
- **问题**：`recommend_data.json` / `wide_index_data.json` 的 `indices[]`/`items[]` 只在 A 股时段（recommend 09:05、review 15:40）生成，美股指数（usDJI/usIXIC/usINX）一直停在白天快照或上一交易日；市场页（smasfx `?view=market`）把「更新」统一显示成 `recAt`，看着像「全是 15 点更新」。
- **做法**：新增 `refresh_us_index.py`（拉三大美股指数行情+日K因子，原地 patch 两份 JSON 的美股项，写 `usAt`）；`scripts/mac/dsr.py task_usclose()`；LaunchAgent `com.dsr.usclose.plist`（`install_launchd.sh` 的 `plist_usclose`）**周二~周六 05:30 北京**（美东 16:00 收盘 = 北京次日 05:00 冬令/04:00 夏令）。
- smasfx `market_data()` 增加 `usDate`（取美股因子日K最新日期，`2026-11-16`→`11-16` 显示）+ `usAt`；前端 `?view=market` 指数区标题改「A股 `<recAt>` · 美股 `<usDate>` 收盘」，不再用单一 recAt。
- **坑**：smasfx 无 git 仓库（`git status` 报 128），改动只落本地，重启用 `launchctl kickstart -k gui/$(id -u)/com.dsr.smasfx`；数据源层验证用 headless Chrome CDP（`~/code/smasfx/tools/mobile_shot.py` 的 `WS/Chrome/PORT`，自建 9224 端口 `--headless=new --remote-allow-origins=*`）。实测 usDJI 51,608(-1.41%) / usIXIC 24,509(-2.49%) / usINX 7,416(-1.92%) 均已刷新。
- **盘中实时刷新（2026-11-18）**：仅收盘后 05:30 一次不够（plist 若当晚才 load 会错过；A 股 recommend 09:05/review 15:40 整份重写 JSON 会抹掉 usAt 与美股实时价）→ 改 `com.dsr.usclose.plist` 为 **StartInterval 900（每 15min）+ RunAtLoad true**；`refresh_us_index.py` 加 `--session-only`（`in_us_session()` 判北京 21:00–06:00、周末跳过，白天静默不请求）并写独立快照 `data/us_index_live.json`（usAt + codes.{close,change_pct,prev_close,factors}）；smasfx `market_data()` **优先读 us_index_live.json** 覆盖美股三项的 close/chg 与 usDate/usAt，A 股任务抹不掉。dsr.py `task_usclose()` 传 `--session-only`。实测 usAt 02:40:11、三大指数实时价正确、与 A 股 recAt 分开显示。

## 命名规范（2026-12-22，用户要求「命名全部规范」）
- 页面、菜单、文档只用这 4 个名字，不再混用 arena/perp/short15m/rsi2 等英文代号：
  **多策略竞技场**（`arena_engine.py`）/ **全天候双向盘**（实盘 `perp_live.py` + 同步模拟 `perp_shadow.py`）/ **15分钟短线**（`short15m_paper.py`）/ **RSI2反转**（`rsi2_paper.py`）。
- 策略代号固定：S1 日内择时 / S5 区间突破 / S2 趋势打分 / S6 均衡打分 / S4 反转打分 / **S3 双均线（影子，不上线）**。
- 代码文件名、`state_*.json`、`data/binance_*.json` 不改名：改名会断开账本与页面读取；统一只发生在展示层（`binance.html` 标签/标题、`perp.html`、`index.html` 入口卡、本文件）。新增页面文案必须用上面的中文全名。

## 每个策略都记账（2026-12-22，用户要求「不记账的策略也要记账」）
- `arena_engine.stats_of()` 现在遍历 `STRATS + SHADOW_STRATS`：S3 权重 0、不占槽位、不参与开仓仲裁、绝不下单，但按 5% 份额（`size_weight`，1 槽、5x、半仓）在本地影子开平，写 `state.shadow_pos` / `state.shadow_trades`；`stats` 里带 `shadow: true`，收益率与其他策略同口径可横比。
- 影子平仓写 `state.shadow_last_exit`，**不写** `state.last_exit`——否则影子平仓的 20 分钟冷却会误挡实盘开仓。
- 被静默丢弃的开仓信号落 `state.skips`（`record_skip()`，同一策略/标的/原因 30 分钟内去重，最多 300 条）：名义低于 5U 门槛、槽位满、连亏熔断。`skips_info()` 输出 `total/byReason/recent` 给状态页「跳过记录」面板。
- `binance.html` 的「策略排行」表含影子行与盈亏因子（PF），新增「影子持仓」「跳过记录」两个面板；影子盈亏不进主账户权益、不进总胜率。

## 币安竞技场（2026-11-10 起，替代日线池/短线池两套 bot）
- 引擎：`binance-llm-bot/arena_engine.py`（`watchdog.py` 守护，替换 trader100/trader_short）。
- 6 个策略共用 **同一 100U**、**同一批 23 只 TradFi 永续**，symbol 级仲裁
  （空仓按胜率优先级 S1>S5>S2>S6>S4 选策略开仓，平仓只由开仓策略决定）。
  权重 60/20/8/7/5，S3 双均线上线权重 0（回测 -25%）。
- 为什么不按策略分池：S1 在 13 标上 +26.8%，换成 5 只就 -28.4% —— 分池比的是标的分配，不是策略。
- 记录：`state_arena.json`（每笔带 strategy/sl_pct）、`data/binance_arena.json`（排名）、
  状态页「策略竞技场」板块、日志 `arena.log`；`guard.py` 改读 state_arena 按每笔 sl_pct 兜底。
- 回测与结论：`binance-llm-bot/backtest/arena.py`、`ARENA.md`、`arena_results.csv`。
- 已知差异：第一版不接 profit_guard（无分批止盈/移动止盈）。
- **进程保活（2026-11-13）**：`~/Library/LaunchAgents/com.dsr.binance-arena.plist` 跑 `watchdog.py`（RunAtLoad + KeepAlive），watchdog 再管 arena_engine / guard / status_page / `review.py auto` 四个子进程。**2026-11-13 11:50 系统重启导致币安栈全停 1 小时 10 分（此前无任何自启项，crontab 为空）**，加了这个 LaunchAgent 才不会再断。`guard.py` 的 `load_markets()` 会因 `demo-fapi.binance.com/fapi/v1/exchangeInfo` 偶发 SSLError 崩掉并被 watchdog 每分钟重启，已改为重试 3 次 + 失败不退出（循环里补加载），否则止损守护形同虚设。

## 前端适配层（2026-11-12，参照 smas·fx 手机状态台）
- `assets/css/smasfx.css` 是**覆盖层**：在 `common.css` 之后引入，改 token/背景/卡片描边/顶栏，
  手机（<720px）显示 `assets/js/smasfx-nav.js` 注入的底部 5 视图条 + 更多面板，桌面（≥720px）隐藏。
  整文件删掉即可回退旧外观。断点：`@media (max-width:719px)` / `(min-width:720px)` / `(min-width:1100px)`。
- `assets/js/smasfx-nav.js` **独立、不依赖 RV / common.js**：自带内联 SVG 图标（有 RV 时用 RV.ui.icon），
  还在 head 加载的页面靠 DOMContentLoaded / setTimeout / load 三次兜底注入；`dsrbar_card.html`
  （macOS 菜单栏 popover）明确排除，不要给它加导航。
- 21 个根目录 HTML 全部接入：18 个共享层页面（common.css + common.js）与 3 个自包含页面
  （`binance.html` / `perp.html` / `watchlist.html`，link/script 插在 `</head>` 前以覆盖其自带 style）。
  自包含页由脚本加 `body.sfx-has-nav`，用于底部留白、长标题缩进与状态条换行。
- `index.html` 首屏 4 格状态条读 `review.json` / `recommend.json` / `sim_live.json`（`pools.all.accounts`）/
  `us-sim.json`，入口卡片手机 2 列、720px 3 列、1100px 4 列。
- 验证脚本（临时）：`/tmp/dsr_shot.py`（CDP 真视口 390×844 与 1440×900，检查横向溢出、
  tabbar 显隐、JS 错误），截图在 `/tmp/dsr-shots/`。改前端后建议跑一遍：18 页全绿。

## 模拟盘市场环境自适应（2026-11-14 v4.1）
- `sim_live.py` 新增 `market_regime()`（上证/创业板 20 日动量 + 创业板 ATR20 + 涨占比 → bull/chop/overheat/bear/panic，连续 2 天确认）；`market_gate()` 里 **panic 直接 block、bear 至多半仓**（环境优先于单日 LLM/过热等软因素）。
- 组合级风控 `account_regime()`：账户近 20 日回撤 ≥6% 降仓×0.6、≥12% 或连亏 5 笔暂停开仓；`vol_target_pos()` 按创业板 ATR 波动目标化仓位（ATR 4.41% → ×0.45）。回测结论（`scripts/backtest_sprint.py` 120 天）：大盘方向驱动反而跑输（-3.66% vs 稳健 +7.44%，chop 段削掉逆势选股 alpha），组合级 adaptive2 +2.36%/MDD 3.0% 更稳 → **只保留 panic/bear 极端保护 + 组合熔断 + 波动目标化**，不给三账户换参数集。
- `save()` 给每账户写 `regime_info`（market/portfolio），`sim_live.html` 账户卡与 `dsrbar_card.html` 全池 tab 显示环境标签（如「高波动急跌·熔断」）。
- 坑：`market_gate(review, sh=..., cyb=...)` 的 sh 参数是给 `market_regime` 的指标 dict（mom20/dev20/atr20），**不是** review 里的 factors（signal/score）；`mkt_bear` 必须读 `idx_sigs['sh000001'].factors`，两者混用会把 bear/panic 判定悄悄变 chop。
- **同族对冲互斥（2026-11-16）**：SOXL（半导体3x正向）与 SOXS（半导体3x反向）经济方向可同向（多SOXS=空SOXL净值），同持=重复押注同一主题。`arena_engine.py` 加 `PAIR_FAMILY={'SOXL':'SOX','SOXS':'SOX'}` + `family_conflicts()`（开仓互斥）+ `converge_families()`（decide 开头收敛：族内>1笔只留策略优先级高者，同级留先开），实测全池曾出现「SOXL空50U(S1)+SOXS多25U(S5)」同持 → 半导体主题名义188U=权益155% 的过度集中。symbol 仲裁只防单票冲突，不防相关票同向叠加——回测每策略独立记账看不出，实盘共享账户会集中。

## 币安竞技场统一多因素方向打分器（2026-11-17 方案B）
- 用户 m03163「要统一多因素自由判断多空，而不是单纯按纯多或纯空」→ S2/S4/S6 从「纯多策略」改为**统一打分器不同权重配置，都能双向做多做空**；S1(sig_hybrid)/S5(sig_breakout) 保持不动（回测 C 全打分器 +9.5% 反而输 B，S1 本身已是多因素双向雏形）。
- 模块 `binance-llm-bot/direction_score.py`：`direction_score(ctx,w,f5sign)` 5 因素各 −1/0/+1 加权归一（日线20根动量±2%、1h12根动量±1%、日线价vsSMA50、1h价vsSMA200、偏离SMA20超买超跌）。配置 `SCORE_CFG`：S2(1,0,2,2,0) sl3% 趋势型、S4(0,0,0,0,3) sl2.5% 反转型半仓、S6(1,1,1,1,1) sl2% 均衡型。`make_score_signal(sid)` 返回 (fn, sl)，fn(ctx,holding) 持仓时净分仍同向则持有、转弱则离场，空仓时超开仓阈值顺势开多/空。
- 回测（`backtest/unified_compare.py`，23标全池5x，权重60/20/8/7/5）：A现状 +11.2%/Sh0.79；**B混合 +13.2%/Sh0.84/OOS+15.6%**，胜率 S2 35%→70%/S6 38%→66%；C全打分器 +9.5%（最差）。教训：v1 无利润保护(PG)的全打分器换手暴增全亏，加 PG（trailing+分批止盈+保本）后才站住。
- 网络健壮性（同日修）：demo-fapi 偶发 SSL 断连曾导致整轮 decide 崩溃→write_status 不执行→状态滞后 40min。修：open_position 查仓位失败跳过该票、close_position 查持仓失败放弃本次平仓（绝不假平仓 pop 本地）、decide 逐票开仓包 try/except 单票失败不拖垮整轮。
- 实测生效（00:48）：打分器平掉 HOOD/NVDA/PAYP 存量多单，开空 CRCL/GOOGL/PLTR/XPT，持仓从 6空+5多 → 9空+3多，权益 122U(+22%)。
- 坑：代理节点「🇯🇵日本专线6-0.1倍率」偶发整体不可达（所有节点 demo-fapi HTTP 000），curl 轮换探测后切回该节点恢复；不要误判为代码问题。

## 量化健康监控（2026-11-17）
- `scripts/quant_monitor.py`：daily/weekly/report 三模式，纯标准库，扫 `binance-llm-bot/{arena,watchdog,guard}.log` + `state_arena.json` + `data/logs/{simscan,intraday,review,recommend,external,ussim}.log` + `data/llm_route_log.jsonl`，输出 `data/monitor/daily_*.txt|json` 与 `weekly_*.txt|json`，`--push` 走 Server酱（key 未配则跳过）。
- 检测：币安心跳中断（LOOP_MIN=15，>30min warn >45min bad）、watchdog 重启风暴（>10 warn >50 bad）、行情失败退出、决策轮异常、开仓跳过、A股巡检缺口（扣午休 11:35–12:55）、复盘缺失、LLM 路由失败率；无任何日志的日子判 NODATA 不误报。
- launchd：`com.dsr.monitor` 每天 20:30 日报、`com.dsr.monweekly` 周日 20:35 周报（`install_launchd.sh` 的 `plist_monitor`，dsr.py action=`monitor`/`monweekly`）。
- 坑：dsr.py `run()` 的 step 名不能含 `%` 格式符（`"健康%d"` 会把 mode 当数字）。

## 币安假死自愈（2026-11-19）
- 症状：进程活着、watchdog 不重启，但 `arena.log` 全是 demo-fapi 的 502/503/451，`[progress]` 停滞、决策失效、状态页不更新。
- **根因=ccxt 长连接缓存了中途切换失效的 Clash 节点**：curl 单次测节点是通的、新 session 连测 positionRisk(5/5)+exchangeInfo(3/3) 全 OK，只有引擎持有的旧 session 坏。**重启引擎即恢复**（kill arena_engine → watchdog 1min 拉起 → 立即 [progress] 5/23…23/23）。
- **正式站也不能直连**：fapi.binance.com / api.binance.com 直连全 000 超时，demo/正式都必须走代理 7897，不能靠切正式域名绕过（浏览器看着像直连实走 Clash 规则）。
- 自愈脚本 `binance-llm-bot/proxy_watch.py`（LaunchAgent `com.dsr.bn-proxy-watch` 每 3min + RunAtLoad）：判定=**决策进展停滞**（最近 15min 无 `[progress]`/权益/开平仓 且状态文件 mtime>20min），不用失败 WARNING 条数（引擎有重试会自愈，偶发 502/503 正常）。恢复=先 kill arena_engine 重建 session（主因，节点不动），`restart_streak` 连续≥2 次无效才轮换 Clash 节点（unix socket `/var/run/clash-verge-service/users/501/verge-mihomo.sock`，selector「一分机场」），恢复后清零；10min 冷却防风暴；动作写 `binance-llm-bot/proxy_watch.log`。`install_launchd.sh` 的 `plist_bnproxywatch()` 可复现。

## 稳定性修复：重启风暴 / 心跳中断（2026-11-17）
- **症状**：11-15/16 两天 watchdog 重启 209/826 次、行情失败退出 206/824 次；心跳最大间隔 34min（正常 15min）。
- **11-13 86min 缺口与 11-15 20:00 缺口是系统重启**（`last reboot`：11-13 11:50、11-15 20:00 shutdown→20:21 reboot，用户是 Mac mini M6 台式机，不是笔记本睡眠）。11-13 11:36→13:01：11:50 重启、launchd 13:01 才拉起 watchdog（LaunchAgent RunAtLoad 但当时无 KeepAlive 早退）。**11-16 那个 92min 心跳缺口不是重启**：实际是 11-15 19:48 心跳后 451 风暴一直持续到 11-16 14:20（本机一直活着，ussim/simscan 正常），14:20 用户切代理节点后 14:23 恢复心跳——是代理被币安 451 拒了 ~18.5 小时。
- **根因**：①`arena_engine.main()` load_markets 只重试 3 次（~15s）就退出 → watchdog 每 60s 拉起 → 代理短时抽风即形成重启风暴；②代理整体挂掉时 `decide()` 仍逐个标的重试 2 次 × 60s 超时 × 23 标 ≈ 46min/轮，心跳被拖断；③`open_position` 里 `set_leverage`/`fetch_ticker`/`amount_to_precision` 未包 try，一次 `POST leverage` 抖动就中断整轮。
- **修法**：①load_markets 改**退避重试 8 次**（5/10/20/40/80/120/120/120s，共 ~8min）才退出，退出日志明确「已退避约 8min，避免重启风暴」，重启频率从 1 次/分钟降到 1 次/8min；②加载后 `ex.timeout = BN_LOOP_TIMEOUT_MS`（默认 20000ms，exchangeInfo 才需 60s），decide 加**熔断**：连续 5 个标的取行情失败即 `break` 本轮（最坏 5×2×20s≈3min，不再 46min）；③open_position 准备阶段（set_leverage/cancel_sl/fetch_ticker/precision）包 try，失败只跳过该票不中断整轮；④`watchdog.py` 加**崩溃循环指数退避**（拉起后 90s(FastExit) 内又死 → backoff 60→120→…→900s 封顶，稳定运行 >90s 清零），任何子进程都不可能每分钟重启。
- **测试**：`tests/test_arena_engine.py` 新增 `TestCircuitBreaker`（连续失败 5 个即熔断：fetch_ctx 只被调用 10 次而非 46；全成功则 23 标全处理）。币安 127 OK、根 174 OK。
- 坑：单测里 mock `A.time` 会把 `time.time()` 也变成 MagicMock 导致 `< float` 报错，要 `mock.patch.object(A.time, 'sleep', ...)` 只 patch sleep。

## 竞技场 S1 只做多 + 连亏熔断（2026-12-22 起 paper 实验一周）
- 4 天复盘 -12.56U：S1 空头 9 笔 -10.24（全开在 20 日动量 -3.5%~-31% 的追跌位）；12 笔止损 -14.82，比 2% 目标多亏 4.07（paper 靠 15min 循环判止损，会跑过头）；12-20 18:09→12-22 05:09 连续 17 笔亏损 -11.25（占 90%），期间无刹车。
- `arena_engine.py`：`S1_SHORT_OK`（env `ARENA_S1_SHORT`，默认 0）关闭 S1 空头腿，已有空单返回 None 按 S1 离场；`breaker_blocked()` 连续 3 笔（`ARENA_CB_N`）平仓亏损 → 停开仓 6h（`ARENA_CB_HOURS`），只拦开仓，止损/离场照常；状态 JSON 增 `breaker`，`binance.html` 策略表同步。
- 熔断基准 `st['cb'].resume_ts`：首次启用取当时时刻（不追溯历史亏损），解除后从解除时刻重新计数；`trailing_losses()` 只数 `ts_out > resume_ts` 的连续亏损。
- 实验结束看 `state_arena_paper.json` 里 12-22 16:43 之后的交易对照；恢复双向设 `ARENA_S1_SHORT=1` 后重启 `com.dsr.bn-arena`。

## 四策略回测 + perp 仓位数（2026-12-22）
- 报告：`binance-llm-bot/backtest/FOUR_BOTS.md`。`perp_llm_backtest.py` 新增 `--sweep-pos`（仓位扫描）与 `--data-dir`（默认 `backtest/data`；实盘 30 标的用 `backtest/data_perp30/`，已入 `.gitignore`）。
- **perp 6 仓全面更差**：30 标的全期（04-20~12-22）6 仓 -74.8%/MDD 87% vs 12 仓 -37.8%/MDD 60%；近 3 月 6 仓 -20.5% vs 12 仓 +17.8%。总名义恒 2.5×权益，改 6 仓只是单笔风险翻倍。唯一例外是 23 只美股 4 仓 +43%（仅靠 7–9 月单边）。
- **perp 的病根是手续费**：12 仓全期零手续费 +22.4%、实际 -37.8%，4063 笔催出约 60pp 费用缺口。开仓阈值 1.5%→3%、离场 0.4%→1% 后：30 标的全期 12 仓 +18.2%、近 3 月 +56.3%（1314 笔，MDD 21%）。**要救 perp 先降换手，别动仓位数。**
- 其他三个 bot 近 3 月（统一 09-18 空仓起跑）：short15m 5 仓 +20.3% / 6 仓 +33.8%（全期 5 仓 +17.3%，零手续费 +71.9% → 同样被费用吃掉一半）；rsi2 5 仓 +20.3%/103 笔，2 年美股代理 -3.0%（PF 0.99，无长期 edge）；arena B +6.2%/MDD 18.1%。
- **arena 关 S1 空头与历史相反**：近 3 月空仓起跑组合 +6.2% vs -5.3%（S1 腿 +14.6% vs -4.6%），全期 +0.4% vs -12.1%。4 天 9 笔空头 -10.24U 是小样本，这条改动只当一周 A/B，不要据此下结论。arena 单策略全期只有 S6 打分器稳定正（+15.5%/MDD 9.3%/PF1.18）。
- **口径坑（同日复核）**：arena/perp 的窗口收益对「起点」和「标的池」极敏感——带暖场持仓+日线收盘基准（MAIN3.md）得到 arena 3M +3.4~4.8%，空仓起跑得到 +6.2%，小时级重定基得到 +10.4%；perp 3M 在 23 只美股是 -1.7%、30 只实盘标的是 +11.3%。跨窗口比较必须写明「标的池 + 起点口径 + 结束日」，否则数字对不上不是数据错。
- 坑：本机 `python3`（3.15.3）与 VPS `python3` 都没 numpy，arena/15m/rsi2 回测要用 `/opt/dsr-bot/venv/bin/python3`（VPS，走 `ssh root@YOUR_VPS_IP`，本身不跑任何 bot）；perp 回测纯标准库可本地跑。回测都不含资金费，paper 止损靠 15min 循环判定会跑过头。

## 全天候双向盘接入实盘（2026-12-22 18:12）
- 新执行层 `binance-llm-bot/perp_live.py`（LaunchAgent `com.dsr.bn-perp-live`，日志 `perp_live.log`，状态 `state_perp_live.json`），**旧影子进程 `perp_sim.py` / `com.dsr.bn-perp` 已停用**——两者都写 `data/binance_perp.json`，不能同时跑。
- 信号/仓位与影子盘同源（import `perp_sim`）：1h×12 动量 ±3% 开、±1% 离，8% 止损 / 12% 止盈 / 峰值回吐 50%，5x、risk 0.5、12 仓。实盘 43.46U → 单笔名义 9.05U、保证金 1.81U、满仓 21.7U。
- 执行：市价单开平（单向持仓、不带 positionSide）→ 立刻挂服务器端 `reduceOnly STOP_MARKET`（`algo_tools`，`FAPI_URL=https://fapi.binance.com`，demo 没有中国/港股合约必须主网）；每轮先对账再决策；启动前置闸门 `perp_live.py --check`（只读）查单向持仓 / 非多资产 / key 无提现 / 名义 ≥5U / 保证金够。
- 日亏刹车：当日权益回撤 ≥8%（`PERP_DAY_STOP`）只离场不开仓；平仓后同标的 60 分钟冷却（`PERP_COOLDOWN_MIN`）。
- **坑（当天真踩到）**：ccxt `fetch_positions()` 的 `p['symbol']` 是 `NVDA/USDT:USDT`，本地账本键是合约 id `NVDAUSDT`。第一版对账拿 `symbol.split('/')[0]` 去比，判定「全部已平仓」→ 补记 8 笔假平仓又重复开仓，4 个标的名义翻倍（总名义 105U）。修法：用 `p['info']['symbol']` 作键，回归测试 `tests/test_perp_live.py`；发现后已 reduceOnly 减半回原仓位并重建账本。
- 另一个坑：`STOP_MARKET` 的 `triggerPrice` 超过该合约价格精度会报 `-1111 Precision is over the maximum`，必须用 `ex.price_to_precision()`；数量用 `ex.amount_to_precision()`。
- 盯盘：`tail -f perp_live.log` 看「开/平/挂止损/对账」；页面 `binance.html` 第 2 个标签与 `data/binance_perp.json` 的 `mode` 字段会显示「实盘 · 真实下单」。
- **实盘记录（同日加）**：`perp_live.py` 每轮另写 `data/binance_perp_live.json`（完整流水 400 条、已实现/浮动、胜率/盈亏比/手续费、按日汇总、权益曲线、当前持仓含止损价）。页面 `perp_live.html`（桌面/手机各一屏，表格在窄屏内滚动）读这个文件；`binance.html` 的「全天候双向盘」标签顶部有「实盘记录 →」入口；`dsrbar_card.html` 币安 tab 在竞技场纸面持仓下方新增「实盘 · 全天候双向盘」区块（fetch 同一 JSON，10 秒刷新）。改这三处任一口径要一起改，顶栏卡改完重启 `DSR Bar.app`（本机未安装该 app 时只验证 HTML/JSON 可访问）。
- **同步模拟对照（2026-12-24）**：`perp_shadow.py` 由 `perp_live.run_once()` 在真实决策前调用，使用同一组 K 线、价格、信号和 USD-M 过滤，独立记 `state_perp_shadow.json` / `data/binance_perp_shadow.json`；首次运行时按当时实盘权益与 8 个接管仓初始化，不沿用 `state_perp.json` 的 100U / risk 0.5 旧纸面账本。对照只模拟开平与手续费（单边 0.04%），不含真实滑点、部分成交、服务器止损成交价差异，所以“差”本身是执行质量指标。`data/binance_perp_live.json` 的 `shadow` 字段同时挂到 `perp_live.html`、`binance.html`、DSR Bar、PulseBar 8766。

## 实盘前置闸门（2026-12-22）
- `arena_engine.live_preflight(ex)`：**只读**（`fapiPrivateV2GetAccount` / `PositionSideDual` / `MultiAssetsMargin`），非 paper 模式在 `load_state()` 前执行，problems 非空直接 `return`，不下任何单。
- 阻断项：①双向持仓 hedge mode（引擎不带 `positionSide`、平仓用 `reduceOnly`，会被 -4061 拒）②多资产保证金（按 USDT 单一保证金折算风险会失真）③可用保证金 < 满仓所需（`sum(strat_notional/LEV)*1.05`）。
- 提醒项：key 带提现权限、key 未设 IP 白名单、账户有 23 标池外持仓（占保证金但不归引擎管）。
- **坑（2026-12-22 纠正）**：`/fapi/v2/account` 的 `canWithdraw` 是**账户属性**（能否出金），不是 key 权限；key 权限必须看 `GET /sapi/v1/account/apiRestrictions` 的 `enableWithdrawals` / `ipRestrict`。曾据此误报「key 带提现权限」，实际该 key `enableWithdrawals=false`、`ipRestrict=true`。
- 多资产保证金：只在 `assets[]` 里存在 `walletBalance>0` 的非 USDT 抵押物时才阻断；纯 USDT 时降级为提醒（单一保证金与多资产折算等价）。
- 实测该账户（2026-12-22 收尾）：wallet 43.46U / available 43.46U；hedgeMode=false、multiAssetsMargin=false、keyWithdrawals=false、ipRestrict=true；仅剩 `ARENA_START=100` 与权益不符一项。
- `ARENA_START` 不要在 paper 期间改：paper 账本 `state_arena_paper.json` 的 `start` 也是 100，改了会把收益率算乱；等切实盘时和 `ARENA_MODE=live` 一起改。
- 切实盘顺序：平掉全部仓位（改持仓模式的前提）→ 账户改「单向」+ 关多资产 → key 关提现 → `ARENA_START` 设为实际权益 → `ARENA_MODE=live` + `ARENA_DRY=0` → 重启，闸门应打印「前置检查」并通过。
- `binance-llm-bot/live_check.py`：独立只读自检（`python3 live_check.py`，退出码 0=通过），构建带 key 的 exchange 跑同一个 `live_preflight`，不需要动 `ARENA_MODE`。
- 权益一致性：`equityRatio = ARENA_START / totalWalletBalance`，>1.15 阻断（仓位按虚高本金放大）、<0.5 提醒（资金利用率低）。
- 满仓名义口径（易算错）：`sum(START*weight/max_pos*LEV*risk)` = START×1.25，即 100U 本金满仓 125U 名义、保证金 25U；不是 437U。

## 焚决历史口径（130% 三 ETF，2026-12-23 至 2026-12-24）
- 来源：用户 2026-12-23 发来的回测图「130% 杠杆三策略组合 vs 中证红利+红利低波50 50/50 指数（融资 5%，2021-01 至 2026-11）」。图口径：杠杆 +130.6%/年化 15.26%/MDD -12.8%/Sharpe 1.45；无杠杆 +95.8%/12.10%/-9.9%/1.50；50/50 指数 +75.7%/10.06%/-17.0%/0.72；超额 +54.9pp。
- 规则（图底部小字）：**515080 中证红利ETF招商 / 515450 红利低波50ETF南方 / 512890 红利低波ETF华泰柏瑞各 1/3**；日度再平衡；单只上限 130%（占总权益 43.3%）；仓位 >100% 部分按 5% 年化计融资利息，闲置现金 1%；回测不计费用，模拟盘按单边 0.08%。
- 实现：`sim_dividend_lev.py`（账本 `data/sim_dividend_lev.json`，页面 `sim_dividend_lev.html`，与 `sim_dividend.html` 顶部互链）。`--backtest` 本机复刻、`--init --replay` 从 2021-01-04 逐日回放、`--intraday` 交易日 14:50 后日度再平衡、`--status`。
- 本机回测（2021-01-04~2026-12-23，1447 个交易日，日度口径）：杠杆 **+136.3%/年化 16.17%/MDD -24.9%/Sharpe 0.74**；无杠杆 +108.1%/13.63%/-19.1%/0.77；50/50 ETF 等权代理 +117.5%/14.50%/-20.8%/0.78。累计与图吻合，**MDD 明显更深、Sharpe 低很多**：图应有未披露的降仓/择时，或回撤按月度采样、Sharpe 非日度口径。页面把「图口径」与「本机复刻」并列展示，不混用；以本机日度口径做风险预期。
- 融资实现：`rebalance()` 允许现金为负（融资负债），可买额度 = `剩余融资额度(max_gross-当前市值) + max(0,现金)`；`daily_carry()` 对 gross>1 部分计 5%、闲置现金计 1%。**坑：早期版本把买入上限写成现金余额，导致现金不能为负，130% 永远买不到 100% 以上，回放只有 +109%/仓位 117%。**
- 接入：`scripts/sim_intraday_scan.sh` 与 `scripts/mac/dsr.py task_simscan()` 都加了 `sim_dividend_lev.py --intraday`；巡检发现账本无历史曲线会自动 `replay()` 自愈。`dsrbar_card.html` 红利 tab **顶部**显示「130% 杠杆组合」净值/累计/今日/仓位/融资+三只持仓（数据源 `data/sim_dividend_lev.json`）。改完重启 DSR Bar（`launchctl kickstart -k gui/$(id -u)/com.dsrbar`）。
- 坑：`fetch_daily_kline_long(use_cache=True)` 的旧缓存可能落后很多（515080 曾读到 1.125，实际 1.567），重建账本前先确认缓存新鲜或 `use_cache=False`；Chrome headless `--window-size=380` 实际视口最小 500，验证 380 popover 布局要用 CDP `Emulation.setDeviceMetricsOverride`；卡片 `renderDiv()` 的 `shares` 变量与 `renderDivLev()` 的同名变量别误删，删错会让整个 `render()` 抛 ReferenceError、新块停在「未启动」。
## 焚决（2026-12-23 用户命名）
- 「红利低波 130% 杠杆组合」正式名称统一改为 **焚决**。展示层（`sim_dividend_lev.html`、`sim_dividend.html`、`dsrbar_card.html`、PulseBar `web/card.html`）不再出现旧名；账本字段 `data/sim_dividend_lev.json:meta.label` 也为「焚决」。
- 三处必须同步：daily-stock-review 页面 / DSR Bar 顶栏卡片 / PulseBar 8766 `#bots` 与 `#sims`。只改一处会导致用户找不到或名字不一致。
- 独立复核结论（三条线逐条核对，2026-12-23）：窗口截到 2026-11-30 后，恒定 130% 满仓规则为 **+131.1%/年化 15.91%/MDD -24.9%/Sharpe 0.73**，收益与图 +130.6% 对得上；但 MDD/Sharpe/仓位（图 -12.8%/1.45/均仓 58%/期末 39%）无法由披露规则推出。价>MA20 择时的均仓 74.2%、期末 43.3% 接近图，但累计只有 +57.6%；三 ETF 等权日频波动约 17.3%，Sharpe 1.45 反推等效仓位约 57%。结论：图的收益层像满仓复利，风险/仓位层像另一套低仓或择时口径。不要把图口径当成本机回测口径。
- **图顶部三条策略都有问题，不只杠杆那条**（用户 2026-12-23 追问后逐条核对）：① 杠杆线收益对得上，风险对不上（MDD 压到 0.51 倍、Sharpe 放大 1.9 倍）；② 无杠杆线收益就差 8.6pp（+104.4% vs +95.8%），MDD -19.1% vs -9.9%、Sharpe 0.76 vs 1.50；③ 50/50 线收益差 36.3pp（本机 +112.0% vs 图 +75.7%），只有它的风险指标最接近真实（MDD -20.8% vs -17.0%、Sharpe 0.76 vs 0.72）。三条线同源证据：图内杠杆/无杠杆 MDD 比 1.293≈1.30、Sharpe 比 0.97≈1.00，即杠杆线=无杠杆净值×1.3，但风险指标一起被压扁。三条线 MDD 都约 ×0.5、Sharpe 都约 ×2，属同一套平滑/低频（月末或约 58% 低仓）风险口径配满仓日度收益的混合口径。页面对应 `meta.backtest.local.chart_audit` / `chart_diff`，改图口径数字时两处一起改。
- **最稳备选 450/890 各半**（用户 2026-12-24 要求加进对照表）：515450（红利低波50）+512890（红利低波）各 50%、日度再平衡、无杠杆，本机字段 `meta.backtest.local.alt450890`（全期）与 `chart_window.alt450890`（截到 2026-11-30）。图窗 +116.0%/年化 14.55%/MDD -17.0%/Sharpe 0.82，全期 +119.3%/14.67%/-17.0%/0.83；相比 50/50（+112.0%/-20.8%/0.76）和 3 只等权（+104.4%/-19.1%/0.76）收益更高且回撤更浅。属于全样本网格筛出的组合，有过拟合风险，只作为备选展示，不动实盘配置。
- **2026-12-24 正式切换**：模拟焚决改为 `POOL=515450+512890 各 50%`、`TARGET_GROSS=1.0`、无融资，14:50 日度再平衡；旧 `CORE_POOL`/`HIST_CODES` 只用于保留三 ETF 回测审计。切换按当时市价清旧仓、买入新池，权益连续，`meta.strategy_history` 记录切换时点，原账本另备份 `data/sim_dividend_lev.legacy-20261224.json`。展示名仍是「焚决」，三处入口同步副标题为「450/890 各半 · 无杠杆」。
