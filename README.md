# DSS — A 股多策略交易决策支持平台（v13.0）

> **定位**：面向 A 股主板的模块化单体（Modular Monolith）多策略交易决策支持系统，采用 **DDD 限界上下文 + 六边形架构（Ports & Adapters）** 设计，同时可作为独立 CLI 与 [OpenClaw Skill](SKILL.md) 运行。
>
> **运行边界**：当前未接入真实券商自动下单。系统默认以 `TRADING_MODE=paper` 运行——每日产出人工交易参考报告，并将模拟成交、持仓与净值幂等持久化至 SQLite v3 账本（`data/decisions.db`）用于复盘与策略迭代；`live` 模式显式 fail-closed（抛出 `NotImplementedError`）；旧版 `SwingOrchestrator` 仅作为应急回滚路径保留（`--legacy` / `DSS_LEGACY_SWING=1`）。

---

## 1. 系统架构

### 1.1 六边形分层架构总览

系统遵循**依赖倒置原则（DIP）**：核心领域层零外部依赖，应用用例与可插拔策略仅面向 `dss/ports/` 声明的 Protocol 接口编程；基础设施适配器通过组合根（[bootstrap.py](dss/bootstrap.py) / [platform_cli.py](dss/platform_cli.py)）按运行模式注入，确保同一策略在 `backtest` / `off` / `shadow` / `paper` 间**只替换适配器、不改一行策略代码**。

```mermaid
flowchart TB
    subgraph Driving["Driving Adapters · 入口与调度层"]
        CLI["CLI 入口 (platform_cli / swing_cli)"]
        Skill["OpenClaw Skill (SKILL.md)"]
        Ops["运维与研究脚本 (scripts/)"]
    end

    subgraph Composition["Composition Root · 装配与守卫"]
        Boot["平台装配器 (bootstrap.py)"]
        Guard["交易模式与熔断守卫 (TradingGuard / KillSwitch)"]
    end

    subgraph AppKernel["Application & Kernel · 应用编排层"]
        UC["用例编排 (GenerateSignals / AllocateCapital / ReviewPositions / RunDailyCycle)"]
        Kernel["交易内核 (TradingKernel / StrategyRegistry / EventBus)"]
        RegimeSvc["市场环境与数据审计 (regime_service / data_audit)"]
        Features["统一特征面板引擎 (analysis_engine/features)"]
    end

    subgraph Strategies["Pluggable Strategies · 可插拔策略层"]
        S1["size-switch-v1 · 小市值"]
        S2["size-switch-v1 · 大盘低波"]
    end

    subgraph Core["Core Domain & Ports · 领域核心与端口"]
        Domain["纯领域模型 (Bar / Signal / OrderIntent / Position / Regime / Risk / KillSwitch)"]
        Ports["端口协议 (MarketDataPort / BrokerPort / LedgerPort / ClockPort / CalendarPort / StrategyPort)"]
    end

    subgraph Driven["Driven Adapters · 基础设施适配器"]
        PMD["PlatformMarketDataAdapter (本地仓 + 盘中实时合成)"]
        WMD["WarehouseMarketDataAdapter (回测只读本地仓)"]
        LedgerAdp["SqliteLedgerAdapter (账本 v3 + UnitOfWork)"]
        SimBroker["SimBroker (A 股 T+1 / 费用模拟)"]
        SysClock["SystemClock / Notifier"]
    end

    subgraph Infra["External & Storage · 数据源与持久化"]
        Tushare["Tushare 批量 API & 盘中实时报价"]
        WhDB[("行情本地仓 data/warehouse/market.db")]
        LedgerDB[("交易账本 v3 data/decisions.db")]
        Reports["日报与审计产物 (data/reports / data/audit)"]
    end

    CLI --> Boot
    Skill --> CLI
    Ops --> Boot
    Boot --> Guard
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
    CLI --> Reports
```

### 1.2 依赖方向与自动化架构守卫

