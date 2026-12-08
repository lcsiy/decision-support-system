## Context

v12 已归档，现有代码是一个可运行的单策略短线系统：`SwingOrchestrator` 是编排核心，`SwingScreener`/`SwingPool`/`SwingReport` 绑定“14:30 动量”假设；`ledger`、`risk_management`、`performance`、`backtest`、`governance` 已经模块化，但仍以“单策略、单账户、单套阈值”为前提。下一步要接超跌抄底（逻辑相反）和未来 1–2 月中长线，因此需要在不重写数据/执行/账本的前提下，把“策略”变成可插拔的一层。

约束：单用户、WSL 单机、cron、SQLite、Python、A 股 T+1/涨跌停/整手/费用、真实资金、必须可审计可回滚。见 `proposal.md` 了解动机；行为契约见 `specs/`。

## Goals / Non-Goals

**Goals:**

- 模块化单体 + DDD 限界上下文 + 六边形端口/适配器；策略插件化，共享 data/execution/risk/ledger/performance。
- 账户按 sleeve 分配资金与风险；`strategy_id`/`sleeve_id` 贯穿订单、持仓、成交、决策、绩效。
- Regime 变成“共享特征 + 每策略 policy”，短线支持战略/战术/rebound，中长线支持更慢的 MA60/MA120。
- 当前 swing 作为第一个策略插件平滑迁移；短线 v2 与超跌 v1 有明确行为契约。
- 每个策略独立回测与风控配置，日常以 `paper`（决策参考 + 模拟账本持久化）直接投入使用并按日复盘迭代；真实券商自动下单（`live`）保持禁用。

**Non-Goals:**

- 不做微服务、不引入分布式事务/消息中间件；单机模块化单体足够。
- 本阶段不接券商自动下单；先 manual/simulated fills，接口预留。
- 不保证策略盈利；不因“多策略”而降低风控标准。
- 不把 688/301/ETF 纳入短线动量 v2；未来单独策略/规则。
- 不做大爆炸重写；不改变现有 Tushare 数据适配器的外部契约。

## Decisions

### D1. 模块化单体 + DDD + 六边形，不选微服务

**决策**：单个 Python 进程/仓库，内部按 DDD 限界上下文拆分；领域核心不依赖 Tushare/SQLite/LLM/飞书，通过 ports & adapters 连接外部。

**理由**：单账户、低频（日频/14:30）、单机 WSL/cron；微服务会引入部署、发现、分布式事务、跨服务对账的复杂度，换不来收益。模块化单体保留清晰边界，未来真需要再拆。六边形/DDD 让策略只依赖领域模型和端口，新增策略不改共享内核。

**备选**：微服务/事件总线；否决：规模不匹配。纯分层单体；否决：策略仍会渗透到 data/execution，重演 `SwingOrchestrator` 巨类。

### D2. 限界上下文与依赖规则

**上下文**：Market Data、Strategy、Portfolio & Risk、Execution、Accounting & Performance、Governance & Ops、LLM Advisory。

**依赖规则**：
- `domain` 只含纯实体/值对象/事件，无 I/O；
- `application` 用例依赖 `domain` + `ports`，不依赖具体 adapter；
- `adapters` 实现 `ports`（Tushare、SQLite、Feishu、DeepSeek、Clock）；
- `strategies` 只依赖 `domain` + `ports`，不直接 import `adapters`/`interface_layer`；
- `risk`/`execution`/`accounting` 是共享内核，策略不能绕过。

**理由**：多策略共享内核，策略隔离；测试可用 fake adapters，回测与实盘共用 application/domain。

### D3. Strategy 插件契约与注册表

**决策**：`StrategyMetadata`（strategy_id、horizon、universe policy、regime policy、risk profile、capital weight、max hold、benchmark、version）+ `Strategy` 协议（build_universe / generate_signals / review_position / plan_exit）。策略只接收 `MarketSnapshot`、`PortfolioView`，输出 `Insight`/`Signal`/`StrategyReview`；**策略不直接下单/不持有 broker**。`PortfolioConstruction` 把 Signal 转为目标仓位，`RiskEngine` 做 pre-trade 校验，`ExecutionService` 再转 OrderIntent。

