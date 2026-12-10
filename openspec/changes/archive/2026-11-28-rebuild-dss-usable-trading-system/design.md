## Context

当前 DSS 是一个以 LLM 为决策中心、以 JSON 文件为状态、以 14:30 定时任务为入口的单机系统。实盘 27 笔记录暴露的不是单点 bug，而是架构错位：评分/风控使用 T-1 日线、成交使用实时价；买入 LLM 拿不到 OHLCV 却被提示词推向 BUY；止损只是参考值；选股池按接口顺序截断；没有仓位与 regime 闸门；记账没有仓位 ID、没有成交回报、没有费用。现有 5+1 层（data / analysis / llm_analyst / decision / optimization / interface）可以保留为模块边界，但决策权、数据时点、账本与验证方式需要重构。

约束：A 股 T+1、主板 10%/创业板与科创板 20%/ST 5% 涨跌停、Tushare 接口限流、WSL 单机 + cron、Python 生态、真实资金、必须可审计可回滚。见 `proposal.md` 了解动机；行为契约见 `specs/`。

## Goals / Non-Goals

**Goals:**

- 规则引擎掌握买卖、止损、仓位与 regime 闸门；LLM 降级为可选标注器，默认不参与方向决策。
- 全链路单一价格时点：评分、风控、LLM、成交、绩效使用同一个 `as_of` 快照。
- 以 `position_id` 为核心的账本：决策、委托、成交、费用、滑点、持仓、绩效可追溯。
- 回测、纸面、实盘共用同一套规则与执行模型；没有样本外正期望不上线。
- 分阶段迁移，保留现有数据与可回滚路径；迁移期间默认 `TRADING_MODE=off`。

**Non-Goals:**

- 不承诺策略盈利，不把“系统能跑”当成“策略有效”。
- 不做日内高频、杠杆、期权、做空；不改变兆易等长线仓的独立决策。
- 不在本阶段接入券商自动下单；先支持人工成交回填与模拟成交，接口层预留。
- 不继续优化旧“热榜尾盘”链路；将其隔离为研究模块。

## Decisions

### D1. 规则引擎优先，LLM 只做标注

**决策**：买卖方向、止损、时间止损、移动止盈、仓位、regime 闸门全部由确定性规则计算；LLM 输出仅作为 `annotations`（新闻、事件、风险提示、解释），不进入方向判定。

**理由**：27 笔样本里 LLM 买入判定与收益相关约 -0.08；买入端在“无日线数据”下仍输出 BUY；卖出端 16/27 为 TIE 且平均 -2.50%；LLM 失败时方向回退不保守。规则引擎可复现、可审计、可回测。

**备选**：换更强模型/更多 Agent 辩论。否决：不解决负期望与数据错位，且不可复现、成本更高。若未来要用 LLM，必须先通过增量价值回测（见 D10）。

### D2. 单一市场快照（MarketSnapshot）与合成今日 bar

**决策**：新增 `MarketSnapshot`，字段至少包含 `as_of`、`trade_date`、`source`（realtime/daily/minute）、`adjustment`（qfq/hfq/none）、`is_intraday`、`bars`（含今日合成 bar）、`breadth`、`index_state`。所有消费者（评分、风控、LLM、执行、绩效）只读同一个快照。

盘中 14:30 运行时，用实时 OHLC 合成“截至 14:30 的今日 bar”，追加到历史日线之后；历史日线明确标注为 T-1。禁止再把 T-1 收盘写成“最新价/今日涨跌幅”。

**理由**：000430 的 -8.42% 被 LLM 当成“陈旧价格”、301660 用 11/18 的破位理由卖在 11/19 的反弹，根因都是同一份数据在不同模块有不同时点。

**备选**：只在收盘后运行、次日开盘执行。可行，但改变策略节奏；保留为配置项 `DECISION_TIMING=close|intraday`，默认先用 `close` 做回测基线，再评估 `intraday`。

### D3. 账本从 JSON 迁移到 SQLite，JSON 只做导出

**决策**：用 SQLite（复用 `Config.DB_PATH`）保存 `positions`、`orders`、`fills`、`decisions`、`equity_snapshots`、`data_snapshots` 六张表。`swing_pool.json` 降级为导出视图；迁移脚本把现有 27 笔记录导入并标注 `legacy=true`、`duplicate_of`、`missing_fill`。