架构边界不仅停留在文档约定，而是通过 [test_dependency_rules.py](tests/test_architecture/test_dependency_rules.py) 和 [test_anti_patterns.py](tests/test_architecture/test_anti_patterns.py) 在 pytest 中做 **AST 静态检查**，任何违规直接阻断 CI：

| 层级 | 允许依赖 | 显式禁止（CI 强制拦截） |
|---|---|---|
| `dss/domain/` | 仅 Python 标准库 + `dss.domain.*` | 禁止一切第三方库（含 `pandas`/`numpy`/`tushare`/`sqlite3`） |
| `dss/application/` | `domain` / `ports` / 纯分析模块 | 禁止导入 `dss.adapters`、`tushare`、`sqlite3`、`dss.ledger` |
| `dss/strategies/` | `domain` / `ports` / `strategies.common` | 禁止导入基础设施适配器，**禁止出现 `if backtest` / `if is_backtest` 分支** |
| `dss/adapters/` | 实现 `dss/ports/`，隔离所有外部 I/O | 外部接口异常统一转换为 `DataUnavailable`，禁止静默回退 T-1 |

### 1.3 限界上下文（Bounded Contexts）

| 限界上下文 | 核心包路径 | 职责边界 |
|---|---|---|
| **Market Data & Quality** | `dss/data_layer/`, `dss/adapters/platform_market_data.py` | 批量优先拉取与本地缓存、市场宽度计算、盘中实时合成、时点新鲜度与防未来函数校验 |
| **Regime & Features** | `dss/analysis_engine/`, `dss/application/regime_service.py` | 截面技术特征面板计算、`uptrend`/`range`/`downtrend`/`crisis` 市场状态与策略级 Regime Policy |
| **Strategy & Signal** | `dss/strategies/`, `dss/kernel/registry.py`, `config/strategies.json` | 声明式策略清单加载、主板合规过滤、整手定仓后核查往返成本、每日信号预算与冷却期 |
| **Portfolio & Risk** | `dss/domain/portfolio.py`, `dss/domain/risk.py`, `dss/application/use_cases.py` | 多策略 Sleeve 资金权重、ATR 风险单元定仓、同股去重、行业集中度与高相关性持仓上限 |
| **Execution & Ledger** | `dss/ledger/`, `dss/adapters/sqlite_ledger.py`, `dss/adapters/sim_broker.py` | A 股 T+1/整手/涨跌停约束、双边费用滑点模型、SQLite v3 幂等账本与净值快照 |
| **Backtest & Validation** | `dss/backtest/`, `dss/performance/` | 本地仓全量回测、Walk-Forward 样本外验证、组合归因、晋级闸门与纸面偏差报告 |
| **Governance & Controls** | `dss/controls/`, `dss/domain/kill_switch.py`, `dss/governance/`, `dss/ops/` | `TRADING_MODE` 守卫、账户/Sleeve/标的级 Kill-Switch、决策审计日志、数据库备份与运维日报 |

---

## 2. 每日执行主链路（盘中实时 vs 盘后本地仓）

每日主入口 `platform_cli run` 的核心原则是 **Fail-Closed（宁可停手，绝不使用过期或污染数据做决策）** 与 **先卖后买（卖出审查优先释放现金）**：