**注册表**：每个策略有显式 `manifest`（id、version、class、config schema、universe、frequency、sleeve、enabled），启动时校验；register/enable/disable/version；停用不调度；单策略异常不中止其他策略；每策略配置 global + per-strategy；契约测试（元数据、universe、signal、risk/execution、T+1/费用、报告、backtest/paper）。

**理由**：这是多策略的核心 seam。LEAN 的 Alpha → PortfolioConstruction → Risk → Execution、Nautilus 的 Trader/Strategy + Portfolio + RiskEngine 都证明“策略只产信号、组合与执行独立”是可维护的边界。策略隔离让动量与超跌可以共用数据/执行/账本，但不互相污染；契约测试防止“新策略绕过风控”。

**备选**：继承 `SwingOrchestrator`；否决：策略逻辑会继续堆进编排器。函数回调；否决：缺少元数据/生命周期/配置/测试契约。策略直接 buy/sell；否决：策略会绕过组合与风控。

### D4. 组合、sleeve 与风险预算

**决策**：账户按 sleeve 分配资金权重与风险预算；每个 sleeve 有虚拟 cash/position/P&L；订单/成交带 `sleeve_id`。资金分配：
- 先留 5%–10% 现金缓冲（费用、整手、T+1）；
- 其余按风险预算（而非等额现金）分配，sleeve 风险贡献 ≤40%；
- 单笔风险默认 0.5% 权益，`size = 风险金额 ÷ 止损距离`；组合 heat 默认 ≤2.5%，单行业 ≤2 只；
- 仓位上限用固定分数或 ≤1/4 Kelly，禁止全凯利；参数不确定性写入风险预算；
- 每周/月再平衡，不因单日信号改权重；
- 跨策略同票按合计市值算集中度；相关性 >0.7 的 sleeve 合并风险；
- 资金竞争按“风险调整后信号强度 > sleeve 权重 > strategy_id 字典序”确定性分配。

**理由**：共享一个券商账户时，最大的风险不是单策略，而是“两个策略同时满仓、同向、同票”。虚拟子账本 + 组合风险预算 + 相关性约束是业界通行做法；固定分数定仓（单笔风险=权益×f，股数=风险金额÷止损距离）比等权更稳。

**备选**：每个策略独立账户；否决：资金无法共享、对账复杂。只按名义权重；否决：不同波动率策略的风险贡献会失衡。

### D5. Regime：共享特征，策略 policy

**决策**：`RegimeService` 只计算共享特征（指数 MA5/10/20/60/120、斜率、今日实时宽度、5 日/10 日 EMA 宽度、breadth thrust、波动率、涨跌停家数）；每个策略声明 `RegimePolicy`：
- momentum-swing 族：战略分 0–100（指数>MA60 30、MA20>MA60 20、宽度>45% 20、20 日波动分位<80% 15、涨停>1.5×跌停 15），<40 不开、40–60 半仓、>60 全仓；战术层今日宽度/3/5 日动量/MA10/MA20；rebound 状态（breadth thrust、指数≥+2%、收盘≥MA10/20 → 1 只、1/3 仓、-3% 止损）。**单日 96% 宽度不等于 thrust**，不能直接满仓。
- oversold-reversal-v1：恐慌宽度/超跌指标/止跌确认，允许 range/rebound，不允许 crisis；弱市仅 1/4 战术仓。
- medium-term（未来）：MA60/MA120/估值；**A 股 1–3 个月落在反转区间，不能用短线动量参数直接放大**，方向应是价值/质量/超跌修复。

**理由**：当前 MA60/MA20 是“短线策略的战略层”，不是平台全局规则。把 regime 变成 policy，才能让超跌/中长线用不同时间尺度，同时共享今日宽度/指数特征。宽度必须用当日实时，缺失则 fail-closed；单日宽度是情绪高潮，10 日 EMA breadth thrust 才是趋势确认。

