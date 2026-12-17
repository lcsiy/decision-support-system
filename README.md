# DSS — A 股多策略交易决策支持平台（v13.0）

> **系统定位**　面向沪深主板的模块化单体（Modular Monolith），采用 **DDD 限界上下文 + 六边形架构（Ports & Adapters）**。支持独立 CLI 和 [OpenClaw Skill](SKILL.md) 两种入口，日常模拟与历史组合回放共享策略、资金分配、执行和风险规则。
>
> **运行边界**　当前以 10 万元初始资金运行短线模拟账户。交易日 14:30 生成交易参考，并按决策时的报价记录模拟成交。分钟采集独立运行。系统尚未接入券商，`live` 模式会抛出 `NotImplementedError`。

---

## 1. 系统架构

### 1.1 六边形分层架构总览

系统按业务职责划分限界上下文，用端口隔离交易规则与外部技术实现。以一笔买入为例，策略根据 `MarketSnapshot` 产生 `Signal`，组合分配器确定数量并形成 `OrderIntent`。通过风控后，订单服务调用 `BrokerPort` 提交委托。成交结果以 `Trade` 交给 `LedgerPort` 记录。策略无需知道报价从哪里来、账户存在哪里。

```mermaid
flowchart TB
    subgraph Driving["Driving Adapters · 入口与调度层"]
        CLI["CLI 入口 (platform_cli / swing_cli)"]
        Skill["OpenClaw Skill (SKILL.md)"]
        Ops["组合回放 (replay_day)"]
        Check["研发检查 (local_review)"]
        Daily["运维日报 (generate_ops_report)"]
        Calendar["日历与证券状态 (close_sync)"]
        Close["晚间补采 (sync_close)"]
        Collector["分钟采集 (MinuteCollector)"]
    end

    subgraph Composition["Composition Root · 装配与守卫"]
        Boot["平台装配器 (bootstrap.py)"]
        Guard["模式与停机守卫 (TradingGuard)"]
    end

    subgraph AppKernel["Application & Kernel · 应用编排层"]
        UC["用例编排 (复核 / 分配 / 提交)"]
        Kernel["交易内核 (TradingKernel)"]
        RegimeSvc["市场状态与策略预算"]
        Features["特征面板 (features)"]
        Identity["运行审计与规则指纹 (identity / behavior)"]
        Projection["组合与单策略归因 (continuity)"]
        Metrics["绩效统计 (windows / monitor)"]
    end

    subgraph Strategies["Pluggable Strategies · 可插拔策略层"]
        S1["size-switch-v1 · 风格轮动"]
        S2["其他策略 · 复核与回放"]
    end

    subgraph Core["Core Domain & Ports · 领域核心与端口"]
        Domain["领域模型 (Signal / OrderIntent / Position / Trade)"]
        Rules["领域规则 (RegimePolicy / RiskManager)"]
        Ports["端口协议 (Strategy / MarketDataPort / BrokerPort / LedgerPort / ClockPort / CalendarPort)"]
    end

    subgraph Driven["Driven Adapters · 基础设施适配器"]
        PMD["PlatformMarketDataAdapter"]
        WMD["WarehouseMarketDataAdapter"]
        LedgerAdp["SqliteLedgerAdapter (账本 v3)"]
        SimBroker["SimBroker (模拟成交)"]
        SysClock["SystemClock / TradeCalendar"]
    end

    subgraph Infra["External & Storage · 数据源与持久化"]
        Tushare["Tushare 批量 API"]
        WhDB[("日线仓 market.db")]
        LedgerDB[("交易账本 decisions.db")]
        MinuteDB[("分钟库 minutes.db")]
        Reports["日报与审计"]
        Trials["试验记录与分版本对照"]
    end

    CLI --> Boot
    Skill --> CLI
    Skill --> Collector
    Ops --> CLI
    Check --> Ops
    Check --> Trials
    CLI --> Identity
    Identity -. "原始运行与生效规则" .-> LedgerDB
    Daily --> Projection
    Projection --> Metrics
    Daily -. "只读" .-> LedgerDB
    Daily -. "匹配阶段首日登记" .-> Trials
    Daily --> Reports
    Daily --> Close
    Daily --> Calendar
    Close --> Calendar
    Calendar --> WhDB
    Close --> WhDB
    Close --> Tushare
    CLI --> Guard
    Boot --> AppKernel
    Boot --> Driven

    AppKernel --> Core
    Strategies --> Core
    Kernel --> Strategies
    AppKernel -. "通过 Port 接口调用" .-> Ports
    Driven -. "实现 Port 接口" .-> Ports

    PMD --> Tushare
    PMD --> WhDB
    WMD --> WhDB
    LedgerAdp --> LedgerDB
    Collector --> Tushare
    Collector --> MinuteDB
    CLI --> Reports
```

图中实线表示驱动、装配与使用关系，虚线标明端口的调用与实现。**依赖倒置（DIP）** 体现在内核和适配器共同依赖由核心定义的契约。例如 [OrderService](dss/application/order_service.py) 依赖 [BrokerPort](dss/ports/broker.py)，[SimBroker](dss/adapters/sim_broker.py) 实现该协议，二者由 [bootstrap.py](dss/bootstrap.py) 装配。

图中两条路径共用行情源。分钟采集由 OpenClaw 独立调度，写入 `minutes.db`，其发布与查询边界见第 4 节。**14:30 的交易决策独立请求即时行情**，不会等待该分钟的采集批次。

### 1.2 依赖方向与自动化架构守卫

[test_dependency_rules.py](tests/test_architecture/test_dependency_rules.py) 与 [test_anti_patterns.py](tests/test_architecture/test_anti_patterns.py) 使用 AST 检查导入边界，并检查策略中显式区分回测环境的分支。端口实现的行为由 [契约测试](tests/test_contracts/) 验证。

| 层级 | 依赖与职责 | 约束 |
|---|---|---|
| `dss/domain/` | 领域模型、市场状态与纯风险规则 | 只允许白名单中的 Python 标准库和领域内部模块，禁止依赖 pandas、行情 SDK 和 SQLite |
| `dss/ports/` | 用 Python `Protocol` 定义策略、行情、账本、经纪商、时钟和日历等契约 | 接口使用领域对象传入或返回交易信息 |
| `dss/application/` | 编排持仓复核、组合分配和订单提交 | 禁止直接导入 `dss.adapters`、`dss.ledger`、`tushare` 和 `sqlite3` |
| `dss/strategies/` | 消费行情与组合视图，输出选股信号和持仓建议 | 禁止直接访问基础设施实现或引入 `if backtest`、`if is_backtest` 分支 |
| `dss/adapters/` | 将 Tushare、SQLite 和模拟经纪商能力接入端口 | 由外层选择实现，行情适配器通过 `DataUnavailable` 报告关键数据缺失 |