```mermaid
sequenceDiagram
    autonumber
    actor Trigger as 触发器 (CLI / OpenClaw 14:30)
    participant CLI as platform_cli.run_platform_daily
    participant Guard as TradingGuard & KillSwitch
    participant MD as PlatformMarketDataAdapter
    participant Reg as build_regime_snapshot
    participant Strat as StrategyRegistry (4 策略)
    participant Alloc as AllocateCapital
    participant Ledger as SqliteLedgerAdapter (v3)

    Trigger->>CLI: run [--date YYYYMMDD] [--dry-run]
    CLI->>Guard: 校验 TRADING_MODE 与 kill_switch 状态
    CLI->>MD: snapshot(trade_date, as_of=ISO_NOW)
    alt 本地仓已有当日收盘 daily
        MD->>MD: _snapshot_from_warehouse (读取本地仓并计算特征)
    else 盘中尚无当日 EOD (如 14:30)
        MD->>MD: 拉取全市场实时报价 + 上证指数 sh000001
        MD->>MD: 校验报价日期 == trade_date (过期则抛 DataUnavailable)
        MD->>MD: 内存合成当日 Bar + 延续 T-1 市值与 ST 状态
    end
    MD->>Reg: 校验无未来行 (trade_date <= as_of_ymd) 并计算 Regime
    alt 关键行情或指数缺失 / 未来行污染
        Reg-->>CLI: 抛出 DataUnavailable
        CLI->>CLI: blocked_by_data=True, regime=crisis, 写入告警, 禁止新开仓
    else 数据完整 (data_complete=True)
        MD-->>CLI: 返回统一 MarketSnapshot
        CLI->>Strat: 1. ReviewPositions 审查现有持仓 (T+1 / 停牌 / 跌停校验)
        Strat-->>CLI: 卖出指令 (STOP_LOSS / TRAIL / TARGET / TIME_STOP)
        CLI->>Strat: 2. GenerateSignals 生成各策略买入候选
        CLI->>Alloc: 3. 组合分配 (去重 / 行业上限 / 相关性上限 / Sleeve 预算)
        Alloc-->>CLI: 批准的 OrderIntent + 拦截原因明细
    end
    opt mode=paper 且非 dry_run 且未触发 KillSwitch
        CLI->>Ledger: 幂等写入 orders / fills / positions / decisions / equity_snapshots
    end
    CLI-->>Trigger: 落盘 platform_daily_YYYYMMDD.{md,json}
```

关键工程保证：
- **时间契约统一**：系统统一以 ISO-8601（`SystemClock.now_iso()`）传递 `as_of`，所有时间边界判断统一规范化为 8 位 `YYYYMMDD` 后比较，避免字典序错位误判未来行或漏读历史宽度，同时保留严格的 anti-lookahead 检查。
- **盘中指数与参考数据安全**：实时指数显式请求 `sh000001`（带价格 > 500 校验，防止 `000001.SH` 误命中平安银行），当日尚无 `daily_basic`/`stock_st` 时在内存中延续最近已完成交易日（T-1）快照并叠加实时名称 `ST`/`退` 识别，不污染本地历史表。
- **幂等性**：同一交易日重复执行 `platform_cli run` 依托 `client_order_id` 唯一约束与已有开仓检查，不会产生重复订单或重复持仓。

---

## 3. 策略清单与运行模式

### 3.1 策略清单（[config/strategies.json](config/strategies.json)）

| Strategy ID | Sleeve | 状态 | 持仓周期 | 资金权重 | Regime Policy | 每日上限 / 冷却 | 核心逻辑 |
|---|---|---|---|---:|---|---|---|
| `size-switch-v1` | `size-switch-v1` | 模拟启用 | 1–5 日 | 100% | `rotation-v1` | 1 / 5 日 | 主板小市值，风格走弱转大盘低波 |

`active-short` 将 10 万元全部纳入预算，按最新权益复投，无固定现金预留。每笔计划止损风险上限为权益的 0.8%，单股市值最多 20%，当前策略最多 3 只。建仓时通常最多用 60%，弱市策略市值上限为 55%。组合总计划止损风险最多 4%。停牌、跳空与成交费用会影响实际损失。整手取整后估算含滑点的往返成本，超过 0.30% 不开仓。原组合 `config/strategies_short_v1.json` 仍采用原风险上限，旧策略保留持仓复核。

在主板上市至少 180 天、20 日均成交额至少 2,000 万元且满足交易条件的股票中，取市值最小的 300 只。如果 20 日收益中位数不高于 −5% 且 5 日收益中位数为负，新买入按大市值、低相对波动选股。其他时间选市值最小的合格标的。限制当日涨跌幅绝对值小于 5%、量比小于 1.5。危机、暴跌或行情不全时限制新增风险。T+1 起按 4% 止损、6% 止盈，第 5 个交易日退出，无法卖出时顺延。