**备选**：全局 regime；否决：会把中长线锁进短线阈值。只按市场评分；否决：评分与收益相关弱，且不表达趋势结构。

### D6. 执行与账本 v3：strategy_id / sleeve_id / 幂等

**决策**：
- `positions/orders/fills/decisions/equity_snapshots` 增加 `strategy_id`、`sleeve_id`；旧 28 笔有效记录归入 `swing-legacy`。
- 订单状态机：decision → ordered → partial → filled/cancelled/rejected；记录 `cum/leaves/avg_px`；fills 追加、`exec_id` 唯一。
- `client_order_id`（strategy:date:seq）唯一；网络重试复用，不生成新单。
- T+1 按 position 的 entry date 校验；同一股票不同 sleeve 的仓位独立；子账与券商总账日终对账。
- 费用拆佣金（含最低 5 元）、印花税（卖出）、过户费、规费、滑点，按 fill/strategy 归属。
- SQLite WAL + UnitOfWork；fills 只追加，positions/NAV 从 fills 派生，策略不得直接写 SQL。
- 每条 order/fill/position 带 `strategy_id`、`sleeve_id`、`strategy_version`、`run_id`；缺少不可归因。

**理由**：当前账本无 strategy_id，无法做多策略绩效；JSON 池的重复/幽灵记录已证明无主键/无幂等不可行。FIX 风格的订单状态与 client order id 是 OMS 的通行做法。

**备选**：继续用 JSON 池；否决：无事务/无 strategy_id/无法对账。每个策略一个 DB；否决：组合风险/绩效无法合并。

### D7. 绩效：分策略 + 合并账户双口径

**决策**：`PerformanceEngine` 同时输出每策略/sleeve 与合并账户的资金曲线、收益、最大回撤、波动、Sharpe/Sortino、费用、基准、归因；每策略用其 horizon 基准；样本统计报告 t、DSR/PBO（如适用），登记参数试验；禁止只报最优参数。

**理由**：多策略后“账户赚了”可能掩盖某个 sleeve 在亏；必须能拆开看贡献与风险。DSR/PBO/多重检验是短线小样本过拟合的必要防线。

### D8. 回测/paper 共用内核，A 股执行偏差显式建模

**决策**：建 `TradingKernel`（进程内 event bus、clock、market data、order service、ledger、risk、registry、bootstrap），回测/paper/live 共用同一 kernel 与同一策略代码，只替换 `MarketDataPort`/`BrokerPort`/`ClockPort` adapter（Nautilus 的做法）。回测事件驱动、逐 bar、含费用/滑点/部分成交/T+1/涨跌停/停牌；禁止前视成交、涨停买入、跌停卖出、复权误用、幸存者偏差；每策略单独回测 + 组合层回测（sleeve 权重/现金/相关性/再平衡）；支持 walk-forward、成本压力、DSR/PBO 与 MFE/MAE 评估。当前系统未接入真实券商自动下单，**取消 8 周 paper / 多日 shadow 等待时间硬约束**：日常直接运行 `paper`（决策参考 + SQLite v3 账本持久化），每日保留信号、模拟成交、持仓与净值供复盘迭代；真实券商 `live` 模式保持 `NotImplementedError` 禁用。

**理由**：向量化回测容易前视；A 股涨停/跌停/T+1/复权是短线回测最常见的五个错误。26 笔样本的胜率 95% 区间约 13%–49%，与抛硬币无法区分；只有扩大样本、同一内核、成本压力，paper/live 才有可比性。

### D9. 配置：global + per-strategy

**决策**：全局配置（账户、数据、执行、费用、LLM、监控）+ 每策略 YAML（metadata、universe、regime policy、entry/exit、risk、capital weight、benchmark）；策略特有阈值不得硬编码；配置校验不得让策略超过全局风险上限；每次运行记录 `config_hash`，策略 manifest 绑定配置 schema。