**装配边界**由 [platform_cli.py](dss/platform_cli.py) 与 [bootstrap.py](dss/bootstrap.py) 共同承担。前者选择行情源、协调卖出与账本事务，后者将依赖注入 `TradingKernel`。当前入口仍直接使用 `SqliteLedgerAdapter` 的事务操作和 `SimBroker.fill_at_quote`。真实券商接入还需要处理异步回报、部分成交、撤单及账户对账。

### 1.3 限界上下文（Bounded Contexts）

各上下文围绕自己负责的业务判断组织代码。策略上下文的“信号”、组合上下文的“委托意图”和账本上下文的“成交”分别有独立含义。交易次数和已实现盈亏以实际记录的成交为依据。

| 限界上下文 | 核心包路径 | 职责边界 |
|---|---|---|
| **Market Data & Quality** | [data_layer](dss/data_layer/) · [platform_market_data](dss/adapters/platform_market_data.py) | 确定当日在市证券范围，维护日线仓与分钟库，校验覆盖率和时间，向决策端提供 `MarketSnapshot` |
| **Regime & Features** | [analysis_engine](dss/analysis_engine/) · [regime_service](dss/application/regime_service.py) | 根据指数与市场宽度生成 `RegimeSnapshot`，由策略级 `RegimePolicy` 决定是否允许开仓及市值上限 |
| **Strategy & Signal** | [strategies](dss/strategies/) · [registry](dss/kernel/registry.py) | 定义候选池、信号额度、冷却期和退出条件，输出 `Signal` 与 `StrategyReview` |
| **Portfolio & Risk** | [session](dss/application/session.py) · [use_cases](dss/application/use_cases.py) · [risk](dss/domain/risk.py) | 按卖出后权益分配策略预算，校验整手数量、成本、行业与相关性限制，输出 `OrderIntent` 或拒绝原因 |
| **Execution & Ledger** | [adapters](dss/adapters/) · [ledger](dss/ledger/) | 受理委托、模拟成交、记录费用，维护持仓、现金、净值与决策快照 |
| **Backtest & Validation** | [backtest](dss/backtest/) · [performance](dss/performance/) | 隔离历史账户、复用日常交易会话、比较持续交易与执行风险暂停时的组合收益 |
| **Governance & Controls** | [controls](dss/controls/) · [governance](dss/governance/) · [ops](dss/ops/) | 模式与全局停机控制、审计、数据备份、漏跑与采集质量检查 |

### 1.4 设计模式与实现位置

| 模式 | 实现 | 设计意图 |
|---|---|---|
| 组合根与依赖注入 | [build_platform](dss/bootstrap.py) | 将行情、执行、账本和时间依赖集中装配，便于在测试中注入替身 |
| 适配器（Adapter） | [MarketDataPort](dss/ports/market_data.py) · [行情适配器](dss/adapters/platform_market_data.py) | 外层构造统一快照，内核通过 `_StaticSnapshotAdapter` 复用该快照，避免同一轮交易二次取价 |
| 策略与注册表（Strategy / Registry） | [Strategy](dss/ports/strategy.py) · [StrategyRegistry](dss/kernel/registry.py) | 通过清单绑定策略身份、版本与资金分组。选股遍历 `enabled()`，复核持仓则按原 `strategy_id` 查找 |
| 工作单元（Unit of Work） | [SqliteLedgerAdapter](dss/adapters/sqlite_ledger.py) | `begin_cycle` 至 `finish_cycle` 之间的交易变更一起提交，提交前统一对账 |
| 发布与订阅（Observer） | [EventBus](dss/kernel/events.py) | 在进程内同步发布 `MarketSnapshotReady`、`StrategyFailed`、`OrdersPrepared`，持久化审计由账本负责 |

---

## 2. 每日执行主链路（盘中实时 vs 盘后本地仓）

[run_platform_daily](dss/platform_cli.py) 负责一次完整的交易会话。**先卖后买**使新仓预算基于已确认的卖出回款和剩余持仓市值。**数据异常时限制新增风险**，同时保留有可靠价格和交易条件的持仓退出路径。

```mermaid
sequenceDiagram
    autonumber
    actor Trigger as CLI / OpenClaw
    participant CLI as 交易会话
    participant Guard as 模式守卫
    participant MD as 行情适配器
    participant Strat as 策略注册表
    participant Kernel as 交易内核
    participant Broker as 模拟经纪商
    participant Ledger as SQLite 账本

    Trigger->>CLI: run [--date YYYYMMDD] [--dry-run]
    CLI->>Guard: 检查运行模式与全局停机开关
    CLI->>MD: snapshot(trade_date, as_of)
    alt 本地仓已有当日日线
        MD->>MD: 核查指数、市场宽度与历史区间
    else 盘中尚无当日日线
        MD->>MD: 请求主板股票与上证指数 sh000001
        MD->>MD: 校验日期和覆盖率，内存合成当日 Bar
    end
    alt 行情不可用或日期不符
        MD-->>CLI: DataUnavailable 或无效快照
        CLI->>CLI: blocked_by_data，禁止新开仓
    else 数据完整
        MD-->>CLI: MarketSnapshot
    end
    CLI->>Ledger: 读取持仓、现金与历史信号预算
    CLI->>Ledger: 绑定策略版本、清单、代码和费用标识
    CLI->>Strat: ReviewPositions 按持仓原策略复核
    Strat-->>CLI: HOLD / STOP_LOSS / TARGET / TIME_STOP
    opt 允许落账且卖出通过 T+1 与可交易性检查
        CLI->>Broker: 提交卖单并模拟成交
        CLI->>Ledger: 更新持仓，记录退出和费用
    end
    CLI->>CLI: 按持仓权益调整重估风险，检查冷却与恢复预算
    CLI->>Kernel: run_once 复用本轮行情与卖出后的组合
    Kernel->>Strat: 遍历 enabled() 策略生成信号
    Kernel->>Kernel: AllocateCapital 分配资金，RiskManager 复核
    opt 允许落账且存在获批委托
        Kernel->>Broker: OrderService 提交 OrderIntent
        Broker-->>Kernel: 受理结果
    end
    Kernel-->>CLI: 信号、受理结果与拦截原因
    opt paper 且非 dry-run 且全局停机未生效
        CLI->>Broker: 仅对已受理的新买单模拟成交
        CLI->>Ledger: 核对现金流和归因，提交净值、决策与绩效观察
    end
    CLI-->>Trigger: platform_daily_YYYYMMDD.md / .json
```