### 持续交易回测

```bash
.venv/bin/python scripts/compare_active_short.py --windows dev extended holdout
.venv/bin/python scripts/compare_active_short.py --windows dev extended --research
```

`dev` 从 2022-05-05 到 2026-12-04，`extended` 从 2021 年初至 2022-04-29，均用于开发。`holdout` 为冻结后首次检验的 2020 年。每段用 10 万元独立启动，段内跨年结转。行情仓需覆盖各段及至少 120 个自然日预热期。各场景均用独立账本，输出清单、净值、逐笔归因及汇总。

`old` 是上一版，`sized` 仅调整其资金配置，`switch` 为当前版本。以上持续交易场景仅记录账户暂停信号。`_tax` 按交易日调整卖出印花税和过户费，同时影响开仓成本过滤。`_pause` 执行日常暂停规则且无人恢复，不能将持续交易的收益当作无人值守的结果。`--research` 还会在开发数据上重放第一轮双策略 `new`、只运行小市值的 `core` 和 `full`、回撤配小市值的 `pair`。更早的策略比较保留在 `scripts/compare_short_term.py`。

### 分钟行情留存

OpenClaw 在 09:30 和 13:00 启动，按北京时间每分钟约第 8 秒采样，覆盖 09:30–11:30、13:00–15:00。场次开始时读取交易日历和沪深在市主板清单，含 ST 和停牌股。清单请求失败时降级到本地日线仓并告警。指数单独取价，覆盖上证指数、深证成指、上证50、沪深300、中证500、中证1000、创业板指。

数据写入 `data/minute_data/minutes.db`（可配置 `MINUTE_DATA_DIR`），SQLite WAL 支持盘中并发读取。精确决策报价仍查交易账本。14:30 策略继续独立取实时价。

| 表 | 每日计划 | 数据语义 |
|---|---|---|
| `minute_quotes` | 242 轮 | 每 500 只股票一批，指数独立一批。最新价、买一卖一、日内开高低、昨收、当日累计量额和行情时间。缺失或失效的报价保留状态 |
| `stock_bars` | 240 轮 | `rt_min` 每轮一次批量请求。09:31 和 13:01 开始，按分钟结束时间存 OHLC、当分钟量额。保留零成交记录，策略应另行判断可交易性 |
| `minute_batches`、`minute_runtime` | 每轮 | 股票池来源、应收、实收、有效数量、异常原因、整轮耗时和请求数 |
| `minute_imports` | 迁移时 | 已导入文件、SHA-256 和行数，防止重复导入 |

盘中和回测都要传入实际决策时刻 `as_of`，按北京时间筛选。14:30:00 尚未发布的 14:30 数据不能提前用于决策。快照截面默认要求 100% 有效，示例允许少量停牌，覆盖不足时抛出异常。标准线可能延迟或缺失，调用方需检查行数、连续性和成交量。旧 CSV 和决策补录没有可核验的整批发布时间，仅供非严格研究。指数目前只有快照，不能据此推算分钟内高低价。

```python
from datetime import datetime
from dss.config import Config
from dss.data_layer.minute_store import MinuteStore

store = MinuteStore(Config.MINUTE_DATA_DIR)
now = datetime.now()
day = now.strftime("%Y%m%d")
quotes = store.cross_section(day, "14:29", as_of=now, min_coverage=0.98)
history = store.series(day, "000300.SH", as_of=now)
bars = store.bars(day, code="600036.SH", as_of=now)
market = store.bars(day, slot="14:29", as_of=now)
```