**理由**：当前 `Config` 的 SWING_* 是全局单策略参数；多策略后继续堆环境变量会不可维护，也无法审计版本。12-factor/LEAN StrategyConfig/Nautilus StrategyConfig 都是分层配置 + 版本化的做法。

### D10. 迁移：先包一层，再抽内核

**决策**：不重写。先把现有 `SwingOrchestrator` 包成 `MomentumSwingStrategy` + adapters，账本加 `strategy_id`（旧记录 `swing-legacy`），在 shadow/paper 下与旧路径对照；再逐步把 screening/regime/exit 抽到策略契约；最后退役旧编排器。

**理由**：v12 的 data/execution/ledger/risk 已经可用，重写风险高；先包一层能最快验证多策略骨架，并保留回滚。

### D11. 目标包布局

```text
dss/
  domain/                # Bar, MarketSnapshot, Insight, Signal, OrderIntent,
                         # Position, Sleeve, Trade, StrategyMetadata, Horizon
  application/           # RunDailyCycle, GenerateSignals, AllocateCapital,
                         # ReviewPositions, ExecuteOrders, ProduceReports, RunBacktest
  kernel/                # TradingKernel, event bus, registry, bootstrap, clock
  ports/                 # MarketDataPort, BrokerPort, LedgerPort, CalendarPort,
                         # ClockPort, StrategyRepository, LLMPort, NotifierPort
  adapters/              # tushare/, sqlite/, feishu/, deepseek/, sim_broker/, clock/
  strategies/
    base.py
    momentum_swing/
      manifest.yaml
      daily_momentum.py
      trend_pullback.py
    oversold_reversal/
      manifest.yaml
    medium_term/         # 未来
  risk/                  # 共享风险、sizing、regime policy、组合构建
  execution/             # 订单/成交/T+1/板块/费用/子账
  accounting/            # 账本、绩效、归因
  governance/            # 审计、监控、审批
  config/                # global.yaml + strategies/*.yaml
  bootstrap.py           # 组合根：按 env 装配 adapter
```

### D12. 研究依据（设计参考）

- FIX 4.4 Execution Report / OrdStatus / CumQty / LeavesQty / ClOrdID / ExecID：https://www.fixtrading.org/standards/fix-4-4/ 、https://www.onixs.biz/fix-dictionary/4.4/msgtype_8_8.html
- 事件驱动回测：https://www.quantstart.com/articles/Event-Driven-Backtesting-with-Python-Part-I/
- Deflated Sharpe / PBO：https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf 、https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf
- 多重检验 t>3：https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2249314
- 波动率目标：https://www.nber.org/papers/w22208
- 风险预算/风险平价：https://www.bridgewater.com/research-and-insights/the-all-weather-story
- 固定分数资金管理：*The Mathematics of Money Management*
- A 股规则：上交所 http://www.sse.com.cn/ 、深交所 https://www.szse.cn/ 、北交所 https://www.bse.cn/ 、中国结算 http://www.chinaclear.cn/
- 交易前风控/kill switch：MiFID II RTS 6 https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32017R0589 、SEC 15c3-5 https://www.sec.gov/rules/final/2010/34-63241.pdf

> 注：以上为设计依据，不构成收益保证；具体阈值需用 DSS 自己的样本外回测校准。

### D13. 短线策略证据与设计含义

金融策略调研（A 股短线/反转/regime）给出以下证据与含义：

