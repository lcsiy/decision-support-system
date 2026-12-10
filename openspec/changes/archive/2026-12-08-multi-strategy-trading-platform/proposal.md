## Why

v12 短线系统已归档，但它是一个**单策略系统**：`SwingOrchestrator`、`SwingScreener`、`SwingPool`、`SwingReport` 把“短线动量”的假设写进了编排、选股、持仓与报告。下一步要加**超跌抄底**（同为短线、逻辑相反），未来还要加**1–2 月中长线**；如果继续复制一套 `Swing*`，会得到多个互不相通的单体，共享的数据、执行、风控、账本、绩效无法统一，组合级风险也无法计算。

调研证据还表明：26 笔样本的胜率 95% 区间约 13%–49%，与抛硬币无法区分；A 股日频动量大约只持续 1–2 天，周/月频转为反转；14:30 买入还要承担 T+1 的负隔夜收益；单日 96% 宽度不是 breadth thrust。当前“1–10 天持有 + 14:30 追强”的设计与信号衰减不匹配，因此平台化和短线策略重构必须同时做。

本 change 的目标是把系统演进为**多策略交易平台**：共享行情/执行/风控/账本/绩效，策略以插件形式接入；当前短线策略改为第一个插件，并给出短线 v2 的明确设计；超跌抄底作为第二个插件设计；中长线作为未来 horizon 预留。平台不能被锁死在短线，也不能为了多策略而过度抽象。

## What Changes

- **BREAKING** 引入 `Strategy` 插件契约：策略声明 `strategy_id`、horizon、股票池、regime policy、风险画像、资金权重、最大持有期与评估基准；策略只通过 `MarketSnapshot`/`PortfolioView`/ports 读取数据，不得直接依赖 Tushare、SQLite、broker 或另一个策略的状态。
- **BREAKING** 引入组合与 sleeve：账户按策略分配资金与风险预算；订单、持仓、成交、决策、绩效全部携带 `strategy_id`/`sleeve_id`；共享账户做虚拟子账本，避免一个策略“平掉”另一个策略的仓位。
- **BREAKING** `market-regime` 从“全局 MA60/MA20 闸门”改为“共享特征 + 每策略 regime policy”：短线用战略层+战术层+rebound，中长线用更慢的 MA60/MA120/估值；共享风险引擎负责执行，不把某一策略的阈值写死为全局规则。
- 新增 `strategy-platform`：策略协议、元数据、注册表、生命周期、每策略配置、失败隔离、策略契约测试。
- 新增 `portfolio-allocation`：sleeve 资金权重、风险预算、总敞口/单票/行业/相关性上限、跨策略集中度、全局 kill switch、合并报表。
- 新增 `strategy-momentum-swing`：短线动量族拆为两个可独立启用的实例——`momentum-daily-v1`（1–2 天、14:30/次日开盘入场、次日退出）与 `trend-pullback-v1`（3–10 天、回踩 MA5/MA10 确认）；单日 96% 宽度不等于 breadth thrust；退出端先修，回测至少 100–200 笔、成本 2 倍压力。
- 新增 `strategy-oversold-reversal`：超跌抄底 v1 的 setup（RSI(2)/BIAS/布林下轨 + 恐慌宽度 + 放量 capitulation）、次日确认入场、MA5/MA10 或 RSI 止盈、-1.5 ATR/硬止损、3–5 天时间止损；作为第二个策略插件。
- 修改现有能力：`market-regime`、`risk-management`、`trade-execution`、`performance-measurement`、`stock-selection`、`decision-governance`、`backtest-validation`，增加策略感知/组合级行为；`data-quality` 保持不变。
- 数据层：批量优先的本地数据仓（按 `trade_date`/`period` 一次取全市场，回测/信号读本地），每 API 独立限流/缓存/断点续跑；`tushare-data` 作为全局研究 skill，不作为生产运行时依赖。
- 迁移：把现有 swing 包成 `MomentumSwingStrategy`，先跑通平台入口，再逐步退役旧 `SwingOrchestrator`（保留只读导出与一键回滚）。
- 账本 schema v3：`positions/orders/fills/decisions/equity_snapshots` 增加 `strategy_id`/`sleeve_id`；旧 28 笔有效记录归入 `swing-legacy`。
- 运行与验证：当前系统未接入真实券商自动下单，默认以 `paper`（每日决策参考 + 模拟成交落账本 v3）模式直接投入日常使用并保留每日交易结果，不设 8 周纸面等待或长周期冻结硬约束，后续基于每日落盘记录持续迭代；真实券商自动实盘（`live`）保持禁用并受回测与券商适配门槛约束。

## Capabilities

### New Capabilities

- `strategy-platform`: 策略协议、元数据、注册表、生命周期、隔离边界、每策略配置、契约测试。
- `portfolio-allocation`: sleeve、资金权重、风险预算、跨策略敞口/相关性、全局 kill switch、合并报表。
- `strategy-momentum-swing`: 短线动量族双引擎（日动量 1–2 天 + 趋势回踩 3–10 天）的股票池、regime、入场、出场、仓位与评估。
- `strategy-oversold-reversal`: 超跌抄底 v1 的 setup/确认/出场/regime/仓位与评估（第二个策略插件）。

### Modified Capabilities

- `market-regime`: 增加“每策略 regime policy”；共享特征与执行，但不再全局硬编码 MA60/MA20。
- `data-quality`: 增加“关键数据 fail-closed / 非关键数据显式降级”的分级；实时报价/宽度/指数/交易日历/交易状态失败时禁止新开仓，**不回退 T-1**。
- `risk-management`: 增加“组合级多策略风险”；sleeve 风险预算、跨策略相关性/集中度、分层 kill switch。
- `trade-execution`: 订单/持仓/成交/决策增加 `strategy_id`/`sleeve_id`；T+1 与费用按仓位/策略归属。
- `performance-measurement`: 增加“按策略归因 + 合并账户”双口径；每策略基准与贡献。
- `stock-selection`: 增加“策略专属股票池”；共享筛选流水线，但 universe policy 由策略定义。
- `decision-governance`: 审计与 LLM 证据按策略隔离；重放按策略/版本。
- `backtest-validation`: 增加“每策略门槛 + 组合门槛”；资金分配与相关性回测。

## Impact

- **代码**：新增 `dss/domain/`、`dss/application/`、`dss/ports/`、`dss/adapters/`、`dss/strategies/`；现有 `dss/interface_layer/swing_orchestrator.py`、`dss/decision_core/swing_*` 先包成 `MomentumSwingStrategy`/adapter；`dss/risk_management/`、`dss/ledger/`、`dss/performance/`、`dss/backtest/`、`dss/governance/` 扩展为策略感知；`dss/config.py` 拆为 global + per-strategy 配置。
- **数据**：SQLite schema v3（`strategy_id`/`sleeve_id`）；现有 28 笔有效 legacy 记录归入 `swing-legacy`；per-strategy 日报/绩效；旧 `swing_pool.json` 只读导出。
- **接口**：Tushare 数据适配器保持不变；broker 仍先支持 manual/simulated fills；Feishu 报告增加策略维度；14:30 cron 改为平台入口。
- **系统**：策略注册/启停、组合资金分配、组合 kill switch、策略级与组合级回测/paper、监控告警。
- **非目标**：不做微服务；不在本阶段接券商自动下单（`live` 保持禁用）；不承诺策略盈利；不把 688/301/ETF 纳入短线 v2；不设长周期时间冻结阻止日常 `paper` 参考运行。