- **时间与行情质量**　盘中按当日在市、实际请求的主板股票核算覆盖率，当日报价有效率低于 95% 时阻止新增仓位。上证指数单独请求 `sh000001`，避免与 `000001.SZ` 混淆。临时合成的当日行情只用于内存计算。
- **持仓与风险**　持有期按交易日历计算。缺少报价时沿用上次估值并标记 `stale`，该股不模拟卖出，本轮停止开新仓。卖出受阻时保留持仓，未成交的卖单不释放现金。
- **信号与成交**　单个策略产生信号时出错，内核记录 `StrategyFailed` 并继续处理其他策略。已生成但在资金分配阶段被拒绝的信号仍可能占用冷却额度。未受理的买单不会产生模拟成交。
- **运行入口**　日常路径由入口协调持仓退出和净值核算，新增仓位交给 [TradingKernel.run_once](dss/kernel/kernel.py)。装配器还提供 `RunDailyCycle`，排查 14:30 的执行结果时应从 `run_platform_daily` 跟踪。

---

## 3. 策略清单与运行模式

### 3.1 策略清单（[config/strategies.json](config/strategies.json)）

| Strategy ID | Sleeve | 状态 | 持仓周期 | 资金权重 | Regime Policy | 每日上限 / 冷却 | 核心逻辑 |
|---|---|---|---|---:|---|---|---|
| `size-switch-v1` | `size-switch-v1` | 模拟启用 | 1–5 日 | 100% | `rotation-v1` | 1 / 5 日 | 主板小市值，风格走弱转大盘低波 |

`active-short` 将 10 万元全部纳入预算，按最新权益复投，无固定现金预留。每笔计划止损风险上限为权益的 0.8%，单股市值最多 20%，当前策略最多 3 只。建仓时通常最多用 60%，下行市场策略市值上限为 55%。组合总计划止损风险最多 4%。停牌、跳空与成交费用会影响实际损失。整手取整后估算含滑点的往返成本，超过 0.30% 不开仓。旧策略停止产生新信号后仍可按原规则复核存量持仓。

[SizeSwitch](dss/strategies/short_rotation.py) 在主板上市至少 180 天、20 日均成交额至少 2,000 万元且满足交易条件的股票中，用市值最小的 300 只观察小盘股走势。若这组股票的 20 日收益中位数不高于 −5% 且 5 日收益中位数为负，策略转向大市值、低相对波动股票。其他时间优先选小市值股票。最终候选还需满足当日涨跌幅绝对值小于 5%、量比小于 1.5 等要求。

[RotationRegimePolicy](dss/domain/regime.py) 独立判断是否允许开仓及策略市值上限。持仓从 T+1 起在决策时点检查 4% 止损、6% 止盈和持有满 5 个交易日的时间退出，无法卖出时顺延。分钟采集不会触发止损。

**时点与权益**

盘中个股和上证指数必须提供同日行情时间，排除未来或超过 60 秒的报价后重新核算股票覆盖。14:30 缺报价不能用当天收盘价或昨收模拟成交。分钟仓快照完成数据提交后才确认可用时间。CSV 与单股决策补录仅参与盘后兼容读取。

以昨日原始收盘和今日参考昨收的比率衔接价格，滚动特征按当日价格尺度表达。持仓期间的衔接事件写入 `position_adjustments`，按标的持仓和日期去重。模拟账户按分配再投资等价份额估值，退出时结清调整项，保留原始买入股数、交易价格及费用。该估算不包含真实分红到账时间、股息税和碎股交收。手动交易应核对实际持仓变动。

**成本模型与计算示例**

[FeeModel](dss/ledger/fees.py) 默认参数为双边佣金各 0.025%（每笔最低 5 元）、卖出印花税 0.05%、双边过户费各 0.001%、单边滑点 5 个基点。下表按买卖同价计算，展示最低佣金如何影响小额交易。参数是模拟模型的假设。

| 单边金额 | 双边佣金 | 印花税 | 双边过户费 | 双边滑点 | 往返总额 | 成本占比 | 仅看成本条件 |
|---:|---:|---:|---:|---:|---:|---:|---|
| 5,000 元 | 10 元 | 2.50 元 | 0.10 元 | 5 元 | 17.60 元 | 0.352% | 拒绝 |
| 20,000 元 | 10 元 | 10 元 | 0.40 元 | 20 元 | 40.40 元 | 0.202% | 通过 |

配置中的 `risk_per_trade_pct=0.008` 是比例，表示 0.8%。`max_round_trip_pct=0.30` 使用百分点，表示 0.30%。成交价取决策报价，滑点单独计入成本。统计净收益时只扣一次。

### 3.2 运行模式矩阵

| 运行场景 | 行情源 | 执行行为 | SQLite v3 账本写入 |
|---|---|---|---|
| `off` / `shadow` | `PlatformMarketDataAdapter` | 日常入口预演交易计划并出报告 | 不提交本轮成交 |
| `paper` | `PlatformMarketDataAdapter` | 按决策报价模拟成交，单独核算费用与滑点 | 默认写入 `data/decisions.db` |
| `--dry-run` | 沿用所选行情源 | 可更新行情缓存并生成报告 | 不提交本轮成交 |
| 历史组合回放 | `PanelFeed` | `replay_day` 调用日常模拟会话 | 每个场景独立使用 `ledger.db` |
| 通用回测装配 | `WarehouseMarketDataAdapter` | `build_platform("backtest", …)` 默认从日线仓读取 | 调用方提供独立账本 |
| `live` | — | 尚未接入券商，抛出 `NotImplementedError` | 禁止真实下单 |

`.env.example` 选择 `paper`，未设置 `TRADING_MODE` 时 [Config](dss/config.py) 回退到 `off`。历史组合回放和通用回测通过专用入口启动。日常 CLI 的 `--mode` 仅接受 `off`、`shadow`、`paper`。

### 3.3 持续交易回测

```bash
.venv/bin/python scripts/compare_active_short.py --windows dev extended holdout
.venv/bin/python scripts/compare_active_short.py --windows dev extended --research
```

[对照脚本](scripts/compare_active_short.py) 将每个方案的结果写入独立目录，并汇总到 `summary.csv`、`daily.csv` 和 `positions.csv`。