- **日动量窗口很短**：A 股日频动量约 1–2 天，周/月频转为反转；1/3/6/12 个月到 5 年均为反转。来源：Gao, Jiang, Xiong & Xiong (2023), NBER w31839 — https://www.nber.org/papers/w31839
- **T+1 负隔夜**：当日买入无法卖出，A 股隔夜收益平均为负；14:30 买入、次日开盘卖是结构性逆风。来源：Qiao & Dam (2020), JFM — https://doi.org/10.1016/j.finmar.2020.100534
- **短期反转不稳定**：最近一日更像动量；反转收益由少数交易日驱动；高波动时反转预期收益上升但流动性撤离。来源：Nagel (2012), RFS — https://doi.org/10.1093/rfs/hhs066 ；Da, Liu & Schaumburg (2014), Mgmt Sci — https://doi.org/10.1287/mnsc.2013.1766
- **动量崩溃**：恐慌/下跌后/高波动中动量崩溃，且与反弹同时发生；趋势过滤器在 V 底必然低仓位。来源：Daniel & Moskowitz (2016), JFE — https://doi.org/10.1016/j.jfineco.2015.12.002
- **宽度 thrust**：Zweig breadth thrust 要求 10 日 EMA 宽度从 <0.40 升到 >0.615；单日 96% 宽度不是 thrust。来源：https://www.mcoscillator.com/learning_center/weekly_chart/zweig_breadth_thrust_signal/
- **止损依赖收益过程**：动量/regime switching 下止损有用；均值回归/随机游走下会降低期望；均值回归不应使用追踪止损。来源：Kaminski & Lo (2014), JFM — https://doi.org/10.1016/j.finmar.2013.07.001
- **过拟合/凯利**：DSR/PBO 校正选择偏差；26 笔胜率 CI 约 13%–49%；全凯利对估计误差极敏感，实务用 1/4 凯利。来源：Bailey & López de Prado (2014) — https://doi.org/10.3905/jpm.2014.40.5.094 ；Bailey et al. (2016) — https://doi.org/10.21314/JCF.2016.322

**设计含义**：
1. 26 笔不能用来调参；先扩到 100–200 笔，再做 walk-forward/DSR/PBO。
2. 短线动量拆成 1–2 天日动量 + 3–10 天趋势回踩两个可独立启用的实例；不把 1–10 天当单一动量。
3. 14:30 买入必须按 T+1/隔夜跳空定仓；1 天持有应测试“次日开盘买/收盘卖”或把首夜跳空计入止损。
4. 单日 96% 宽度不能作为满仓许可；用 10 日 EMA breadth thrust/次日确认。
5. 退出端先修：当前平均峰值 +1.56%、最终 -1.99%，主要漏洞在回吐；均值回归用硬止损+时间止损+目标止盈，不用追踪止损。
6. 1–3 个月中长线不要放大短线动量参数；方向改为价值/质量/超跌修复。

### D14. 架构参考与反模式

**参考**：
- NautilusTrader：TradingKernel（DataEngine/ExecutionEngine/RiskEngine/Portfolio/Trader/MessageBus/Cache），回测/沙盒/实盘共用 kernel，只换 adapter；持仓带 strategy_id。https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/architecture.md
- QuantConnect LEAN：Universe → Alpha(Insight) → PortfolioConstruction(PortfolioTarget) → RiskManagement → Execution；模块可插拔。https://www.quantconnect.com/docs/v2/writing-algorithms/algorithm-framework/overview
- Backtrader/Zipline：研究型参照；Zipline 已维护模式，不作为实盘内核。https://www.backtrader.com/docu/cerebro/ 、https://zipline.ml4trading.io/api-reference.html
- Hummingbot：Clock/connectors/order tracking/strategy 分离，订单状态机与幂等值得借鉴。https://hummingbot.org/blog/hummingbot-architecture---part-1/
- 模块化单体/微服务成本：https://martinfowler.com/bliki/MonolithFirst.html 、https://martinfowler.com/bliki/MicroservicePremium.html
- 六边形：https://alistair.cockburn.us/hexagonal-architecture/
- 契约测试/依赖注入/Protocol：https://martinfowler.com/bliki/ContractTest.html 、https://www.cosmicpython.com/book/chapter_13_dependency_injection.html 、https://peps.python.org/pep-0544/