OpenClaw 场次汇总和运维日报检查缺轮、异常批次、指数异常、股票分钟线不足及超时。日志位于 `data/logs/minute_{morning,afternoon}_YYYYMMDD.log`。报价缺失、字段非法或日期错误时按缺口重试一次。标准线接受当前或上一已结束分钟，按首次记录去重。更早缺口保留告警，不用后续价格填补。

```bash
# 旧 CSV 幂等导入，保留原文件
.venv/bin/python scripts/migrate_minutes.py
# 在线备份到尚不存在的单文件，包含已提交的 WAL 内容并校验完整性
.venv/bin/python scripts/migrate_minutes.py --backup /tmp/minutes-backup.db
# 收盘接口测速，临时库隔离，默认对照本地最近收盘日，不检查盘中新鲜度
.venv/bin/python scripts/probe_minute_feed.py --rounds 5
```

### 3.2 运行模式矩阵

| `TRADING_MODE` | 行情源 | 执行行为 | SQLite v3 账本写入 | 适用场景 |
|---|---|---|---|---|
| `backtest` | `WarehouseMarketDataAdapter`（只读本地仓） | `SimBroker` 历史撮合 | 独立回测库 | 策略研发、Walk-Forward 与消融回测 |
| `off` | `PlatformMarketDataAdapter` | 仅生成报告 | 不写入 | 纯观察 / 排障 |
| `shadow` | `PlatformMarketDataAdapter` | 仅生成信号与对照审计 | 不写成交 | 新旧策略影子对照 |
| `paper` *(默认)* | `PlatformMarketDataAdapter` | 输出人工参考 + 模拟成交 | **写入 `data/decisions.db`** | 日常决策辅助与模拟盘绩效跟踪 |
| `live` | — | **Fail-Closed**（`NotImplementedError`） | 禁止 | 未接入真实券商适配器前显式阻断 |

---

## 4. 数据与持久化架构

系统采用**分析读仓与交易账本分离**的双 SQLite 设计（均开启 WAL 并兼容 WSL/9p 环境降级）：

1. **行情本地仓（`data/warehouse/market.db`）**
   - 核心表：`daily`、`index_daily`、`daily_basic`、`stock_basic`、`stock_st`、`suspend`、`breadth`、`trade_cal`、`data_status`。
   - 设计原则：全市场数据按 `trade_date` 或日期区间**批量拉取并幂等落仓**（[TushareBatchClient](dss/data_layer/batch_client.py) 内置限流与缓存）；回测严格只读本地仓，禁止逐股/逐 bar 实时请求。
2. **交易账本 v3（`data/decisions.db`，定义见 [schema.py](dss/ledger/schema.py)）**
   - 核心表：`positions`、`orders`、`fills`、`decisions`、`equity_snapshots`、`data_snapshots`、`schema_version`。
   - 全链路归属：所有持仓、订单、成交、决策均携带 `strategy_id` 与 `sleeve_id`。
   - 历史隔离：从旧追踪池导入的历史成交标记为 `legacy=1`（`strategy_id='swing-legacy'`），绩效统计默认分离展示，不污染新平台评估。旧 `data/swing/swing_pool.json` 已切为只读退休状态（`SwingPool(read_only=True)`）。

---

## 5. 仓库目录结构