`dev` 从 2022-05-05 到 2026-12-04，`extended` 从 2021 年初至 2022-05-04，均用于开发。`holdout` 为 2020 年历史留出期。每段用 10 万元独立启动，段内跨年结转。行情仓需覆盖各段及至少 120 个自然日预热期。各场景均用独立账本，输出清单、净值、逐笔归因及汇总。

`old` 是上一版，`sized` 仅调整其资金配置，`switch` 为当前版本。以上持续交易场景仅记录账户暂停信号。`_tax` 按交易日调整卖出印花税和过户费，同时影响开仓成本过滤。`_pause` 执行模拟冷却及恢复规则，`switch_sticky` 对照旧版暂停后无人恢复，不能将持续交易的收益当作无人值守的结果。`--research` 还会在开发数据上重放第一轮双策略 `new`、只运行小市值的 `core` 和 `full`、回撤配小市值的 `pair`。更早的策略比较保留在 `scripts/compare_short_term.py`。

运行 `.venv/bin/python scripts/compare_active_short.py --review` 可复核四种组合的持续交易、分阶段恢复、旧版暂停与历史费率场景。连续回放使用本地日线，按相同区间和初始资金对照扣费后收益、胜率、最大回撤、成交次数与平均仓位。比较 `switch` 与 `switch_pause` 可以观察账户暂停对结果的影响。2020 年留出区间早于开发期，后续仍需进行前向验证。日线回放无法还原历史 14:30 的实际报价。

---

## 4. 数据与持久化架构

### 4.1 存储边界

日线仓、分钟库与交易账本分别管理自己的写入事务。单独存放分钟行情可以避免采集器与 14:30 决策争用同一数据库的写锁。**同一模拟账户的资金、持仓、成交与净值始终保存在统一账本中**，本金不参与文件命名。

| 数据库 | 默认路径 | 职责与主要数据 |
|---|---|---|
| 行情本地仓 | `data/warehouse/market.db` | [TushareBatchClient](dss/data_layer/batch_client.py) 按日期批量同步 `daily`、`index_daily`、`daily_basic`、`stock_basic`、`stock_st`、`breadth`、`trade_cal` 等，供特征计算与历史回放使用 |
| 分钟行情库 | `data/minute_data/minutes.db` | [MinuteStore](dss/data_layer/minute_store.py) 保存批量报价快照和采集质量记录，兼容旧分钟线 |
| 交易账本 v3 | `data/decisions.db` | [SqliteLedgerAdapter](dss/adapters/sqlite_ledger.py) 管理日常账户、订单、成交、持仓、净值与决策快照 |

### 4.2 账本模型与事务一致性

[账本结构](dss/ledger/schema.py) 通过 `position_id` 串联持仓与委托，通过 `order_id` 串联委托与成交。`strategy_id` 记录策略归属，`sleeve_id` 记录同一账户内的资金分组。

| 记录 | 核查问题 |
|---|---|
| `positions`、`orders`、`fills` | 哪笔委托产生了成交，如何改变持仓，扣除了多少费用与滑点？ |
| `decisions`、`data_snapshots` | 当时看到了哪些行情、策略参数和判断依据？ |
| `session_signals`、`risk_events` | 为什么标的仍在冷却，账户何时暂停或恢复？ |
| `daily_marks`、`strategy_pnl`、`equity_snapshots` | 持仓如何估值，各策略的净盈亏能否解释账户权益变化？ |
| `performance_versions`、`performance_sessions` | 当日使用哪个代码和费用版本？哪些成交和未平仓盈亏应该归入该版本？ |

允许落账时，`begin_cycle` 通过 `BEGIN IMMEDIATE` 开启事务并核对历史本金。入口拒绝向已有后续净值的账户倒插交易。提交前校验下列两项恒等式，每项允许的绝对误差为 0.02 元。

```text
现金 + 持仓市值 = 初始本金 + 累计已实现净盈亏 + 当前未实现净盈亏
账户权益 − 初始本金 = 各策略净盈亏之和
```

- **幂等性**　订单服务按幂等键去重，账本检查 `fill_id`，数据库对非空 `client_order_id` 和未平仓的 `(ts_code, strategy_id, sleeve_id)` 分别设置唯一索引。
- **异常恢复**　提交前出错，连接关闭时回滚未提交的交易变更。报告在 `finish_cycle` 之后写入。报告缺失时先核查当日净值与成交，再决定是否补跑。
- **历史隔离**　迁入的旧追踪池记录标记为 `legacy=1`，与当前模拟账户的持仓及绩效分开。单日历史补跑和连续回放分别使用隔离的账本与报告目录。

### 4.3 分钟行情留存与时点查询

OpenClaw 在 09:30 和 13:00 启动，按北京时间每分钟约第 8 秒采样，覆盖 09:30–11:30、13:00–15:00。场次开始时读取交易日历和沪深在市主板清单，含 ST 和停牌股。清单请求失败时降级到本地日线仓并告警。指数单独取价，覆盖上证指数、深证成指、上证50、沪深300、中证500、中证1000、创业板指。

数据写入 `data/minute_data/minutes.db`（可配置 `MINUTE_DATA_DIR`），SQLite WAL 支持盘中并发读取。精确决策报价仍查交易账本。14:30 策略继续独立取实时价。

| 表 | 每日计划 | 数据语义 |
|---|---|---|
| `minute_quotes` | 242 轮 | 每 500 只股票一批，指数独立一批。最新价、买一卖一、日内开高低、昨收、当日累计量额和行情时间。缺失或失效的报价保留状态 |
| `stock_bars`、`minute_bar_batches` | 无 | 保留历史标准线与请求记录，当前不调取、不纳入快照验收 |
| `minute_batches`、`minute_runtime` | 每轮 | 股票池来源、应收、实收、有效数量、异常原因、整轮耗时和请求数 |
| `minute_index_releases` | 按需 | 14:58 过期指数补充报价的独立发布时间，保留原始快照 |
| `minute_imports` | 迁移时 | 已导入文件、SHA-256 和行数，防止重复导入 |

按时点查询分钟数据时，传入实际决策时刻 `as_of`，按北京时间筛选。14:30:00 尚未发布的 14:30 数据不能提前用于决策。快照截面默认要求 100% 有效，示例允许少量停牌，覆盖不足时抛出异常。标准线仅供读取已有库存，不会在线补取。旧 CSV 和决策补录没有可核验的整批发布时间，仅供非严格研究。股票和指数均为快照，不能据此推算分钟内高低价。