**反模式（DSS 必须避免）**：
1. 策略直连 Tushare/akshare/SQLite：回测无法注入历史快照、换源改策略、契约测试无从做起。
2. 共享可变全局（global positions/config/broker 单例）：策略 A 平仓影响 B，测试顺序相关。
3. 策略共享同一份持仓/PnL 并直接改：无法归因，一个策略能卖掉另一个的仓位。
4. 回测/实盘两套策略代码（`if backtest:`、两套下单函数）：回测过、实盘亏。
5. 上帝 Strategy 基类/复制粘贴：选股、择时、下单、记账全在一个类。

### D15. 数据能力矩阵与降级（按当前 Tushare token 实测）

> 实测脚本：`scripts/probe_platform_data.py`；报告：`data/reports/tushare_platform_probe.json`。Tushare 通过 Python SDK 直接调用，**没有使用 Tushare MCP**；MCP 只是传输层，不改变 token 权限。

| 需求 | Tushare 接口 | 实测 | 设计结论/降级 |
|---|---|---|---|
| 3 年全市场日线 | `daily(trade_date=...)` | 2023-01-04 返回 5064 行；2026-11-25 返回 5573 行 | 可用；按交易日预计算/缓存，约 750 次调用，需限流与断点续跑 |
| 复权因子 | `adj_factor` | 216 行 | 可用；信号用未复权价，收益用复权/总回报 |
| 市值过滤 | `daily_basic` | 5573 行（total_mv/circ_mv） | 可用；“市值最低 30%”可执行 |
| 停牌 | `suspend_d` | 8 行 | 可用；也可用日线缺行兜底 |
| 涨跌停 | `limit_list_d` | 51 行 | 可用；也可用 pre_close+板块规则推断 |
| ST 历史 | `stock_st` | 196 行 | 可用；按交易日查询并缓存 |
| 更名/历史名称 | `namechange` | 000004 5 行；近期全市场 485 行 | 可用；用于 ST/名称历史 |
| 退市股票 | `stock_basic(list_status='D')` | 344 行 | 可用；point-in-time 股票池可做 |
| 财报披露 | `disclosure_date(end_date=...)` | 2025 全市场 5508 行；2024 5422 行；2026 为 0 行 | 历史可批量；**未来日历可能尚未发布**。回测用 `income.ann_date`；live 缺失时记录 `data_gap` |
| 财务（批量） | `income_vip(period=...)` / `fina_indicator_vip(period=...)` | 2026Q3 返回 8728 / 6712 行 | 可用；按报告期批量，不要逐股调用普通 `income`/`fina_indicator` |
| 解禁 | `share_float(start_date, end_date)` | 区间返回 6000 行（API 单次上限） | 可用；按日期分段/分页，避免一次超过 6000 行 |
| 分红 | `dividend` | 98 行 | 可用；复权优先用 `adj_factor` |
| 资金流 | `moneyflow` | 1 行 | 可用（研究/辅助，不进入 v2 硬门槛） |
| 指数日线 | `index_daily` | 216 行 | 可用 |
| 实时指数 | `get_realtime_quotes('sh000001')` | 可用（`rt_idx_min` 无权限） | 已用该通道；失败回退日线并标注 |
| 全市场实时宽度 | `get_realtime_quotes` 批量 | 5224 只成功 | 可用但 deprecated/有限流；失败 fail-closed，不回退 T-1 |
| 分钟线 | `stk_mins` | 单股 1 小时 31 行 | 可用；**3 年全市场分钟回测不现实**，计划只用 live/持仓，不用 3 年全市场分钟 |
| 热榜 | `ths_hot` | 543 行 | 可用；旧尾盘/研究用，不进入 momentum v2 硬门槛 |
| 行业分类 | `stock_basic.industry` | 当前快照 | 无 point-in-time 行业历史；归因近似，报告需标注 |
| 未来中长线基本面 | `income`/`fina_indicator`/`daily_basic` | 可用（ann_date/估值） | 1–2 月中长线可做；更细的分析师一致预期不在当前计划 |

**结论**：除“3 年全市场分钟回测”和“point-in-time 行业分类”外，计划所需数据在当前 token 下均可直接读取；这两项不是 v2 的硬需求（回测用日线，行业归因标注近似）。未来财报日历在 2026 年可能为空，已设计 `data_gap` 降级。3 年全市场宽度需预计算/缓存，不能每次实时重拉。