```text
decision-support-system/
├── config/
│   └── strategies.json              # 多策略声明式清单与启用开关
├── dss/
│   ├── platform_cli.py              # v13 平台统一 CLI（run / pool / history / status / buy / sell / export-legacy）
│   ├── swing_cli.py                 # 短线 CLI（默认路由至 platform_cli；--legacy / DSS_LEGACY_SWING=1 回滚旧链）
│   ├── bootstrap.py                 # 组合根：按 mode 装配 Adapter / Kernel / UseCases
│   ├── config.py                    # 唯一配置源（加载 .env）
│   ├── domain/                      # 纯领域模型（零第三方依赖：models / portfolio / regime / risk / kill_switch）
│   ├── ports/                       # 六边形端口 Protocol（market_data / broker / ledger / clock / calendar / strategy / llm / notifier）
│   ├── application/                 # 用例与领域服务（use_cases / regime_service / order_service / data_audit / shadow）
│   ├── kernel/                      # 平台内核（TradingKernel / StrategyRegistry / EventBus / manifest / config_hash）
│   ├── adapters/                    # 端口适配器（PlatformMarketDataAdapter / WarehouseMarketDataAdapter / SqliteLedgerAdapter / SimBroker / SystemClock）
│   ├── strategies/                  # 可插拔策略实现与共享过滤（reversal_lowliq / trend_pullback_v2 / momentum_v2 / oversold_reversal_v2）
│   ├── data_layer/                  # Tushare 批量客户端、限流缓存、本地仓、市场宽度、交易日历、数据状态
│   ├── analysis_engine/             # 统一特征面板（features.py）与市场状态分类器（market_regime.py）
│   ├── ledger/                      # SQLite schema v3、UnitOfWork、A 股费用与执行模型、旧数据导入
│   ├── backtest/                    # 本地仓回测引擎、Walk-Forward、晋级闸门、纸面偏差报告
│   ├── controls/                    # TradingGuard（模式守卫与 Kill-Switch 文件联动）
│   ├── governance/                  # 决策审计、规则注册与回滚控制
│   ├── performance/                 # 策略与组合绩效归因统计
│   ├── ops/                         # 数据备份与运维辅助
│   ├── llm_analyst/                 # LLM 结构化分析增强模块（保留供旧链路/专项研究使用）
│   ├── decision_core/               # 旧版追踪池（只读退休）与尾盘预筛选
│   ├── optimization_engine/         # 尾盘推荐反馈验证闭环
│   └── interface_layer/             # 尾盘分析、分钟数据采集与旧版 SwingOrchestrator（应急回滚）
├── scripts/                         # 运维日报、数据探测、批量回测、回滚演练脚本
├── tests/
│   ├── test_architecture/           # AST 依赖规则与反模式 CI 守卫
│   ├── test_contracts/              # 策略契约、适配器一致性与 SystemClock ISO-8601 时间边界契约
│   ├── test_application/            # 用例、Regime 服务与平台 CLI 端到端盘中测试
│   ├── test_strategies/             # 策略行为与边缘过滤测试
│   ├── test_ledger/                 # 账本 v3 迁移、幂等与 T+1 约束测试
│   └── test_backtest/               # 回测防泄漏与验证测试
├── docs/                            # 本地内部文档（.gitignore 不发布：ADR / 运维手册 / 回滚演练）
├── openspec/
│   ├── specs/                       # 13 份 OpenSpec 主规范（单一事实源）
│   └── changes/archive/             # 已归档变更提案与设计文档
├── SKILL.md                         # OpenClaw Skill 接入与运行说明
├── pyproject.toml                   # 包元数据与 console_scripts 入口
└── .env.example                     # 环境变量模板
```

---

## 6. 快速开始与常用命令

### 6.1 环境与配置

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
```

核心环境变量（`.env`）：

```bash
# 必填：Tushare 数据源 Token
TUSHARE_TOKEN=your_tushare_token

# 平台模式与模拟账户初始权益（默认 paper：决策参考 + SQLite v3 模拟账本持久化）
TRADING_MODE=paper
ACCOUNT_EQUITY=100000