```python
from datetime import datetime
from dss.config import Config
from dss.data_layer.minute_store import MinuteStore

store = MinuteStore(Config.MINUTE_DATA_DIR)
now = datetime.now().replace(hour=14, minute=30, second=0, microsecond=0)
day = now.strftime("%Y%m%d")
quotes = store.cross_section(day, "14:29", as_of=now, min_coverage=0.98)
history = store.series(day, "000300.SH", as_of=now)
intervals = store.intervals(day, "600036.SH", as_of=now)
```

[分钟采集器](dss/interface_layer/minute_collector.py) 每场发布 121 轮快照。3,193 只股票加 7 个指数的正常采样需要 8 次批量报价请求。清单和日历每场单独刷新。遇到缺失、非法、日期错误或指数过期时按缺口重试一次。日志位于 `data/logs/minute_{morning,afternoon}_YYYYMMDD.log`。场次汇总和运维日报检查缺轮、覆盖、耗时和指数有效性，不调用受限的分钟 K 线接口。

14:58 首次采集仍按计划发布。若指数报价过期，采集器在该分钟第 53 秒对过期指数做一次批量重试。错过重试窗口、跨分钟返回或时间无效时保留异常。补充报价保留原始行情时间，只有发布后才参与截面、序列和覆盖统计。场次最长耗时包含延迟等待，不代表股票快照等待到该时刻才可查询。

`intervals` 只对连续、同场、已发布的实际采样点计算量额差，保留真实报价起止时间，跳过缺轮、午休、时间倒退和量额回退。报价时间不一定恰好相差一分钟，每场最多产生 120 条区间记录。旧标准线仍可通过 `bars` 读取，区间数据不会写入标准线表。

---

## 5. 仓库目录结构

下列目录树列出交易主链路、数据采集与策略研究的主要文件。`data/` 为运行时目录，`docs/` 为本地内部资料，两者均由 `.gitignore` 排除。

```text
decision-support-system/
├── config/
│   ├── strategies.json              # 日常生效的策略清单、开关与资金配置
│   ├── strategies_active.json       # 主动短线双策略对照
│   ├── strategies_short_v1.json     # 上一版短线组合基准
│   ├── strategies_rotation.json     # 轮动研究配置
│   └── strategies_p0.json           # 早期基准与回归测试配置
├── dss/
│   ├── platform_cli.py              # 平台统一入口与交易会话 run_platform_daily
│   ├── swing_cli.py                 # 短线 CLI，默认路由到 platform_cli
│   ├── bootstrap.py                 # 组合根，装配内核、用例及端口实现
│   ├── config.py                    # 环境变量、账户与运行目录
│   ├── domain/                      # 纯领域模型、组合、市场状态、风险与停机规则
│   ├── ports/                       # 行情、策略、经纪商、账本、日历、时钟等协议
│   ├── application/
│   │   ├── use_cases.py             # ReviewPositions、AllocateCapital 等用例
│   │   ├── session.py               # 交易日持有期、卖出后估值与策略预算
│   │   ├── regime_service.py        # 市场状态快照与策略级决策
│   │   └── order_service.py         # 订单幂等提交与受理结果
│   ├── kernel/                      # TradingKernel、注册表、事件总线与清单校验
│   ├── adapters/
│   │   ├── platform_market_data.py  # 日常行情、历史同步与盘中实时合成
│   │   ├── warehouse_market_data.py # 本地日线仓行情适配器
│   │   ├── sim_broker.py            # 模拟委托与报价成交
│   │   └── sqlite_ledger.py         # 账本适配器、会话事务与风险事件
│   ├── strategies/
│   │   ├── short_rotation.py        # SizeSwitch 与轮动对照策略
│   │   ├── common.py                # 主板范围与候选过滤
│   │   └── edge.py                  # 信号预算、冷却与成本估算
│   ├── data_layer/
│   │   ├── batch_client.py          # Tushare 批量取数与缓存
│   │   ├── warehouse.py             # 日线行情仓
│   │   ├── minute_feed.py           # 股票池、指数与批量实时报价
│   │   ├── minute_store.py          # 分钟库事务、时点查询、覆盖检查与备份
│   │   └── minute_data_repo.py      # 分钟数据访问与旧 CSV 兼容读取
│   ├── analysis_engine/             # 特征面板与市场状态分类
│   ├── risk_management/             # 风险定仓与账户暂停规则
│   ├── ledger/                      # SQLite v3 表结构、费用模型、执行与历史导入
│   ├── backtest/
│   │   ├── prepare.py               # 日线面板和市场状态预计算
│   │   ├── replay.py                # PanelFeed 与日常交易会话的连续回放
│   │   ├── strategy_backtest.py     # 单策略回测
│   │   └── walk_forward.py          # 滚动窗口验证
│   ├── performance/
│   │   ├── identity.py              # 执行源码、清单、费用与风控指纹
│   │   ├── behavior.py              # 启用策略依赖和组合交易规则
│   │   ├── continuity.py            # 只读合并同规则持仓归属
│   │   ├── trace.py                 # 离线回放逐日差异
│   │   ├── observations.py          # 盘中观察与开仓版本归属
│   │   ├── metrics.py               # 交易和账户统计
│   │   ├── windows.py               # 分期净值、成本、持续性与基准
│   │   ├── monitor.py               # 阶段表现、偏差和周报
│   │   └── trials.py                # 试验登记与版本对照
│   ├── controls/                    # 运行模式与全局停机开关
│   ├── governance/                  # 审计、监控与运维告警
│   ├── ops/                         # 备份、收盘补采、交易日历及在市和退市清单
│   ├── interface_layer/
│   │   ├── minute_collector.py      # 上午场、下午场分钟采集入口
│   │   └── tail_analysis.py         # 独立尾盘分析入口
│   ├── decision_core/               # 旧版追踪池与尾盘预筛选
│   ├── optimization_engine/         # 尾盘推荐反馈与验证
│   └── llm_analyst/                 # 旧链路和专项研究的可选增强模块
├── scripts/
│   ├── review_changes.py            # 预览并隔离选定的 CodeRabbit 送审文件
│   ├── local_review.py              # 工作区与 Git 暂存快照本地校验
│   ├── validate_strategy.py         # 同源回放和试验记录
│   ├── validation_worker.py         # 隔离执行受检版本
│   ├── compare_active_short.py      # 新旧组合、资金配置、成本和暂停规则对照
│   ├── replay_portfolio.py          # 跨交易日连续回放
│   ├── summarize_replay.py          # 组合、每日净值与持仓归因汇总
│   ├── probe_minute_feed.py         # 隔离临时库的真实接口测速
│   ├── migrate_minutes.py           # 历史 CSV 迁移与分钟库在线备份
│   ├── minute_coverage_report.py    # 全市场批次及持仓、信号的分钟覆盖
│   ├── sync_close.py                # 交易日盘后补齐日线与迟到的辅助数据
│   └── generate_ops_report.py       # 盘后行情同步与运维日报
├── tests/
│   ├── test_architecture/           # AST 依赖规则、入口与反模式检查
│   ├── test_contracts/              # 策略和适配器契约
│   ├── test_application/            # 交易会话与组合回归
│   ├── test_data/                   # 日线仓、分钟采集、可见时间与迁移
│   ├── test_strategies/             # 策略行为与边界条件
│   ├── test_ledger/                 # 账本迁移、幂等与交易限制
│   └── test_backtest/               # 回测与数据泄漏检查
├── data/                            # 本地生成，不随 Git 发布
│   ├── warehouse/market.db          # 日线行情仓
│   ├── minute_data/minutes.db       # 批量分钟快照与采集状态
│   ├── decisions.db                 # 统一模拟交易账本
│   ├── replays/                     # 历史补跑隔离目录
│   ├── validation/                  # 本地试验、历史对照和前向验证记录
│   ├── reports/                     # 交易报告、覆盖率与运维日报
│   └── audit/                       # 决策审计与异常告警
├── docs/                            # 本地 ADR 与运维资料
├── openspec/
│   ├── specs/                       # OpenSpec 主规范
│   └── changes/archive/             # 已归档变更提案与设计文档
├── AGENTS.md                        # 开发、复核及变更归档流程
├── .githooks/pre-commit              # 本地提交前检查
├── .coderabbit.yaml                  # CLI 托管审查规则，远程 PR 自动审查关闭
├── SKILL.md                         # OpenClaw Skill 接入与运行说明
├── pyproject.toml                   # 包元数据、依赖与命令入口
└── .env.example                     # 环境变量模板
```