### D16. 批量优先、限流与本地数据仓

**决策**：生产数据层不以“股票”为循环单位，而以 `trade_date` / `period` / 日期区间为批量键，先落本地仓，再供信号/回测/报告查询。

- 全市场按日批量：`daily`、`daily_basic`、`adj_factor`、`moneyflow`、`limit_list_d`、`suspend_d`、`stock_st` 一次取全市场（约 5000–5600 行/次）。
- 按报告期批量：`income_vip(period=...)`、`fina_indicator_vip(period=...)`；普通 `income`/`fina_indicator` 需要 `ts_code`，**禁止逐股循环**。
- 按日期区间批量：`namechange`、`share_float`、`disclosure_date(end_date=...)`；`share_float` 单次上限约 6000 行，按日期分段。
- 单股历史不按天调用：本地仓按日增量落地，回测/信号用本地 pivot；`stk_mins` 只对持仓/候选按需、按日/月分段。
- 实时宽度：`get_realtime_quotes` 每批约 500 只、约 11 批/快照，仅 14:30 一次；失败 fail-closed。
- 3 年宽度/因子预计算是一次性批处理（约 750 次/数据集），不是 5500×750；支持断点续跑。
- 每 API 独立 token bucket（calls/min、min_interval）、指数退避、429/超时有限重试；权限/参数错误不重试；缓存 key=(api, params, data_date)；记录调用量/失败/`data_gap`。
- `tushare-data` 是全局研究 skill（已安装到 `C:\Users\Administrator\.claude\skills\tushare-data`），用于自然语言问答；**生产 adapter 仍走 `dss/data_layer` 的批量仓**，不把 skill 当运行时依赖。skill 的 `references/ENVIRONMENT-DSS.md` 记录 token 路径与批量/限流规范。

**理由**：6020 积分下大部分接口可用，但有限流与单次行数上限；逐股调用会把 3 年全市场历史放大到数百万次请求，不可行。批量按日/按期落仓后，回测/信号只读本地，API 调用量与股票数解耦。

### D17. 数据关键性分级与 fail-closed

**决策**：把数据分为三级，失败行为不同：

| 级别 | 数据 | 失败行为 |
|---|---|---|
| **关键（实时/执行）** | 当日实时价格/报价、当日实时宽度、指数实时状态、交易日历/交易状态、涨跌停/停牌、当前持仓/止损/成交/可用数量 | 抛 `DataUnavailable`/`StaleDataError`；禁止新开仓；已有仓位只允许按可验证规则减仓；**禁止回退 T-1/缓存/默认值** |
| **历史参考** | 已完成交易日的日线、复权因子、daily_basic、ST/停牌历史、财务历史 | 必须显式标注 `as_of`（如 T-1）；可用于 MA/ATR/历史回测；当日决策若需要今日 bar，则用实时合成；实时缺失时不得假装“今日” |
| **非关键/辅助** | 新闻、研报、历史行业分类、旧财报、热榜 | 可降级，记录 `data_gap`、原因、影响；不得改变硬风控或提升买入置信度 |

**实现原则**：
- 每个关键数据访问返回 `DataStatus(as_of, source, is_stale, coverage, data_gap, fallback_allowed=False)`；关键数据 `fallback_allowed` 永远 false。
- `MarketDataPort.realtime_*` 失败必须抛异常，不得返回空表/None 让调用方“继续”；应用层捕获后禁止该策略新开仓。
- T-1 日线可以合法存在，但必须标注为历史参考；不得被 `_score_market` 等表述为“今日实时”。
- 数据状态写入决策审计/运维日报；`blocked_by_data=true` 用于解释“为什么今天没有交易”。

**理由**：今天 14:30 的旧实现曾用 T-1 宽度，报告“neutral/downtrend”，与 96% 宽度的真实盘面脱节；即时修成今日实时后，仍需防止未来任何模块再次用旧数据兜底。关键数据失败时“空仓/不交易”是正确结果，不是故障。

