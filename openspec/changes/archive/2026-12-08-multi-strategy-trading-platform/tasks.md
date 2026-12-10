# Tasks

> 设计假设（对应 design.md Open Questions，均可在配置中调整，不改变架构）：
> - 初始 sleeve 权重默认 **momentum 60%（日动量 20% + 趋势回踩 40%）/ oversold 20% / cash 20%**，配置化，不硬编码。
> - 第一阶段使用 manual/simulated fills；券商 API 在 paper 验证后再评估。
> - 3 年全市场宽度/成分股/停牌数据先做 1.3 探针；不足时缩小回测样本并记录。
> - 短线 momentum v2 明确排除 688/301/ETF；未来独立策略。
> - LLM 默认关闭方向权限，仅作可选标注；A/B 未通过不启用。
> - `tushare-data` 已安装为全局研究 skill（`C:\Users\Administrator\.claude\skills\tushare-data`），只用于自然语言研究问答；生产数据走 `dss/data_layer` 的批量仓，不把 skill 当运行时依赖。

## 1. 冻结与迁移准备

- [x] 1.1 将 `TRADING_MODE` 设为 `off`，验证 14:30 运行只报告、不写订单/持仓（检查日志与账本无新增）。
- [x] 1.2 备份 SQLite、配置、`openspec/` 与旧 JSON，校验 SHA256；把 v12 的 28 笔有效记录标记为 `swing-legacy`。
- [x] 1.3 按 design D15 数据矩阵逐项验证：3 年全市场日线/宽度（预计算缓存）、daily_basic 市值、suspend_d、limit_list_d、stock_st/namechange、stock_basic 退市、share_float（6000 行上限分段）、disclosure_date（未来日历可能为空）、income_vip/fina_indicator_vip（按 period 批量）、stk_mins（仅 live）、实时宽度限流；产出 `data/reports/tushare_platform_probe.json`，记录可用/降级。
- [x] 1.4 实现批量数据仓 + `TushareBatchClient`/`RateLimiter`/`Cache`：按 trade_date/period/日期区间一次取全市场，落 SQLite/Parquet；验证一天全市场每个数据集只 1 次批量调用，不出现逐股循环。
- [x] 1.5 加调用计数测试：10 只股票 × 10 天的回测不得产生 100 次 `daily` 调用，只能读本地仓；实时宽度每批约 500 只；`stk_mins` 只对持仓/候选。
- [x] 1.6 跑 3 年宽度/因子预计算 dry run（约 750 次/数据集），验证断点续跑、限流退避、失败分段记录。
- [x] 1.7 实现数据关键性分级（关键实时/历史参考/非关键辅助）与 `DataStatus`/`DataUnavailable`/`StaleDataError`；关键数据 `fallback_allowed=False`，单测实时宽度/报价失败时禁止新开仓、不回退 T-1。
- [x] 1.8 把数据状态写入决策审计/运维日报：`as_of/source/is_stale/coverage/data_gap/blocked_by_data`；单测报告能解释“为什么今天没有交易”。

## 2. 领域模型与端口

- [x] 2.1 创建 `dss/domain/`：Instrument、Bar、MarketSnapshot、Signal、OrderIntent、Position、Sleeve、Trade、StrategyMetadata、Horizon；纯数据/规则，单测无 I/O。
- [x] 2.2 定义 `dss/ports/`：MarketDataPort、BrokerPort、LedgerPort、CalendarPort、ClockPort、StrategyRepository、LLMPort、NotifierPort；每个 port 有 fake adapter 契约测试。
- [x] 2.3 把现有 Tushare/SQLite/Feishu 适配器包装为 ports 实现，旧调用路径保持可运行；集成测试通过。
- [x] 2.4 加依赖规则检查（domain/application 不得 import adapters/tushare/sqlite），用测试或 import-linter 验证。
- [x] 2.5 建 application 用例骨架：RunDailyCycle、GenerateSignals、AllocateCapital、ReviewPositions、ExecuteOrders、ProduceReports、RunBacktest；单测编排顺序与失败隔离。
- [x] 2.6 建立目标包布局与 README，验证文件存在且旧入口仍可 import。
- [x] 2.7 实现 `TradingKernel`（进程内 event bus、clock、market data、order service、ledger、risk、registry）与 `bootstrap.py`；验证 backtest/paper 只换 adapter、同一策略代码可运行。
- [x] 2.8 实现 UnitOfWork + SQLite WAL + fills 追加/positions/NAV 派生；验证并发/事务回滚与账本一致性。
- [x] 2.9 实现 config_hash 与策略 manifest 绑定；验证配置变更可审计、不可静默漂移。

## 3. 策略契约与注册表