---

## 6. 快速开始与常用命令

### 6.1 环境与配置

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp -n .env.example .env
```

在仓库根目录执行以上命令，再编辑本地 `.env`。日常轮动策略只需要行情凭据，无需配置大模型。

```bash
# Tushare 数据源 Token（必填）
TUSHARE_TOKEN=your_tushare_token

# 平台模式与模拟账户初始权益
TRADING_MODE=paper
ACCOUNT_EQUITY=100000
DB_PATH=./data/decisions.db

# LLM 配置（可选，仅旧链路或专项分析需要）
DSS_LLM_PROVIDER=deepseek
DSS_QUICK_THINK_LLM=deepseek-chat
DEEPSEEK_API_KEY=sk-xxx
DSS_LLM_BACKEND_URL=https://api.deepseek.com
```

### 6.2 平台日常运维命令

默认模拟账户本金为 10 万元，使用 `data/decisions.db`。本金与文件名独立。切换前的交易和净值保留在同库 `archive_*` 表，使用 `.venv/bin/python -m dss.platform_cli history --include-legacy` 查看历史平仓。旧记录不参与当前资金、持仓、风控与绩效计算。日常执行按当时报价模拟，原有费用和滑点仍计入成本。指定历史日期或本地仓回退至往日时，默认使用 `data/replays/YYYYMMDD/` 中的独立账本和报告。

模拟账户连续 5 笔扣费后亏损或本轮权益回撤达到 10% 时，只处理退出。触发日记为第 0 日。自第 5 个交易日起，数据有效且至少一个启用策略允许开仓时，系统记录恢复事件并重设本轮风控统计起点。恢复日起 5 个交易日内新仓风险预算减半，之后恢复常规预算。期间再次触发可重新暂停。累计净值、历史回撤和持仓不会清零。10% 是暂停触发值，账户全程回撤仍可能超过该值。

用 `.venv/bin/python -m dss.platform_cli status` 查看暂停原因。升级前的人工暂停与全局手动停机不会自动解除。人工复核后可用 `.venv/bin/python -m dss.platform_cli reset-risk --reason "填写复核结论"` 恢复账户风控。全局停机仍由 TradingGuard 独立控制。

同日重复执行保留首次持久化报告，后续文件用 `attempt_日期_时间_标识` 命名。当次买卖列表只包含新增指令，`daily_fills` 供核对当日累计成交，勿重复跟单。运维日报优先读取原子更新的 `platform_latest_YYYYMMDD.json`，试运行不会更新它。

盘后独立执行 `.venv/bin/python scripts/generate_ops_report.py --sync-close` 可补齐行情并核查当天是否漏跑。分钟采集只请求批量实时快照，历史分钟线接口不参与运行。连续历史对照用 `.venv/bin/python scripts/replay_portfolio.py`，输出目录中 `fixed` 执行暂停，`observe` 仅记录触发情况并继续模拟交易，均使用隔离账户。

```bash
# 1. 交易日 14:30 运行，以下两个入口任选一个
.venv/bin/python -m dss.platform_cli run
.venv/bin/python -m dss.swing_cli run                      # 等价默认路由

# 2. 试运行（产出报告，不提交本轮模拟成交）
.venv/bin/python -m dss.platform_cli run --dry-run

# 3. 指定历史交易日回放 / 不联网仅用本地仓
.venv/bin/python -m dss.platform_cli run --date 20261208 --no-sync --dry-run

# 4. 查看当前持仓、历史绩效、平台健康状态、只读导出旧追踪池
.venv/bin/python -m dss.platform_cli pool
.venv/bin/python -m dss.platform_cli history
.venv/bin/python -m dss.platform_cli status
.venv/bin/python -m dss.platform_cli export-legacy

# 5. 手工登记会改变账本，日常模拟已记录的交易无需重复登记
.venv/bin/python -m dss.platform_cli buy 000001.SZ --price 12.50 --qty 1000
.venv/bin/python -m dss.platform_cli sell 000001.SZ --price 13.10

# 6. 生成平台运维日报
.venv/bin/python scripts/generate_ops_report.py --date 20261208