# 可选：LLM 配置（仅旧链路/专项分析需要）
DSS_LLM_PROVIDER=deepseek
DSS_QUICK_THINK_LLM=deepseek-chat
DEEPSEEK_API_KEY=sk-xxx
DSS_LLM_BACKEND_URL=https://api.deepseek.com
```

### 6.2 平台日常运维命令

默认模拟账户本金为 10 万元，使用 `data/decisions.db`。本金与文件名独立。切换前的交易和净值保留在同库 `archive_*` 表，使用 `.venv/bin/python -m dss.platform_cli history --include-legacy` 查看历史平仓。旧记录不参与当前资金、持仓、风控与绩效计算。日常执行按当时报价模拟，原有费用和滑点仍计入成本。指定历史日期或本地仓回退至往日时，默认使用 `data/replays/YYYYMMDD/` 中的独立账本和报告。

连续 5 笔净亏损或权益回撤达到 10% 时暂停新增仓位，继续处理退出。用 `.venv/bin/python -m dss.platform_cli status` 查看原因。人工复核决定恢复后，运行 `.venv/bin/python -m dss.platform_cli reset-risk --reason "填写复核结论"`，系统记录原因并重新开始统计风控区间。

盘后独立执行 `.venv/bin/python scripts/generate_ops_report.py --sync-close` 可补齐行情并核查当天是否漏跑。连续历史对照用 `.venv/bin/python scripts/replay_portfolio.py`，输出目录中 `fixed` 执行暂停，`observe` 仅记录触发情况并继续模拟交易，均使用隔离账户。

```bash
# 1. 每日运行（14:30 盘中实时合成 / 盘后自动优先读本地仓）
.venv/bin/python -m dss.platform_cli run
.venv/bin/python -m dss.swing_cli run                      # 等价默认路由

# 2. 试运行（产出报告但不写账本）
.venv/bin/python -m dss.platform_cli run --dry-run

# 3. 指定历史交易日回放 / 不联网仅用本地仓
.venv/bin/python -m dss.platform_cli run --date 20261208 --no-sync --dry-run

# 4. 查看当前持仓、历史绩效、平台健康状态、只读导出旧追踪池
.venv/bin/python -m dss.platform_cli pool
.venv/bin/python -m dss.platform_cli history
.venv/bin/python -m dss.platform_cli status
.venv/bin/python -m dss.platform_cli export-legacy

# 5. 手工登记买入 / 卖出（直接写入 SQLite v3 账本）
.venv/bin/python -m dss.platform_cli buy 000001.SZ --price 12.50 --qty 1000
.venv/bin/python -m dss.platform_cli sell 000001.SZ --price 13.10

# 6. 生成平台运维日报
.venv/bin/python scripts/generate_ops_report.py --date 20261208

# 7. 应急回滚至旧版 SwingOrchestrator（不建议日常使用）
DSS_LEGACY_SWING=1 .venv/bin/python -m dss.swing_cli run --dry-run
```

### 6.3 保留辅助子系统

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

---

## 7. 测试体系与规范治理

### 7.1 分层测试（当前 `353 passed`）

```bash
.venv/bin/python -m pytest -q
```

- **架构守卫测试（`tests/test_architecture/`）**：AST 校验 `domain`/`application`/`strategies` 依赖边界与零 `if backtest` 分支。
- **契约测试（`tests/test_contracts/`）**：验证策略 Protocol 契约、多行情/账本适配器等价性，以及 `SystemClock.now_iso()` 带连字符/带时区 ISO 时间戳在所有时间边界消费者中的一致性（当日放行 + 未来行阻断）。
- **端到端与单元回归（`tests/test_application/`、`test_strategies/`、`test_ledger/`、`test_backtest/`）**：覆盖真实 `PlatformMarketDataAdapter` 盘中合成端到端链路、T+1 约束、同股/相关性/Kill-Switch 组合压力测试、账本 v3 幂等与迁移。

### 7.2 规范与架构文档

- **OpenSpec 主规范**：[openspec/specs/](openspec/specs/)（共 13 项规范，涵盖 `strategy-platform`、`data-quality`、`market-regime`、`portfolio-allocation`、`risk-management`、`trade-execution`、`backtest-validation` 等，可通过 `openspec validate --all` 校验）。
- **OpenClaw 接入文档**：[SKILL.md](SKILL.md)。
- **本地内部文档（`docs/` 已在 `.gitignore` 中排除，仅保留在本地）**：架构决策记录 `docs/adr/0001~0005`、运维手册 `docs/platform-operations.md`、实盘上线检查清单 `docs/live-checklist.md`。