核心字段：`position_id`（UUID）、`ts_code`、`side`、`status`（decision/ordered/partial/filled/closed/cancelled）、`decision_price`、`order_price`、`fill_price`、`fill_qty`、`fees`、`slippage`、`stop_price`、`target_price`、`highest_price`、`hold_days_trading`、`entry_date`、`exit_date`、`strategy_version`、`rule_version`、`data_as_of`、`created_at`、`updated_at`。

**理由**：重复入池、`execute_sell` 删除全部只记一条、`hold_days` 按日志条数、池文件损坏静默返回空池，都是 JSON 状态无主键/无事务/无幂等导致的。SQLite 提供事务、唯一约束、可查询的绩效归因。

**备选**：JSONL 追加 + 文件锁。否决：查询与幂等仍要手写，且无法原子地更新持仓与账本。

### D4. 全市场横截面选股

**决策**：每个交易日从 `stock_basic` + `daily`/实时快照构造全市场表，先硬过滤（ST、退市、停牌、上市天数、价格、流动性、板块），再计算因子（趋势、动量、量能、风险、流动性），横截面标准化/分位化，按配置排序键取前 N。记录漏斗计数。默认排除 301/688/8；若开启，使用独立涨跌停/止损/仓位规则。

**理由**：现有 `screen(limit=100)` 按接口顺序截断，27 笔中 21 笔是 000xxx，评分 ≥90 的 16/23 笔与收益相关 -0.08。选股必须先“看全市场”，再“排序”，再“截断”。

**备选**：继续用热榜。否决：热榜是旧尾盘策略的输入，且等于追涨；若要保留，作为独立研究模块，不进入 swing 实盘。

### D5. Regime 状态机与敞口缩放

**决策**：用指数 MA20/MA60、MA20 斜率、市场宽度（上涨家数占比/中位数收益）、波动率构造四档 regime；每档映射 `max_gross_exposure`、`max_positions`、`allow_new`、`stop_tightening`。数据缺失按 `crisis` 处理。每日记录输入与结论。

**理由**：市场评分 36.3/45.1 仍开仓；9 月 6 笔全亏、合计 -23.40%；市场分只占综合评分 10%，起不到闸门作用。

**备选**：只用市场评分阈值。否决：评分是同步/滞后指标，且与收益相关仅 +0.09；需要趋势+宽度+波动的组合。

### D6. 风险状态机：硬止损、时间止损、移动止盈

**决策**：每个持仓维护一个风险状态机，按“盘中价格更新 + 收盘确认”两条路径检查：
- 硬止损：`price <= stop_price` → 生成卖出订单；LLM 不得否决；跌停/跳空记录实际成交/未成交。
- 时间止损：`hold_days_trading >= max_hold` 且 `unrealized_pnl < min_profit` → 退出。
- 移动止盈：`max_profit >= trailing_activate` 且 `drawdown_from_high >= max_profit / 3` → 卖出/减仓。
- 盈利转亏损：曾浮盈 ≥ 阈值、现回到成本线以下 → 优先退出。

风险状态机的输出是 `OrderIntent`，不是“提示”；LLM 只能附加 `annotations`。

**理由**：000430 在 -7% 到 -8.4% 的 CRITICAL 区间仍被 HOLD，最终 -9.90%；000429 峰值 +5.65% 回吐到 -7.18%；301680 -9.23%。现有 `FRESH_ANALYSIS` 触发类型让风险经理的止损矩阵永远不激活。

**备选**：只做收盘检查。否决：A 股 T+1 与跳空使收盘检查太晚；至少盘中 14:30 + 收盘两次检查。

### D7. 风险预算定仓

**决策**：`shares = floor(equity * risk_per_trade / max(entry - stop, min_tick))`；再按单票上限、行业上限、总敞口上限、相关性上限裁剪。`SwingTradePlan` 的“1/当天入选数”废弃。

**理由**：现有 `MAX_POSITION_PCT` 未使用，`SwingTradePlan` 是死代码；用户没有仓位建议，账户风险不可控。

**备选**：等权 1/3。否决：不同波动率的股票等权会导致风险不等；按止损距离定仓更接近风险平价。

### D8. 绩效引擎以成交账本为唯一来源

**决策**：`PerformanceEngine` 从 `fills` + `equity_snapshots` 计算资金曲线、最大回撤、基准超额、已实现/未实现、费用/滑点、按因子/行业/持有期归因、t 统计。所有对外报告只引用该引擎。禁止 `sum(pnl_pct)`、窗口最高价、只算已平仓。