# 7. 应急回滚至旧版 SwingOrchestrator（不建议日常使用）
DSS_LEGACY_SWING=1 .venv/bin/python -m dss.swing_cli run --dry-run
```

正常的 14:30 模拟会话应在 `data/reports/platform_daily_YYYYMMDD.json` 中看到 `run_kind=intraday`、`mode=paper` 和 `persisted=true`。核对 `quote_time`、`quote_coverage_pct` 与当日净值。没有新成交时检查 `blocked_by_data`、`risk_pause` 和 `failures`。盘后重跑会读取更新的行情，复盘时优先查看原始报告和账本快照。

#### 绩效验证与周报

15:20 运维日报在计算持仓天数前检查当日日历。缺少当天记录时，批量校验并补齐截至当日的 31 个自然日。无法确认开市状态时提示日历异常，不猜测漏跑。若日线、市值或两个指数尚未发布，保留待同步状态。

OpenClaw 工作日 18:15 独立运行 `.venv/bin/python scripts/sync_close.py`，核实交易日后补采，同时刷新日历和在市、退市证券状态，保留历史证券。核对 `data/reports/close_sync_YYYYMMDD.json` 中的 `status`、`symbols`、`pending_auxiliary` 和 `empty_auxiliary`，清单同步失败时另有 `symbols_error` 且命令返回非零。涨跌停或 ST 列表空值可能来自发布时间或当日没有记录，不能据此认定核心同步失败。该命令无交易、无消息投递，不替代 14:30 交易入口。

每日仍在 14:30 运行原交易命令。账本沿用 v3，首次运行自动增加两张表。每个交易日按行情时间保留第一次有效的 14:30 模拟观察。收盘重跑、其他分钟、回放、历史补跑和行情阻断单独标记，试运行不写入。持仓的版本归属固定在买入时，退出决策另记当时的运行版本。历史缺少身份的仓位归入 `unknown`，不回填为当前版本。

**三种身份各有用途。** 账本的 `run_id` 保存源码、清单及费用等运行信息。绩效 JSON 用 `software_run` 关联原始运行，`run_id` 表示组合验证身份，`strategies` 下的 `validation_id` 表示各策略规则。策略统计按账户本金和实际净贡献计算，受组合仓位约束影响。周报展示合并后的归因，原始开仓归属保留在账本。

| 变更 | 组合前向 | 策略前向 |
|---|---|---|
| 独立分钟采集、运维报告、注释、未启用策略 | 延续 | 延续 |
| 资金分配参数、交易费率或组合风控 | 重新验证 | 信号规则未变的策略延续 |
| 修改启用策略的选股、退出、信号预算或决策行情 | 重新验证 | 受影响的策略重新验证 |

每个连续阶段以首日原始运行的事前登记为准，后续软件维护不移动起点。规则停用后重新启用会开始新阶段。无登记、缺日、非盘中成交或基准不足时不能判为验证完成。历史身份无法确认时保留原始边界。备份时连同账本保留整个 `data/validation/`，包含原始登记以及已核验旧运行的 `continuity.json`。恢复关系不修改账本，也不改写原登记时间。

已有盘后命令 `.venv/bin/python scripts/generate_ops_report.py` 生成以下记录。版本交接初期有旧仓或旧仓成交的日期保留在账户统计中。前向窗口从首个无旧仓及其成交的观测日固定起算。尚无平仓时胜率和单笔期望显示为不可用。历史对照的数据缺口只作为提示，实际越过阈值才标记绩效偏差。

| 文件 | 核查内容 |
|---|---|
| `data/reports/ops_report_YYYYMMDD.md` | 账户汇总、14:30 分期表现、数据质量及预警 |
| `data/reports/performance_YYYYMMDD.json` | 近 20、60、120 个有效观测日、累计、本周、本版本连续运行期及按买入版本归因的指标 |
| `data/reports/performance_weekly_YYYY-Www.md` | 每个 ISO 周一份，随当周日报更新，补旧日报不会用早期结果覆盖后续周报 |
| `data/validation/forward/<组合验证标识>/<起始日>.json` | 事前登记状态和连续运行期的首 60 个有效观测日，达到 60 日后固定窗口 |
| `data/validation/strategy_forward/<策略验证标识>/<起始日>.json` | 各策略独立的登记、交接、样本和净贡献 |

区间净损益包含已实现损益和浮盈亏变化。费用、滑点按发生日计，胜率、单笔期望和利润因子按已退出交易的双边扣费结果计。组合收益从上一观测点净值起算，首次观测从本金起算。分版本曲线按账户本金加该版本累计净贡献计算。跨版本残仓可能影响组合，周报保留开仓归属。沪深 300 价格指数仅用同起止点比较，缺期前基准时从首个共同观测点开始。基准缺失或样本不连续会标记缺口。

**预警只供复核。** 完整窗口内至少 10 笔平仓、净亏损且利润因子小于 1 时提示走弱。少于 30 笔单独提示小样本。存在同版本历史对照时，净收益或回撤差异达到 5 个百分点、胜率差异达到 10 个百分点、平均仓位差异达到 20 个百分点或单笔期望差异达到 1 个百分点会提示偏差。日线与盘中取价时点不同，偏差不能直接解释为成交误差。既有账户风控独立执行，绩效模块没有启停和调仓权限。

### 6.3 分钟采集与独立辅助子系统

```bash
# 超短线尾盘分析（14:30 后买入，次日早盘卖出参考）
.venv/bin/python -m dss.interface_layer.tail_analysis --top 5

# 分钟级数据采集与覆盖检查
.venv/bin/python -m dss.interface_layer.minute_collector --session morning
.venv/bin/python -m dss.interface_layer.minute_collector --session afternoon
.venv/bin/python scripts/minute_coverage_report.py --date 20261211