## Risks / Trade-offs

- [过度抽象] → 策略契约保持最小（metadata + 4 个方法），先包现有 swing 验证；不为“未来可能”加不必要的抽象。
- [策略泄漏/绕过风控] → ports + 只读视图 + 契约测试 + code review；策略不能直接依赖 adapters。
- [多策略资金竞争] → 预算/权重/优先级确定性分配；现金缓冲；记录未分配原因。
- [危机时相关性上升] → 压力测试 + 相关性 sleeve 合并 + 账户级 kill switch；不假设“低相关”永远成立。
- [账本 v3 迁移] → 备份 + 双写/回填 + `swing-legacy` 标记；先 shadow 再切换；可回滚。
- [Regime 复杂化] → 共享特征 + 每策略 policy；阈值配置化；用回测校准，不因一天行情改规则。
- [回测过拟合] → 试验登记、DSR/PBO、walk-forward、paper 8 周；不把单次最优当证据。
- [数据延迟/缺失] → 今日实时宽度 fail-closed；不使用 T-1 宽度；数据异常禁止新开仓。
- [运维复杂度] → 模块化单体、一个 SQLite、一个 cron 入口；策略启停/配置可审计。

## Migration Plan

1. **冻结与基线**：`TRADING_MODE=off`；备份 DB/配置；把 v12 的 28 笔有效记录标为 `swing-legacy`。
2. **领域/端口**：抽 `domain`（Signal/OrderIntent/Position/Sleeve/StrategyMetadata）与 `ports`；现有 Tushare/SQLite/Feishu 适配器包装；旧路径保持可运行。
3. **账本 v3**：加 `strategy_id/sleeve_id`；迁移脚本 + 双写校验；`client_order_id` 唯一索引；子账字段。
4. **策略骨架**：`Strategy` 协议/注册表/配置；把 `SwingOrchestrator` 包成 `MomentumSwingStrategy`；shadow 模式对照旧输出。
5. **组合/风险**：`PortfolioAllocator`、sleeve 风险预算、账户级 kill switch；分策略/合并报表。
6. **短线 v2**：把 regime policy/entry/exit/sizing 落到 `strategy-momentum-swing`；用事件驱动回测 + paper 验证；未过门槛不启用。
7. **超跌 v1**：实现第二个策略插件；独立回测/paper；组合门槛；小 sleeve。
8. **中长线设计**：只做设计/回测预留，不实现交易；未来独立 horizon/regime/benchmark。
9. **退役旧路径**：完成平台 CLI 与默认入口切换，验证 `DSS_LEGACY_SWING=1` / `--legacy` 一键回滚；旧 `SwingOrchestrator`/旧 JSON 池保留只读导出与回滚能力，日常运行切到新多策略平台 `paper` 模式。

**回滚**：`TRADING_MODE=off`；恢复 SQLite/配置备份；保留旧 `SwingOrchestrator` 版本；账本 v3 迁移可逆（保留 legacy 字段/导出）。

## Open Questions

- 初始 sleeve 权重：建议 momentum 60%（日动量 20% + 趋势回踩 40%）、oversold 20%、现金 20%，还是 50/30/20？需要你定；不影响 specs，但影响 tasks/回测。
- 日动量与趋势回踩的相对权重：日动量信号更短、成本更高；默认日动量 20%、回踩 40%，需用回测校准。
- 券商接口：第一阶段 manual/simulated fills；是否后续接 QMT/券商 API？可在 paper 后决定。
- 数据预算：3 年全市场宽度/成分股/停牌数据是否可稳定获取？若不足，回测样本和门槛需调整。
- 688/301/ETF：未来是否做独立策略（20% 规则/ETF 流动性）？当前短线 v2 明确排除。
- LLM：是否保留为每策略的新闻/风险标注？默认关闭方向权限，按 A/B 决定是否启用。