**理由**：现有 `cumulative_pnl` 是简单相加，-65.28% 被误读为账户亏损；旧尾盘 65% 胜率是窗口最高价，实际开盘胜率 31.6%。

### D9. 回测与实盘共用规则/执行内核

**决策**：事件驱动回测器按交易日/分钟推进，复用 D5/D6/D7 的规则引擎与 D4 的选股；成交模型包含 T+1、涨跌停、停牌、费用、滑点、复权；支持 walk-forward 与参数冻结。回测输出与实盘使用同一 `PerformanceEngine`。

**理由**：现有“反馈闭环”只优化旧尾盘权重，且用未复权价格/窗口最高价；swing 没有回测。没有统一内核，回测与实盘必然两张皮。

### D10. LLM 治理：可选、可关、可计量

**决策**：LLM 默认关闭方向权限；若启用，输入必须含真实 OHLCV/当前价/regime/持仓成本，输出必须是带证据引用的结构化标注；记录模型、提示词版本、原始输出。任何 LLM 参与必须能通过 A/B 回测证明增量价值，否则移除。

**理由**：当前模型是 `deepseek-v4-flash`，输入缺 OHLCV，提示词偏多，格式校验不校验事实；继续把 LLM 当决策者是在给系统增加不可复现的噪声。

### D11. 迁移与运行模式

**决策**：新增 `TRADING_MODE=off|shadow|paper|live`。迁移顺序：off（冻结）→ shadow（只读跑新规则，不下单）→ paper（模拟成交）→ live（小资金）。每个阶段有进入/退出条件；旧 JSON 保持只读，SQLite 双写校验后再切换。回滚：`TRADING_MODE=off` + 恢复备份。

## Risks / Trade-offs

- [规则过拟合] → walk-forward、样本外、参数冻结、上线后变更审批；不因短期回撤调参。
- [硬止损被跳空/跌停穿透] → 接受真实滑点，记录未成交，次日优先处理；不用“已跌过头”当持有理由。
- [SQLite 迁移丢历史] → 备份 + 迁移校验 + 双写 + `legacy` 标记；切换前不删除旧 JSON。
- [减少交易/现金拖累] → 接受现金是仓位；用基准和风险调整收益评估，不用交易频率评价。
- [LLM 移除后失去新闻 edge] → 先做 A/B，只有可计量的增量才保留；LLM 仍可作为标注器。
- [Tushare 限流/数据缺失] → 缓存、重试、fail-closed；数据缺失时禁止新开仓，不静默降级。
- [人工干预破坏风控] → 硬止损不可覆盖；人工操作必须记录来源与原因；kill switch 优先。
- [回测乐观] → 保守成交假设、费用/滑点、不用未来数据、不按窗口最高价。

## Migration Plan

1. **冻结与对账**：停止新开仓；备份 `data/swing/*`；用券商对账单核对 27 笔真实成交、费用、仓位；标记幽灵/重复/缺失记录。
2. **账本迁移**：建 SQLite schema；导入现有记录（`legacy=true`）；双读校验；补 `position_id` 与 `missing_fill` 标记。
3. **数据快照层**：实现 `MarketSnapshot` 与合成今日 bar；shadow 模式运行，比较新旧价格/信号差异，不生成订单。
4. **规则引擎**：实现 regime、选股、风险状态机、仓位；shadow 运行至少 20 个交易日，记录差异。
5. **回测/纸面**：事件驱动回测 + 费用/滑点/T+1；paper 运行至少 8 周；与回测对比。
6. **小资金实盘**：达到上线门槛后，`TRADING_MODE=live` 且单笔风险 ≤0.5%；每周复核；触发 kill 条件立即回 off。
7. **回滚**：任何阶段可 `TRADING_MODE=off`；旧 JSON 只读保留；SQLite 备份可恢复；不执行不可逆 schema 变更。

## Open Questions

- 券商接口：第一阶段用人工成交回填/模拟成交，是否需要 QMT/券商 API 自动下单？可在纸面验证后决定，不影响 specs。
- 数据预算：Tushare 档位是否支持全市场分钟/复权批量？若不足，是否降级为日线 + 收盘决策？需在实现前确认，但不改变行为契约。
- 策略前提：动量追涨 vs 回调/均值回归，哪一类在样本外有正期望？由回测决定；specs 只约束“如何选、如何控风险”，不预设方向。
- 301/688 是否保留：默认排除；若未来开启，使用独立规则，不影响当前 specs。