# 尾盘推荐反馈验证与权重优化闭环
.venv/bin/python -m dss.optimization_engine.run_feedback_loop --mode verify-optimize
```

### 6.4 分钟库迁移、备份与测速

```bash
# 旧 CSV 幂等导入，保留原文件
.venv/bin/python scripts/migrate_minutes.py
# 在线备份到尚不存在的单文件，包含已提交的 WAL 内容并校验完整性
.venv/bin/python scripts/migrate_minutes.py --backup /tmp/minutes-backup.db
# 收盘接口测速，临时库隔离，默认对照本地最近收盘日，不检查盘中新鲜度
.venv/bin/python scripts/probe_minute_feed.py --rounds 5
```

---

## 7. 测试体系与规范治理

### 7.1 分层测试

```bash
# 排除 tests 根目录的外部接口探测脚本
.venv/bin/python -m pytest -q tests/test_*/
```

- **架构守卫测试** [test_architecture](tests/test_architecture/) 使用 AST 校验依赖边界，检查策略是否引入回测专用分支。
- **契约测试（`tests/test_contracts/`）** 验证策略 Protocol 契约、多行情/账本适配器等价性，以及 `SystemClock.now_iso()` 带连字符/带时区 ISO 时间戳在所有时间边界消费者中的一致性（当日放行 + 未来行阻断）。
- **端到端与单元回归（`tests/test_application/`、`test_strategies/`、`test_ledger/`、`test_backtest/`）** 覆盖真实 `PlatformMarketDataAdapter` 盘中合成端到端链路、T+1 约束、同股/相关性/Kill-Switch 组合压力测试、账本 v3 幂等与迁移。
- **交易一致性测试** [test_platform_p0.py](tests/test_application/test_platform_p0.py) 覆盖事务回滚、缺价估值、拒单、风险暂停与历史回放隔离。
- **分钟数据测试** [test_minute_feed.py](tests/test_data/test_minute_feed.py) 覆盖批量重试、时点过滤、分钟线接口异常与历史迁移。

### 7.2 规范与架构文档

- **OpenSpec 主规范** [openspec/specs/](openspec/specs/)（涵盖 `local-development`、`minute-market-data`、`short-term-rotation`、`strategy-platform`、`data-quality`、`market-regime`、`portfolio-allocation`、`risk-management`、`trade-execution`、`backtest-validation` 等，可通过 `OPENSPEC_TELEMETRY=0 openspec validate --all --strict` 校验）。
- **OpenClaw 接入文档** [SKILL.md](SKILL.md)。
- **本地内部文档（`docs/` 已在 `.gitignore` 中排除，仅保留在本地）** 架构决策记录 `docs/adr/0001~0005`、运维手册 `docs/platform-operations.md`、实盘上线检查清单 `docs/live-checklist.md`。

### 7.3 本地开发与提交检查

开发代理从 [AGENTS.md](AGENTS.md) 读取流程。先核对相关契约，行为变化先写 OpenSpec 与失败场景，完成后验证、同步并归档。纯文档修改只需检查格式和规范。OpenClaw 的 14:30 决策与分钟采集独立运行。

开发环境使用第 6.1 节的 `.[dev]` 依赖及本地 OpenSpec CLI（本次验证版本 2.3.0）。Git 所在终端需要能从 PATH 找到 `openspec` 和 Node.js。新克隆需启用一次钩子。若已有自定义钩子，应将检查接入原流程，避免覆盖。

```bash
git config --get core.hooksPath
# 确认没有其他 hooksPath 或自定义 .git/hooks 后执行
git config --local core.hooksPath .githooks

# 开发中检查当前工作区，或在提交前复查暂存快照
.venv/bin/python scripts/local_review.py
.venv/bin/python scripts/local_review.py --staged
```

| 提交范围 | 自动检查 |
| --- | --- |
| 仅 Markdown | 暂存差异格式、OpenSpec 严格校验 |
| 代码、工具或配置 | 另检查 JSON、审查配置、Ruff 和分层 pytest |
| 业务代码、业务脚本或生效配置 | 另要求同次暂存主规范、变更规范或分层回归测试 |
| 策略执行代码、回放入口或策略清单 | 自动隔离回放 HEAD 与受检快照，登记试验和对照结果 |

暂存检查从 Git 索引导出临时副本，未暂存的修复不会掩盖错误。副本不含忽略的 `.env` 和 `data/`，依赖旧交易池的测试会跳过。测试不包含根目录下的外部行情探测脚本。钩子只检查可自动判定的条件，不能判断测试是否充分，不能替代人工复核或收益对照。

研发检查以 HEAD 为基线。交易实现变更验证默认启用清单，单独调整的 `config/strategies*.json` 也逐一验证。研究新策略时提供独立的候选清单，不修改日常启用状态。多次未提交的优化都与同一 HEAD 对照，所有不同试验均保留。仅工作区和提交检查会触发自动对照，日常交易不回测。

自动检查用本地行情仓只读事务固定同一批数据。固定截至 2026-12-04 的 180 个交易日，前 120 日开发、后 60 日历史复核，各段以 10 万元重新开始。两版按相同日期、主板股票池和费用运行各自的交易及风控代码。遇到有停牌记录的缺价持仓，保留原有估值和交易限制。缺少数据或执行错误时报告验证未完成。业绩未通过只输出提示。双倍成本压力在相同成交上额外扣一次已计费用与滑点。

本地检查沿启用策略、行情适配器和交易入口的静态依赖检查语法树，逐日核对候选、拒绝、买卖、实际成交、持仓、风险状态及账户。组合标识未变却出现差异时检查失败，请核对依赖和输入。相同收益不能证明规则等价。动态加载、外部参数及影响交易的新增入口需要显式纳入指纹并补回归。共享执行代码的结构性重构无法自动证明等价时保守分期，需核查变更范围、原始事前登记和逐日对照后才可合并。

试验记录写入 `data/validation/trials/`，对照结果见 `comparisons/<标识>/comparison.md` 与同目录 JSON。输入相同时可复用。手动单策略与组合研究另存 `research/`，不与自动验证混算。日常前向样本按 `references/` 的同版本事前登记对照。历史复核窗口已经见过，必须与前向结果分列。历史短窗口用于研发回归，正式评估仍要求跨年度、样本外、成本和过拟合验证。

研究评价的持仓日下限为 60%，连续空仓上限为 20 日。缺少必要统计量、样本外、过拟合或压力测试证据不能通过。有效交易规则变更后按受影响范围单独观察，禁止按评价结果自动替换策略。详细规则见 [gates.py](dss/backtest/gates.py)。

只在当前工作副本撤销钩子可用 `git config --local --unset core.hooksPath`（仅适用于当前值为 `.githooks` 的情况）。

### 7.4 CodeRabbit CLI 托管审查

开发代理在本地验证通过后按 [AGENTS.md](AGENTS.md) 主动审查代码变更。使用已登录的 CodeRabbit CLI（验证版本 0.9.9）和 [.coderabbit.yaml](.coderabbit.yaml) 中的项目规则。Git 钩子保持离线。远程 PR 自动审查关闭，不影响 CLI 主动审查。

```bash
# 示例，先核对从 HEAD 到工作区的差异，包含未暂存改动
.venv/bin/python scripts/review_changes.py dss/platform_cli.py tests/test_application/test_platform_p0.py
# 确认文件内容后联网送审
.venv/bin/python scripts/review_changes.py --send dss/platform_cli.py tests/test_application/test_platform_p0.py
```

工具仅在临时 Git 仓库中放入选定文件及审查规则。托管服务可读取送审源码，请先排除凭据、数据、日志与无关改动。逐项判断发现并验证修复。额度、登录或连接异常须单独报告，不自动使用额外付费额度。日常决策与分钟采集不执行审查。