- [x] 3.1 实现 `StrategyMetadata` 校验（strategy_id/horizon/universe/regime/risk/capital weight/max hold/benchmark/version）；单测缺失、非法、重复。
- [x] 3.2 定义 `Strategy` Protocol 与 Signal/StrategyReview；fake strategy 通过契约测试。
- [x] 3.3 实现 StrategyRegistry（register/enable/disable/version）；单测停用不调度、单策略异常不影响其他策略。
- [x] 3.4 实现 global + per-strategy 配置加载与校验；策略风险超过全局上限时拒绝/裁剪，测试覆盖。
- [x] 3.5 加策略隔离测试：策略无法直接访问 Tushare/SQLite/broker/其他策略状态。
- [x] 3.6 建策略契约测试套件（元数据、universe、signal、risk/execution、T+1/费用、报告、backtest/paper）；fake 策略通过/失败用例。
- [x] 3.7 实现显式 manifest（id/version/class/config schema/universe/frequency/sleeve/enabled）与启动校验；单测缺字段/版本冲突。
- [x] 3.8 加 port 契约测试：用录制 fixture 验证 fake adapter 与真实 adapter 行为一致（行情/订单/账本/时钟）。

## 4. 账本 v3 与执行

- [x] 4.1 迁移 schema v3：positions/orders/fills/decisions/equity_snapshots 增加 strategy_id/sleeve_id；orders 增加 client_order_id 唯一索引、cum/leaves/avg_px；迁移测试通过。
- [x] 4.2 回填 legacy 记录到 `swing-legacy`，校验 28 笔有效记录的数量与 P&L 与基线一致。
- [x] 4.3 实现 client_order_id 幂等与部分成交状态机；单测网络重试不新增订单、部分成交 cum/leaves 正确。
- [x] 4.4 实现共享账户子账本（按 sleeve 的虚拟 cash/position）；单测 sleeve A 卖出不影响 sleeve B。
- [x] 4.5 T+1 按 position/strategy 校验；单测同一股票不同 sleeve、不同 entry date 的行为。
- [x] 4.6 费用/滑点按 strategy/sleeve 归属；单测分策略费用之和等于账户总费用。

## 5. 组合、sleeve 与组合风险

- [x] 5.1 实现 Sleeve 模型与 PortfolioAllocator（权重/现金缓冲/再平衡）；单测权重超 100%、现金不足。
- [x] 5.2 实现 sleeve + 账户风险预算与 fixed fractional 定仓；单测超限缩减/拒绝。
- [x] 5.3 实现跨策略同票集中度、行业集中度、相关性合并；单测高相关 sleeve 合并约束与压力测试。
- [x] 5.4 实现分层 kill switch（账户/sleeve/标的），reduce-only/halt/人工恢复；单测触发与恢复。
- [x] 5.5 实现资金竞争优先级（风险调整信号强度 > 权重 > strategy_id）；单测资金不足时的确定性分配。
- [x] 5.6 实现合并 + 分 sleeve 报表；验证合并净值 = 各 sleeve 净值 + 现金。

## 6. Regime policy 框架

- [x] 6.1 实现共享 RegimeService（MA5/10/20/60/120、斜率、今日实时宽度、5/10 日 EMA 宽度、breadth thrust、波动、涨跌停家数）；3 年宽度从批量仓预计算/缓存（约 750 次/数据集），不逐股调用；单测缺失/过期 fail-closed、无未来数据。
- [x] 6.2 定义 RegimePolicy 协议与每策略配置；单测策略未声明 policy 不得启用。
- [x] 6.3 实现 momentum 的 strategic/tactical/rebound policy；单测 11/27 型“宽度 96% 但仍 downtrend”与 rebound 小仓。
- [x] 6.4 实现 oversold/medium-term policy 骨架；单测 crisis 禁止开仓、不同 horizon 决策不同。
- [x] 6.5 Regime policy 审计与重放：记录输入/阈值/结论/policy 版本，验证相同输入可复现。

## 7. 现有 swing 包装与 shadow

- [x] 7.1 把 `SwingOrchestrator` 包成 `MomentumSwingStrategy` + adapters，行为不变；旧测试全过。
- [x] 7.2 在 swing 池/报告/记录器传播 strategy_id/sleeve_id；单测订单/持仓/报告字段完整。
- [x] 7.3 运行 shadow：新旧路径同时跑，比较信号/订单/持仓/绩效差异，输出对照报告。
- [x] 7.4 清理 `SwingTradePlan` 死代码或接入 sizing；验证报告显示仓位/风险预算。
- [x] 7.5 把 14:30 cron 切到平台入口（先 dry-run），验证 report/账本/告警一致。
- [x] 7.6 加反模式检查：策略不得 import adapters/Tushare/SQLite、不得共享可变全局、不得有 `if backtest` 双代码路径；CI 测试失败即阻断。

## 8. Momentum swing 双引擎

