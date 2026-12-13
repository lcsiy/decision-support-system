# DSS · A 股多策略交易决策支持平台

**模块化单体 · 六边形架构（Ports & Adapters） · Python / SQLite**

DSS 用同一套交易规则完成盘中决策与历史组合回放。系统设计围绕一个可验证的目标展开。在持续交易的条件下，衡量扣除费用和滑点后的组合净收益，并能把每次权益变化追溯到当时的行情、策略配置、风控判断和模拟成交。

当前部署面向沪深主板 **1–5 个交易日**的短线轮动。初始模拟资金 **10 万元**，交易日 **14:30** 运行。系统输出人工交易参考并维护模拟账户，尚未接入券商。分钟采集独立运行，供分时研究和按时点查询使用。

[01 架构总览](#architecture) · [02 端口与设计模式](#design) · [03 交易时序](#execution) · [04 策略与组合](#strategy) · [05 账本与一致性](#ledger)<br>
[06 行情与时间语义](#minutes) · [07 回放验证](#replay) · [08 部署运行](#start) · [09 扩展与测试](#development)

<a id="architecture"></a>
## 1. 架构总览

### 1.1 六边形架构与依赖方向

![DSS 六边形架构。左侧为日常模拟和连续回放，中间为应用用例、内核与领域模型，右侧为端口及其实现。](assets/architecture/hexagonal.svg)

[打开架构图原图](assets/architecture/hexagonal.svg)

六边形表示交易核心的边界。**实线**表示调用或依赖，**虚线**从具体实现指向它满足的契约。图中右侧的箭头展示了依赖倒置。内核运行时会调用模拟经纪商，内核代码只需认识 `BrokerPort`。运行时消息的先后顺序见[交易时序](#execution)。

- **驱动端**负责选择交易日和运行场景。[日常 CLI](dss/platform_cli.py) 与[连续回放](dss/backtest/replay.py) 都调用 `run_platform_daily`。这个函数承担入口用例的职责，项目没有另设同名输入端口。
- **应用与内核**负责协调。应用层复核持仓、分配预算、提交订单。内核遍历启用的策略，收集信号、拒绝原因与执行结果。
- **领域层**定义交易对象和纯规则。行情来源、数据库路径和报告格式由外层决定。策略以领域对象交换数据，不持有数据库连接。
- **装配边界**负责绑定实现。日常入口选定行情源和账本，[组合根](dss/bootstrap.py) 将这些对象注入内核。[分钟采集器](dss/interface_layer/minute_collector.py) 拥有独立入口和写入事务。

### 1.2 业务边界与模块所有权

各模块在同一代码库中协作。表中的边界按业务决策和数据所有权划分，部署时无需为每个模块建立服务。

| 业务边界 | 主要模块 | 负责的判断或状态 | 交给下游的对象 |
|---|---|---|---|
| 行情与质量 | [data_layer](dss/data_layer/) · [行情适配器](dss/adapters/platform_market_data.py) | 证券范围、交易日历、报价覆盖、日线合成 | `MarketSnapshot` 或 `DataUnavailable` |
| 特征与市场状态 | [features](dss/analysis_engine/features.py) · [regime_service](dss/application/regime_service.py) | 计算特征、指数趋势、市场宽度和策略级开仓条件 | 特征截面、`RegimeSnapshot`、`RegimeDecision` |
| 策略与信号 | [strategies](dss/strategies/) · [registry](dss/kernel/registry.py) | 候选池、排序、信号冷却和退出条件 | `Signal`、`StrategyReview` |
| 组合与风险 | [session](dss/application/session.py) · [use_cases](dss/application/use_cases.py) · [risk](dss/domain/risk.py) | 卖出后权益、策略预算、数量、集中度、风险上限 | `OrderIntent` 或 `Rejection` |
| 执行与账本 | [order_service](dss/application/order_service.py) · [adapters](dss/adapters/) · [ledger](dss/ledger/) | 订单受理、模拟成交、费用、持仓和净值 | `Trade`、`Position`、账户快照 |
| 回放与归因 | [backtest](dss/backtest/) · [performance](dss/performance/) | 隔离历史账户、归集策略净盈亏、重建权益曲线 | 按日、按策略、按组合的统计 |
| 治理与运维 | [controls](dss/controls/) · [governance](dss/governance/) · [运维日报](scripts/generate_ops_report.py) | 全局停机、漏跑检测、数据缺口与执行异常 | 审计事件、告警和日报 |

### 1.3 架构约束与取舍

| 设计选择 | 解决的问题 | 代价或适用边界 |
|---|---|---|
| 单进程同步交易会话 | 可以在一次 SQLite 事务中校验成交、持仓、净值和策略归因 | 事务期间其他账本写入需要等待。行情请求安排在开启交易事务之前 |
| 一轮决策复用同一份快照 | 持仓复核与新增信号使用相同价格基准，避免第二次请求引入报价漂移 | 批量行情中每只股票仍有自己的报价时间 |
| 独立的日线仓、分钟库和交易账本 | 高频采集、策略研究、账户写入分别使用各自的写锁和备份周期 | 三个文件之间没有跨库事务，复盘依赖决策快照和时间字段 |
| 连续回放复用日常会话 | 同一套退出、定仓、费用和风控规则可以接受不同历史输入 | 日线回放只能验证日线口径，无法还原未留存的盘中价格 |

<a id="design"></a>
## 2. 端口、装配与设计模式

### 2.1 端口契约

端口通过 Python `Protocol` 描述。实现满足方法和数据契约即可接入。下表区分内核实际需要的接口与外层编排使用的扩展操作。

| 契约 | 关键操作 | 当前绑定与调用方 |
|---|---|---|
| [MarketDataPort](dss/ports/market_data.py) | `snapshot`、`realtime_quotes`、`realtime_breadth`、`daily_history` | 日常入口用 `PlatformMarketDataAdapter` 构造快照，内核通过 `_StaticSnapshotAdapter.snapshot` 复用结果 |
| [Strategy / StrategyRepository](dss/ports/strategy.py) | `build_universe`、`generate_signals`、`review_position`、`plan_exit`，以及 `get`、`enabled` | `StrategyRegistry` 注册策略。选股只遍历启用项，持仓复核按原策略 ID 查找 |
| [BrokerPort](dss/ports/broker.py) | `submit`、`cancel`、`positions` | `OrderService` 提交意图。入口调用 [SimBroker](dss/adapters/sim_broker.py) 的 `fill_at_quote` 生成模拟成交 |
| [LedgerPort](dss/ports/ledger.py) | `positions`、`equity`、`record_fill` | [SqliteLedgerAdapter](dss/adapters/sqlite_ledger.py) 提供基础账本操作，另有会话事务、预算恢复与审计扩展 |
| [ClockPort](dss/ports/clock.py) · [CalendarPort](dss/ports/calendar.py) | 当前时间、前后交易日和开市判断 | `SystemClock` 与 `TradeCalendar` 提供内核时间依赖。持有期根据实际交易日序列计算 |

**当前解耦的范围。** [交易内核](dss/kernel/kernel.py) 面向端口运行，外层 `run_platform_daily` 仍直接使用 SQLite 连接、模拟成交扩展和文件报告。接入真实券商还要处理订单回报、部分成交、撤单和账户对账。仅替换 `BrokerPort` 无法完成这些工作。

### 2.2 装配过程与关键模式

| 模式 | 代码落点 | 在本系统中的作用 |
|---|---|---|
| 组合根与依赖注入 | [build_platform](dss/bootstrap.py) | 根据运行模式装配行情、时钟、日历、账本、经纪商和风控。测试可以注入替身 |
| 适配器（Adapter） | [PlatformMarketDataAdapter](dss/adapters/platform_market_data.py) · [WarehouseMarketDataAdapter](dss/adapters/warehouse_market_data.py) | 将外部报价和本地仓数据转换为统一领域对象，隔离字段格式与取数细节 |
| 策略模式（Strategy） | [Strategy](dss/ports/strategy.py) · [RegimePolicy](dss/domain/regime.py) | 将“选哪只股票”和“市场状态允许承担多少风险”拆成两项可独立替换的规则 |
| 注册表与配置驱动 | [StrategyRegistry](dss/kernel/registry.py) · [StrategyManifest](dss/kernel/config.py) | 根据类路径实例化，核对身份与风险配置，保存配置摘要用于复盘 |
| 工作单元（Unit of Work） | [begin_cycle / finish_cycle](dss/adapters/sqlite_ledger.py) | 以一次交易会话为提交边界，统一写入成交、持仓、净值和决策快照 |
| 发布与订阅（Observer） | [EventBus](dss/kernel/events.py) | 同步发布 `MarketSnapshotReady`、`StrategyFailed`、`OrdersPrepared`。进程结束后只能通过持久化记录追溯 |

装配器同时构造 `TradingKernel` 和 `RunDailyCycle`。当前日常入口自行协调卖出、估值和写账，新增仓位交给 `TradingKernel.run_once`。调试每日交易应从 [run_platform_daily](dss/platform_cli.py) 进入，避免把另一套用例入口当成线上调用链。

### 2.3 运行场景与实现选择

| 场景 | 快照来源 | 执行与持久化 |
|---|---|---|
| `paper` 日常模拟 | 本地历史数据与盘中实时合成，或已完成的当日日线 | 允许执行时由 `SimBroker` 模拟成交，写入统一账本 |
| `off`、`shadow`、`--dry-run` | 与日常决策共用行情构建流程 | 日常入口使用观察路径，预演卖出与买入计划，不提交本轮成交 |
| 历史单日补跑 | 指定历史日期，`--no-sync` 时只读已有行情 | 默认使用 `data/replays/YYYYMMDD/`，与日常账户隔离 |
| 连续组合回放 | `PanelFeed` 逐日提供历史截面 | `replay_day` 调用模拟会话，每个方案使用独立的 `ledger.db` 和报告目录 |
| 通用 `build_platform("backtest", …)` | 未显式注入时使用 `WarehouseMarketDataAdapter` | 调用方应显式提供独立账本。连续回放脚本已做路径隔离校验 |
| `live` | 尚无券商适配器 | 平台拒绝执行并抛出 `NotImplementedError` |

<a id="execution"></a>
## 3. 交易会话与控制流

### 3.1 盘中决策时序

下图展示允许持久化的模拟会话。观察模式保留持仓复核和预算计算，跳过成交提交与账本写入。

```mermaid
sequenceDiagram
    autonumber
    participant C as 交易会话
    participant M as 行情适配器
    participant L as SQLite 账本
    participant S as 持仓复核与策略
    participant K as 交易内核
    participant B as 模拟经纪商
    C->>M: snapshot 交易日与决策时间
    alt 已有完整日线
        M->>M: 校验历史、指数与市场宽度
    else 盘中尚无当日日线
        M->>M: 校验实时报价并在内存合成当日行情
    end
    M-->>C: 快照或数据不可用原因
    C->>L: begin_cycle，读取现金、持仓和历史信号
    C->>S: 按原策略复核持仓
    S-->>C: 持有或退出建议
    opt 满足退出条件且允许成交
        C->>B: 提交卖单并按报价模拟
        B-->>C: 卖出成交
        C->>L: 记录退出、净回款与费用
    end
    C->>C: 重估权益与预算，检查暂停状态
    C->>K: 注入同一快照与卖出后的组合
    K->>S: 遍历启用策略并生成信号
    S-->>K: 候选与选股依据
    alt 数据、市场状态或账户规则阻止开仓
        K-->>C: 返回拒绝原因
    else 允许开仓
        K->>K: 分配预算、整手取整、成本与风险校验
        K->>B: 通过 OrderService 提交获批意图
        B-->>K: 受理结果
        K-->>C: 已受理订单与失败明细
        C->>B: 对已受理买单模拟成交
        C->>L: 写入成交、持仓与决策
    end
    C->>L: 核对权益和归因，保存快照并提交
    C->>C: 写入决策报告
```

### 3.2 数据失败与风险暂停

| 触发条件 | 本轮处理 | 追溯依据 |
|---|---|---|
| 当日请求的主板股票中有效报价不足 95%，或关键指数、市场宽度不可用 | 记录行情错误，阻止新增仓位 | `blocked_by_data`、`data_error`、`DATA_UNAVAILABLE` |
| 持仓缺失最新价格 | 用上次估值标记该持仓，跳过该股卖出，暂停本轮新开仓 | `open_positions[].stale`、`daily_marks` |
| 当日买入、停牌、零成交量或触及系统的跌停限制 | 保留持仓，未成交卖单不释放现金 | `sell_t_plus_1`、`sell_tradability` |
| 策略生成信号时抛出异常 | 内核记录失败并继续遍历其他启用策略。持仓复核异常另行阻断新开仓 | `failures`、`StrategyFailed` |
| 账户连续净亏损或回撤触发暂停 | 仍处理符合条件的退出，暂停状态跨日保留，人工复核后恢复 | `risk_pause`、`risk_events` |
| [全局停机开关](dss/controls/trading_guard.py) 生效 | 不提交本轮模拟交易，开关文件损坏时按停机处理 | `kill_switch_active`、`persisted` |

<a id="strategy"></a>
## 4. 策略、组合与风险设计

### 4.1 策略生命周期

[策略清单](config/strategies.json) 定义身份、类路径、版本、是否启用和预算参数。`strategy_id` 标识规则归属，`sleeve_id` 标识账户内的资金分组。各组共享账户现金和组合风险限额，单独统计预算及盈亏。

1. **装载**。入口按 `class_path` 实例化，合并策略元数据与清单参数，检查版本、资金权重和风险上限，生成 `config_hash`。该摘要覆盖策略清单，复现实验还需保留代码版本和行情区间。
2. **恢复**。从 `session_signals` 恢复当日额度和冷却期。信号即使在分配阶段被拒绝，也可能占用信号预算。统计交易次数应使用成交记录。
3. **复核**。根据已有持仓的 `strategy_id` 取回原策略，调用 `review_position`。持有天数按交易日历计算，漏跑的交易日也计入。
4. **选股**。内核仅向 `enabled()` 返回的策略请求新信号。停用策略时保留其注册信息，直至该策略的存量持仓全部退出。

### 4.2 当前生效策略

当前仅启用 [`size-switch-v1`](dss/strategies/short_rotation.py)。它从满足上市时间、流动性和行情质量条件的主板股票中选股。正常时偏向小市值。策略用合格池中市值最小的 300 只股票观察小盘股走势。当这组股票近 20 日收益率中位数不高于 −5%，且近 5 日收益率中位数仍为负时，转向大市值、低波动股票。

[市场状态规则](dss/domain/regime.py) 另行限制新开仓。下行市场的策略市值上限为预算的 55%，上涨或震荡市场为 90%。数据不完整或市场急跌时暂停开仓。

### 4.3 从信号到可执行数量

```mermaid
flowchart LR
    S["Signal<br/>候选标的"] --> A{"允许开仓？"}
    A -->|允许| B["定仓与取整<br/>资金和风险校验"]
    B -->|通过| I["OrderIntent<br/>委托意图"]
    I -->|受理| F["Trade<br/>模拟成交"]
    A -->|暂停| X["记录拒绝原因"]
    B -->|超限| X
    I -->|拒单| X
    classDef rejected fill:#fff1e6,stroke:#b76023,color:#743811
    classDef accepted fill:#e4f6ef,stroke:#16826d,color:#095a49
    class X rejected
    class F accepted
```

[资金分配器](dss/application/use_cases.py) 先检查同股、行业及持仓相关性，再按风险预算和止损距离计算数量，按 100 股向下取整后复核往返成本。前一个获批意图会预占现金、仓位和行业额度，后续候选继续使用剩余额度。[领域风控](dss/domain/risk.py) 在提交前再次检查单股占比、账户敞口和现金余量。

| 决策项 | 当前规则 |
|---|---|
| 开仓频率 | 每日最多产生 1 个新信号，同一股票有 5 个交易日冷却期 |
| 资金分配 | 按账户权益计算，策略预算权重 100%，无固定现金预留，最多持有 3 只 |
| 仓位约束 | 单股上限 20%，单笔计划风险 0.8%，组合计划风险上限 4% |
| 交易成本 | 先按整手数量估算往返佣金、印花税、过户费和滑点，超过成交额的 0.30% 则放弃开仓 |
| 退出条件 | 遵守 T+1，复核时检查 4% 止损、6% 止盈及持有满 5 个交易日的时间退出 |
| 账户暂停 | 连续 5 笔净亏损或权益回撤达到 10% 后暂停新开仓，继续复核已有持仓 |

以 10 万元权益为例，单笔计划风险为 800 元。按 4% 止损距离计算，对应约 2 万元仓位，恰好达到单股上限。三只股票按上限建仓约占 6 万元，实际还受可用现金、股价、整手取整和市场状态影响。

**止损在运行时检查。** 每分钟采集行情不会触发卖出。盘中价格越过阈值后回升、停牌或跳空，都可能让实际结果偏离计划。

### 4.4 成本模型与计算示例

[FeeModel](dss/ledger/fees.py) 默认参数为双边佣金各 0.025%（每笔最低 5 元）、卖出印花税 0.05%、双边过户费各 0.001%、单边滑点 5 个基点。下表按买卖同价计算，展示最低佣金如何影响小额交易。参数是模拟模型的假设。

| 单边金额 | 双边佣金 | 印花税 | 双边过户费 | 双边滑点 | 往返总额 | 成本占比 | 仅看成本条件 |
|---:|---:|---:|---:|---:|---:|---:|---|
| 5,000 元 | 10 元 | 2.50 元 | 0.10 元 | 5 元 | 17.60 元 | 0.352% | 拒绝 |
| 20,000 元 | 10 元 | 10 元 | 0.40 元 | 20 元 | 40.40 元 | 0.202% | 通过 |

配置中的 `risk_per_trade_pct=0.008` 是比例，表示 0.8%。`max_round_trip_pct=0.30` 使用百分点，表示 0.30%。成交价取决策报价，滑点单独计入成本。统计净收益时只扣一次。

<a id="ledger"></a>
## 5. 账本、事务与一致性

### 5.1 交易记录的关联

[SQLite v3 表结构](dss/ledger/schema.py) 将持仓、委托和成交分开记录。下图只画交易相关表及主要关联列，省略审计列。持仓的开仓单和退出单可以通过同一个 `position_id` 追溯。

```mermaid
erDiagram
    direction LR
    positions |o--o{ orders : "委托"
    orders ||--o{ fills : "成交"
    positions {
        TEXT position_id PK
        TEXT strategy_id
        TEXT sleeve_id
        TEXT ts_code
        TEXT status
        INTEGER quantity
    }
    orders {
        TEXT order_id PK
        TEXT position_id FK
        TEXT client_order_id
        TEXT side
        INTEGER order_qty
        TEXT status
    }
    fills {
        TEXT fill_id PK
        TEXT order_id FK
        TEXT position_id FK
        REAL fill_price
        INTEGER fill_qty
        REAL fees
        REAL slippage
    }
```

| 需要回答的问题 | 数据来源 | 记录粒度 |
|---|---|---|
| 使用了哪些行情与参数？ | `data_snapshots`、`decisions` | 会话时点与单项决策。日常快照还保存行情、特征和策略判断 |
| 为什么某只股票仍在冷却？ | `session_signals` | 交易日 × 策略 × 股票 |
| 持仓如何估值，是否缺价？ | `daily_marks` | 交易日 × 持仓，含 `stale` 标记 |
| 收益来自哪套策略？ | `strategy_pnl`、`equity_snapshots` | 策略每日净盈亏与账户每日净值 |
| 何时暂停、何时恢复？ | `risk_events` | 每次状态变更、原因、权益及对应成交边界 |

### 5.2 提交边界与幂等性

[账本适配器](dss/adapters/sqlite_ledger.py) 通过 `BEGIN IMMEDIATE` 开启交易会话。写入前检查配置本金与历史净值是否一致，拒绝向已有后续净值的账户倒插交易。提交前执行两项对账，允许的绝对误差均为 **0.02 元**。

```text
现金 + 持仓市值 = 初始本金 + 累计已实现净盈亏 + 当前未实现净盈亏
账户权益 − 初始本金 = 各策略净盈亏之和
```

- **会话内去重**。[OrderService](dss/application/order_service.py) 按 `idempotency_key` 或 `intent_id` 识别重复提交。未受理和已撤销的订单无法生成模拟成交。
- **跨进程去重**。适配器检查 `fill_id`，数据库对非空 `client_order_id` 建唯一索引，并约束同一股票、策略、资金分组只能有一条未平仓记录。组合层另行控制跨策略同股持仓。
- **异常恢复**。提交前失败会随连接关闭回滚未提交的交易变更。报告文件在 `finish_cycle` 之后写入，因此报告写入失败时账本可能已经提交。排障时先查净值和成交，再决定是否补跑。

幂等保护针对同一笔委托和成交。再次运行可能读取更新后的价格并产生新的判断。盘后排查 14:30 的决策应优先查看原始快照和报告。

<a id="minutes"></a>
## 6. 行情架构与时间语义

### 6.1 数据流与存储边界

```mermaid
flowchart TB
    T["Tushare"] -->|历史同步| W[("market.db")]
    T -->|盘中取价| A["PlatformMarketDataAdapter"]
    W --> A
    W --> P["PanelFeed 历史截面"]
    T -->|快照和股票分钟线| M["MinuteCollector"]
    M --> Q[("minutes.db")]
    A --> D["日常决策"]
    P --> R["连续组合回放"]
    D --> L[("decisions.db")]
    R --> H[("独立 ledger.db")]
    Q --> F["按 as_of 查询与分时研究"]
    Q --> O["覆盖率检查与运维日报"]
    L --> O
    classDef store fill:#e6f1ff,stroke:#3566a3,color:#173f72
    class W,Q,L,H store
```

| 默认路径 | 内容 | 用途 |
|---|---|---|
| `data/warehouse/market.db` | 日线、指数、交易日历、股票基础信息与市场宽度 | 生成特征、历史回放 |
| `data/minute_data/minutes.db` | 全主板实时快照、股票标准分钟线、批次状态和耗时 | 盘中查询、分时研究、采集质量核对 |
| `data/decisions.db` | 模拟成交、费用、持仓、净值、风险事件和决策快照 | 延续账户状态、核算净收益 |
| `data/reports/`、`data/audit/` | 日报、覆盖率报告和告警 | 运行核查和故障定位 |

### 6.2 日常行情路径

[行情适配器](dss/adapters/platform_market_data.py) 先检查历史数据。当目标交易日已有日线时，要求当日上证指数和市场宽度也可用。盘中尚无当日日线时，实时请求当日在市的主板标的，按请求范围核算有效报价覆盖率。指数使用独立的 `sh000001` 请求，避免与 `000001.SZ` 混淆。

当日合成行情只参与内存中的特征计算。历史参考数据可沿用已完成交易日的记录，关键实时报价不可用时禁止用昨收替代。**14:30 决策独立取价**，不会等待分钟采集器发布 14:30 的批次。

### 6.3 分钟采集与发布

每场启动时先检查交易日历，再刷新沪深在市主板清单，包含 ST 和停牌股。清单接口失败时可降级使用本地仓。指数单独请求，覆盖上证指数、深证成指、上证 50、沪深 300、中证 500、中证 1000 和创业板指。

| | 实时快照 `minute_quotes` | 股票分钟线 `stock_bars` |
|---|---|---|
| 时间 | 09:30–11:30、13:00–15:00，计划每天 242 轮 | 09:31–11:30、13:01–15:00，计划每天 240 轮 |
| 请求方式 | 股票每批最多 500 只，指数独立一批 | 每轮一次 `rt_min` 批量请求 |
| 字段含义 | 最新价、买卖报价、日内高低价、当日累计成交量额 | 每分钟开高低收、该分钟成交量额 |
| 使用限制 | 缺失、过时、无价或无量的记录保留状态 | 零成交记录仍可存在，指数暂时只有快照 |

采集器约在每分钟第 8 秒开始请求。快照缺失、日期错误或字段非法时按缺口重试一次。标准线允许接收上一分钟的延迟数据。更早的缺口保留告警，不用后来价格补齐。

[MinuteStore](dss/data_layer/minute_store.py) 使用 SQLite WAL。每轮的 `minute_quotes` 与 `minute_batches` 在同一事务内发布。随后单独请求并写入 `stock_bars`，最后将请求数、整轮耗时和错误写入 `minute_runtime`。这允许股票分钟线接口故障时继续读取已发布快照。检查完整性时要分别核对两类数据。

| 时间字段 | 含义 | 例子 |
|---|---|---|
| `day`、`slot` | 交易日和计划采样分钟，标准线按分钟结束时间标记 | 14:30 |
| `timestamp` | 数据源返回的个股报价时间 | 14:30:06 |
| `available_at` | 本地记录的批次或标准线入库时间，在写入事务中生成 | 14:30:10 |
| `as_of` | 研究或决策允许看到的数据截止时间 | 截止 14:30:00 时应排除上面的报价 |

### 6.4 按当时可见的数据查询

例如回放 14:30:00 的决策，14:30:08 才开始采集的那批快照不能参与计算。以下示例在已完成采集的交易日执行，使用北京时间。没有满足覆盖率要求的已发布批次时，`cross_section` 会抛出 `ValueError`。

```python
from datetime import datetime
from dss.config import Config
from dss.data_layer.minute_store import MinuteStore

store = MinuteStore(Config.MINUTE_DATA_DIR)
cutoff = datetime.now().replace(hour=14, minute=30, second=0, microsecond=0)
day = cutoff.strftime("%Y%m%d")
quotes = store.cross_section(day, "14:29", as_of=cutoff, min_coverage=0.98)
index = store.series(day, "000300.SH", as_of=cutoff)
bars = store.bars(day, code="600036.SH", as_of=cutoff)
```

截面默认要求 100% 有效报价，示例允许少量停牌。分钟线需另查连续性和成交量。历史 CSV 与补录的决策报价缺少可靠的整批发布时间，严格时点查询会排除这些记录。

<a id="replay"></a>
## 7. 历史回放与策略验证

当前连续组合回放使用本地**日线**，复用持仓复核、资金分配、费用和风险判断。它能检验策略在相同历史区间的相对表现，不能精确重现历史 14:30 的价格。分钟库提供后续分时验证所需的数据。

```bash
# 单日排查，显式指定本地仓已有的历史日期
.venv/bin/python -m dss.platform_cli run --date 20261208 --no-sync --dry-run

# 连续回放，用相同的 10 万元初始资金比较多个方案
.venv/bin/python scripts/compare_active_short.py --windows dev extended --out data/replays/comparison-01
```

单日历史补跑默认隔离到 `data/replays/YYYYMMDD/`。连续对照要求输出目录为空，且日线仓覆盖测试区间和预热期。查看生成的 `summary.csv`、`daily.csv` 和 `positions.csv`。

| 对照组 | 回答的问题 |
|---|---|
| `old` 与 `sized` | 保留原选股规则，调整资金分配后有何变化？ |
| `switch` 与 `switch_pause` | 当前策略持续交易和执行账户暂停规则时，结果相差多少？ |
| `switch_tax` | 使用历史费率后，收益对成本有多敏感？ |

基础对照组只记录暂停信号，仍继续模拟交易。**评估当前日常规则时看 `switch_pause`**，同时看 `switch` 的持续交易表现。比较扣费后净收益、最大回撤、胜率、交易次数和平均仓位，避免把长期空仓产生的低回撤误读为策略改善。

[对照脚本](scripts/compare_active_short.py) 固定了开发期（2022-05-05 至 2026-12-04）、扩展期（2021-01-01 至 2022-05-04）和历史留出期（2020 年）。用独立输出目录运行 `--windows holdout`。留出期早于开发期，后续仍需用冻结策略之后的交易日做前向验证。

<a id="start"></a>
## 8. 部署与运行

### 8.1 环境配置

在仓库根目录执行以下命令。示例使用 Linux、Python 虚拟环境和北京时间。已有部署可直接跳到[日常运行](#daily)。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
cp -n .env.example .env
```

编辑本地 `.env`，填入有相应接口权限的 Tushare Token。日常短线策略无需配置大模型。

```dotenv
TUSHARE_TOKEN=your_tushare_token
TRADING_MODE=paper
ACCOUNT_EQUITY=100000
DB_PATH=./data/decisions.db
```

`.env.example` 指定了 `paper`。如果未设置 `TRADING_MODE`，代码回退到 `off`。初始资金与账本路径分开配置，修改本金不会自动迁移或重置已有持仓。

先检查命令入口，再在交易日试运行。首次同步需要网络和可用的历史行情。数据库、个人配置和运行报告均留在本机。

```bash
.venv/bin/python -m dss.platform_cli run --help
.venv/bin/python -m dss.platform_cli run --dry-run
```

试运行会生成报告，也可能初始化数据库或更新行情缓存，但不会提交本轮模拟成交。检查报告里的 `trade_date`、`enabled_strategies`、`blocked_by_data` 和 `data_error`，确认数据可用后再启动日常模拟。

<a id="daily"></a>
### 8.2 交易日调度

以下为当前 OpenClaw 调度对应的命令。已有定时任务时无需手工重复启动。新部署需要在仓库外配置调度。OpenClaw 的入口约定见 [SKILL.md](SKILL.md)。

| 北京时间 | 任务 | 命令 |
|---|---|---|
| 09:30 | 上午采集，持续到 11:30 最后一轮 | `.venv/bin/python -m dss.interface_layer.minute_collector --session morning` |
| 13:00 | 下午采集，持续到 15:00 最后一轮 | `.venv/bin/python -m dss.interface_layer.minute_collector --session afternoon` |
| 14:30 | 复核持仓并生成当日交易计划 | `.venv/bin/python -m dss.swing_cli run` |
| 盘后 | 同步收盘数据、核对模拟账本与分钟覆盖 | `.venv/bin/python scripts/generate_ops_report.py --sync-close` |

默认情况下，`dss.swing_cli run` 转交给 `dss.platform_cli run`。每天执行其中一个即可。设置 `DSS_LEGACY_SWING=1` 或显式指定 `--legacy` 会切回旧流程。

### 8.3 核验当天执行结果

打开 `data/reports/platform_daily_YYYYMMDD.md` 查看交易计划，同名 JSON 提供可核对的明细。

1. **确认时点**。检查 `trade_date`、`run_kind`、`quote_time` 和 `quote_coverage_pct`。正常的 14:30 盘中运行应为 `intraday`。
2. **确认落账**。日常模拟应有 `mode=paper`、`persisted=true`，并在账本中留下当日净值。运维日报会交叉核对这两项。
3. **解释交易结果**。先看 `blocked_by_data`、`risk_pause` 和 `failures`，再核对 `signals`、`buys`、`sells`、`open_positions`。没有新成交也可能是一次正常运行。

```bash
.venv/bin/python -m dss.platform_cli status
.venv/bin/python -m dss.platform_cli pool
.venv/bin/python -m dss.platform_cli history
```

### 8.4 采集检查、迁移与备份

```bash
# 用实际交易日替换日期
.venv/bin/python scripts/minute_coverage_report.py --date 20261214

# 收盘后测接口吞吐，写入隔离临时库
.venv/bin/python scripts/probe_minute_feed.py --rounds 5

# 幂等导入旧 CSV，保留原文件
.venv/bin/python scripts/migrate_minutes.py

# 在线备份到尚不存在的文件，包含已提交的 WAL 内容并执行完整性校验
.venv/bin/python scripts/migrate_minutes.py --backup /tmp/minutes-backup.db
```

收盘测速不检查盘中报价的新鲜度。核对实际交易日时，每场应有 **121 轮快照、120 个股票分钟线时点**。还要检查缺失、异常和分钟线不足的轮次，以及整轮耗时是否低于 60 秒。

<a id="checks"></a>
### 8.5 故障排查

| 现象 | 优先检查 |
|---|---|
| 有报告，账本没有当日净值 | 查看 `mode`、`persisted`、`kill_switch_active`，确认没有使用 `--dry-run` 或历史日期 |
| 有信号，未买入 | 查 `failures`、可用现金、整手数量、预估成本和 `risk_pause` |
| 暂停后仍无法开仓 | 先用 `status` 查触发原因。人工复核决定恢复后，使用 `reset-risk --reason "复核结论"` 留痕 |
| 快照齐全，分钟线不足 | 分别检查 `minute_batches` 和 `minute_runtime` 中的耗时、请求数与 `bar_error`，核实接口权限和数据延迟 |
| 运维日报提示漏跑 | 检查 `data/reports/ops_report_YYYYMMDD.md`、`data/audit/alerts.jsonl` 和调度日志，再核对原账本 |

<a id="development"></a>
## 9. 扩展指南与架构验证

### 9.1 新增策略

1. 在 [dss/strategies](dss/strategies/) 中实现 [Strategy 协议](dss/ports/strategy.py)，定义 `StrategyMetadata`、候选池、信号、持仓复核和退出计划。行情与持仓通过参数传入。
2. 在独立的策略清单中声明 `strategy_id`、`version`、`class_path`、`sleeve_id` 和 `enabled`。启用项资金权重合计不得超过 1，同一账户不能混用 `standard` 与 `active-short` 两种资金规则。
3. 用 `run --manifest <清单路径> --dry-run` 检查装配和信号。验证成交、暂停、费用和组合归因时，使用独立回放账本。
4. 比较开发期、留出期与后续前向表现。记录代码提交、清单摘要、行情区间、费用参数以及是否执行账户暂停。切换配置时保留仍有持仓的旧策略实现。

### 9.2 引入盘中特征

在行情适配器或特征构建层读取 [MinuteStore](dss/data_layer/minute_store.py)，传入明确的 `as_of`。在特征进入 `MarketSnapshot` 前校验覆盖率、样本连续性与时间边界，并定义数据不足时该策略是否允许交易。回放端提供同一口径的特征，策略代码无需感知数据来自实时接口还是历史存储。

### 9.3 可执行的架构约束

| 验证范围 | 规则或场景 | 测试入口 |
|---|---|---|
| 领域与应用依赖 | AST 检查领域层导入白名单，拦截应用层直接导入适配器、SQLite、Tushare 和账本实现 | [依赖规则](tests/test_architecture/test_dependency_rules.py) |
| 策略边界 | 检查基础设施导入，以及 `if backtest`、`if is_backtest` 等显式环境分支 | [反模式检查](tests/test_architecture/test_anti_patterns.py) |
| 交易会话 | 拒单不成交、缺价估值、费用对账、事务回滚、账户暂停、历史补跑隔离 | [平台回归](tests/test_application/test_platform_p0.py) |
| 策略与组合 | 风格切换、实际整手成本、持仓时间退出、风险配置隔离 | [主动短线](tests/test_application/test_active_short.py) · [短线规则](tests/test_application/test_short_term.py) |
| 分钟数据 | 分批重试、过期报价、首次可见版本、分钟线异常、旧数据迁移和备份 | [分钟行情测试](tests/test_data/test_minute_feed.py) |

```bash
# 快速检查模块依赖和入口约束
.venv/bin/python -m pytest -q tests/test_architecture/

# 分层回归，排除 tests/ 顶层的外部接口探测脚本
.venv/bin/python -m pytest -q tests/test_*/
```
