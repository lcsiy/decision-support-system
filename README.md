# DSS · A 股短线交易决策支持系统

DSS 在交易日 **14:30** 复核持仓、筛选候选股、计算可买数量，并把模拟成交和费用记入同一个账户。盘后可以从决策报告追溯当天用了什么行情、为什么交易或跳过，以及账户权益如何变化。

当前配置使用 **10 万元初始资金**，启用一套 **1–5 个交易日**的主板轮动策略。系统支持多策略组合，当前没有接入券商。人工下单时，模拟账本按决策时的报价记录成交，不接收实际成交回报。

[系统架构](#architecture) · [快速开始](#start) · [日常运行](#daily) · [策略与风险](#strategy) · [分钟行情](#minutes) · [回测验证](#replay) · [故障排查](#checks)

<a id="architecture"></a>
## 系统架构

日常决策、分钟采集和历史回放共用行情基础设施。**14:30 的决策独立请求实时行情**，无需等待当分钟采集完成。历史回放复用日常决策逻辑，资金和持仓写入独立账本。

```mermaid
flowchart TB
    T["Tushare 行情接口"]
    W[("日线仓 market.db")]
    M["分钟采集器"]
    Q[("分钟库 minutes.db")]
    A["行情适配器"]
    R["历史回放"]
    D["日常决策入口"]
    K["持仓复核 · 信号生成 · 组合风控"]
    B["模拟成交与费用计算"]
    L[("日常账本 decisions.db")]
    H[("回放账本 ledger.db")]
    O["决策报告与运维告警"]
    F["分时研究与时点查询"]

    T -->|批量同步| W
    T -->|盘中报价| A
    W --> A
    A --> D
    W --> R
    D --> K
    R --> K
    K --> B
    B -->|日常模拟| L
    B -->|隔离回放| H
    L -->|现金与持仓| D
    L --> O
    D --> O
    T -->|快照与股票分钟线| M
    M --> Q
    Q --> F
    Q -->|覆盖率与延迟| O
```

| 要理解的问题 | 从这里读代码 |
|---|---|
| 当日行情从哪里来，历史数据缺失怎么办？ | [行情适配器](dss/adapters/platform_market_data.py) · [日线仓](dss/data_layer/warehouse.py) |
| 如何从一次命令得到交易计划？ | [平台入口](dss/platform_cli.py) · [组合估值与预算](dss/application/session.py) · [交易内核](dss/kernel/kernel.py) |
| 哪些策略参与选股，如何退出？ | [生效配置](config/strategies.json) · [短线轮动](dss/strategies/short_rotation.py) |
| 交易成本、持仓和净值如何记录？ | [费用模型](dss/ledger/fees.py) · [账本适配器](dss/adapters/sqlite_ledger.py) · [绩效统计](dss/performance/metrics.py) |
| 如何按当时可见的数据复盘？ | [分钟采集](dss/data_layer/minute_feed.py) · [分钟查询](dss/data_layer/minute_store.py) · [组合回放](dss/backtest/replay.py) |

<a id="start"></a>
## 快速开始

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
## 日常运行

以下为当前 OpenClaw 调度对应的命令。已有定时任务时无需手工重复启动。新部署需要在仓库外配置调度。

| 北京时间 | 任务 | 命令 |
|---|---|---|
| 09:30 | 上午采集，持续到 11:30 最后一轮 | `.venv/bin/python -m dss.interface_layer.minute_collector --session morning` |
| 13:00 | 下午采集，持续到 15:00 最后一轮 | `.venv/bin/python -m dss.interface_layer.minute_collector --session afternoon` |
| 14:30 | 复核持仓并生成当日交易计划 | `.venv/bin/python -m dss.swing_cli run` |
| 盘后 | 同步收盘数据、核对模拟账本与分钟覆盖 | `.venv/bin/python scripts/generate_ops_report.py --sync-close` |

默认情况下，`dss.swing_cli run` 转交给 `dss.platform_cli run`。每天执行其中一个即可。设置 `DSS_LEGACY_SWING=1` 或显式指定 `--legacy` 会切回旧流程。

### 14:30 时发生了什么

```mermaid
sequenceDiagram
    participant C as 决策入口
    participant M as 行情适配器
    participant L as 模拟账本
    participant S as 策略与组合风控
    C->>M: 读取历史数据并请求当日行情
    M-->>C: 价格、行情时间、覆盖率和市场状态
    C->>L: 读取现金、持仓和风险事件
    C->>S: 复核已有持仓及退出条件
    S-->>C: 卖出或继续持有
    C->>S: 按卖出后资金重新计算预算
    alt 行情不完整或账户暂停开仓
        S-->>C: 跳过新增仓位，记录原因
    else 允许开仓
        S-->>C: 筛选候选并校验整手数量、费用和风险
    end
    opt paper 模式且允许持久化
        C->>L: 保存模拟成交、净值和决策快照
    end
    C-->>C: 输出 Markdown 与 JSON 报告
```

当日完整日线已存在时，适配器优先读本地仓。盘中通常用历史日线和当下报价合成快照。**盘后重新运行不能还原当天 14:30 的判断**，复盘应查看原始报告和账本快照。

### 怎样确认当天成功执行

打开 `data/reports/platform_daily_YYYYMMDD.md` 查看交易计划，同名 JSON 提供可核对的明细。

1. **确认时点**。检查 `trade_date`、`run_kind`、`quote_time` 和 `quote_coverage_pct`。正常的 14:30 盘中运行应为 `intraday`。
2. **确认落账**。日常模拟应有 `mode=paper`、`persisted=true`，并在账本中留下当日净值。运维日报会交叉核对这两项。
3. **解释交易结果**。先看 `blocked_by_data`、`risk_pause` 和 `failures`，再核对 `signals`、`buys`、`sells`、`open_positions`。没有新成交也可能是一次正常运行。

```bash
.venv/bin/python -m dss.platform_cli status
.venv/bin/python -m dss.platform_cli pool
.venv/bin/python -m dss.platform_cli history
```

<a id="strategy"></a>
## 策略与风险

当前 [策略清单](config/strategies.json) 只启用 `size-switch-v1`。它从满足上市时间、流动性和行情质量条件的主板股票中选股。正常时偏向小市值。策略用合格池中市值最小的 300 只股票观察小盘股走势。当这组股票近 20 日收益率中位数不高于 −5%，且近 5 日收益率中位数仍为负时，转向大市值、低波动股票。

[市场状态规则](dss/domain/regime.py) 另行限制新开仓。下行市场的策略市值上限为预算的 55%，上涨或震荡市场为 90%。数据不完整或市场急跌时暂停开仓。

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

<a id="minutes"></a>
## 分钟行情与数据管理

| 默认路径 | 内容 | 用途 |
|---|---|---|
| `data/warehouse/market.db` | 日线、指数、交易日历、股票基础信息与市场宽度 | 生成特征、历史回放 |
| `data/minute_data/minutes.db` | 全主板实时快照、股票标准分钟线、批次状态和耗时 | 盘中查询、分时研究、采集质量核对 |
| `data/decisions.db` | 模拟成交、费用、持仓、净值、风险事件和决策快照 | 延续账户状态、核算净收益 |
| `data/reports/`、`data/audit/` | 日报、覆盖率报告和告警 | 运行核查和故障定位 |

每场启动时先检查交易日历，再刷新沪深在市主板清单，包含 ST 和停牌股。清单接口失败时可降级使用本地仓。指数单独请求，覆盖上证指数、深证成指、上证 50、沪深 300、中证 500、中证 1000 和创业板指。

| | 实时快照 `minute_quotes` | 股票分钟线 `stock_bars` |
|---|---|---|
| 时间 | 09:30–11:30、13:00–15:00，计划每天 242 轮 | 09:31–11:30、13:01–15:00，计划每天 240 轮 |
| 请求方式 | 股票每批最多 500 只，指数独立一批 | 每轮一次 `rt_min` 批量请求 |
| 字段含义 | 最新价、买卖报价、日内高低价、当日累计成交量额 | 每分钟开高低收、该分钟成交量额 |
| 使用限制 | 缺失、过时、无价或无量的记录保留状态 | 零成交记录仍可存在，指数暂时只有快照 |

采集器约在每分钟第 8 秒开始请求。快照缺失、日期错误或字段非法时按缺口重试一次。标准线允许接收上一分钟的延迟数据。更早的缺口保留告警，不用后来价格补齐。

### 按当时可见的数据查询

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

### 检查、迁移和备份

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

<a id="replay"></a>
## 回测与策略验证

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

<a id="checks"></a>
## 故障排查与开发验证

| 现象 | 优先检查 |
|---|---|
| 有报告，账本没有当日净值 | 查看 `mode`、`persisted`、`kill_switch_active`，确认没有使用 `--dry-run` 或历史日期 |
| 有信号，未买入 | 查 `failures`、可用现金、整手数量、预估成本和 `risk_pause` |
| 暂停后仍无法开仓 | 先用 `status` 查触发原因。人工复核决定恢复后，使用 `reset-risk --reason "复核结论"` 留痕 |
| 快照齐全，分钟线不足 | 分别检查 `minute_batches` 和 `minute_runtime` 中的耗时、请求数与 `bar_error`，核实接口权限和数据延迟 |
| 运维日报提示漏跑 | 检查 `data/reports/ops_report_YYYYMMDD.md`、`data/audit/alerts.jsonl` 和调度日志，再核对原账本 |

修改策略后，先跑分层测试，再用隔离账本做连续对照。以下测试命令不包含 `tests/` 顶层需要外部接口的专项探测脚本。

```bash
.venv/bin/python -m pytest -q tests/test_*/
```