- [x] 8.1 实现 momentum 族 universe policy（主板、排除 ST/301/688/8/上市<6 月/20 日成交额<1 亿/市值最低 30%/停牌/涨停；财报与解禁窗口）；单测排除与漏斗；`disclosure_date` 未来日历为空时记录 `data_gap` 并降级到 `ann_date`/实际公告窗口，不得声称执行 ±3 日。
- [x] 8.2 实现战略分 0–100（MA60/MA20/宽度/波动/涨跌停）与 10 日 EMA breadth thrust；单测“单日 96% 但无 thrust 不得满仓”。
- [x] 8.3 实现 `momentum-daily-v1`（池内前 10%、量>1.5×、收盘上 30%、非涨停；14:30/次日开盘；次日收盘前退出；-2%/1 ATR 止损；+2–3%/1.5–2 ATR 目标）；单测 T+1 与跳空。
- [x] 8.4 实现 `trend-pullback-v1`（MA20>MA60、回踩 MA5/10、RSI6 30–45、止跌阳线；1.5 ATR/swing low 止损；2R/前高目标；+1R 保本；MA10 跟踪；10 日时间止损）；单测。
- [x] 8.5 实现退出与隔夜风险：硬止损、时间止损、移动止盈、盈利转亏损；14:30 买入按隔夜跳空折算仓位，首道止损次日生效；单测。
- [x] 8.6 实现 sizing/组合约束：0.5% 单笔、3–5 只、组合 heat 2.5%、单行业 2 只、≤1/4 Kelly、禁止加仓摊薄；单测。
- [x] 8.7 跑 3 年 + 1 年 walk-forward、100–200 笔、成本 0.2%–0.4% 并做 2 倍压力、DSR/PBO、MFE/MAE；回测只读本地批量仓，不逐 bar 调 Tushare；负期望停止。
- [x] 8.8 momentum 策略族接入平台 `paper` 模拟/参考运行与偏差记录（取消 8 周等待硬约束；持久化每日信号、模拟成交、费用与净值供按日复盘迭代；真实券商 `live` 保持禁用）。

## 9. Oversold reversal v1

- [x] 9.1 实现 oversold metadata/universe/独立 sleeve（主板、排除 ST/301/688/8/上市<1 年/流动性不足）；单测隔离。
- [x] 9.2 实现 setup：RSI(2)<10/BIAS(20)<-2σ/布林下轨 + 恐慌宽度 + 放量 capitulation；单测“下跌中继/跌停链不买”。
- [x] 9.3 实现次日确认入场（RSI 回升/收盘>前日高/反包/长下影缩量；确认日收盘或次日开盘；避免跌停/停牌/无量）；单测。
- [x] 9.4 实现出场（MA5/MA10 或 RSI(2)>60–70；+1R 减半；1.5–2R；信号低点/-1.5 ATR/硬 -5%；3–5 日时间止损；+1R 保本；不追踪止损）；单测。
- [x] 9.5 实现 regime policy（上升趋势急跌/弱市 1/4 战术仓；crisis/跌停链禁止）；单测。
- [x] 9.6 跑 3 年 + walk-forward、100–200 笔、成本 2 倍压力、DSR/PBO、与 momentum 相关性；未过不启用。
- [x] 9.7 oversold/反转策略接入平台 `paper` 模拟/参考运行 + 组合压力测试（取消 8 周等待硬约束；验证同票/高相关/账户-sleeve-标的 kill switch 阻断；真实券商 `live` 保持禁用）。

## 10. 绩效、报告与监控

- [x] 10.1 PerformanceEngine 支持分策略 + 合并账户双口径；单测净值对账、无重复计算。
- [x] 10.2 归因（策略/因子/行业/持有期）与费用/滑点拆分；报告字段完整。
- [x] 10.3 日报/周报增加策略维度（每策略 + 合并 + 现金 + 告警）；验证内容。
- [x] 10.4 监控告警：策略异常、风险触发、相关性/集中度、数据过期、paper/回测偏差；单测。
- [x] 10.5 配置 Feishu 日报/周报投递；验证送达（沿用现有 cron 机制）。

## 11. 组合回测与上线门槛

- [x] 11.1 组合回测：sleeve 权重/现金/再平衡/相关性；单测合并净值与分策略一致。
- [x] 11.2 每策略门槛 + 组合门槛（≥100–200 笔、扣费后期望、回撤、t/DSR/PBO、成本 2 倍压力、paper）；未达标拒绝 live。
- [x] 11.3 试验登记表与 DSR/PBO/family-wise 校正；单测试验计数与报告，禁止只报最优参数。
- [x] 11.4 更新 live checklist 与回滚演练；验证备份恢复/策略停用/全局 kill。

## 12. 迁移、退役与文档

- [x] 12.1 平台与旧路径 shadow 对照及桥接等价性验证（输出新策略 vs legacy 差异报告，并验证 `MomentumSwingStrategy` 桥接路径在平台内核下信号/复核一致性，取消长周期等待硬约束）。
- [x] 12.2 切换平台入口为默认；验证回滚到旧路径。
- [x] 12.3 退役旧 `SwingOrchestrator`/Swing 专用池（保留只读导出）；测试全绿。
- [x] 12.4 更新 README/AGENTS/运维文档与架构图；验证链接与命令可执行。
- [x] 12.5 写架构决策记录（ADR）：模块化单体/六边形、策略契约、sleeve/风险预算、账本 v3、回测偏差；验证与 design.md/代码一致。
