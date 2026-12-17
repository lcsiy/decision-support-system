---
name: decision-support-system
description: >-
  A-share (A股) multi-strategy trading decision support system (v13) integrated with
  OpenClaw. Runs in advisory + simulated ledger persistence mode (TRADING_MODE=paper,
  no real broker auto-trading): generates daily buy/sell/hold reference signals across
  one short-term rotation sleeve (size-switch-v1), persists decisions/orders/fills/positions/equity to SQLite
  ledger v3 (data/decisions.db), and outputs daily Markdown/JSON reports. Includes
  batch local market warehouse + 14:30 intraday realtime fail-closed synthesis,
  legacy tail-session analysis, minute-level data collection, feedback optimization,
  and one-flag rollback (--legacy / DSS_LEGACY_SWING=1).
  Use this whenever the user mentions A-share stocks, 尾盘分析, 决策系统, 多策略,
  模拟账本, 策略复盘, platform_cli, tail analysis, minute data collection, Tushare
  data, trading decision support, feedback loop optimization, stock screening, swing
  trading, short-term trading, or wants to run the DSS/dss project.
compatibility: python>=3.10 (.venv/bin/python), tushare, pandas, numpy, python-dotenv, langchain-openai
---

# 决策支持系统 v13（多策略交易平台）

开发、重构或优化本项目时，先读取并遵循 [AGENTS.md](AGENTS.md)。日常交易决策、行情采集与报表任务按原命令运行，无需执行开发检查。

## 系统概述

决策支持系统（DSS）是一个完全自包含的 A 股交易决策辅助系统。v13 起演进为 **DDD + 六边形端口/适配器多策略交易平台**，默认以 **`TRADING_MODE=paper`（无真实券商自动下单：产出每日人工参考决策 + 模拟成交持久化至 SQLite v3 账本）** 直接投入日常使用，供按日复盘与持续迭代。

### 与旧版（v11.1）运行方式的主要变化
1. **默认入口已切至新平台**：`python -m dss.swing_cli ...`（推荐 `.venv/bin/python -m dss.platform_cli ...` 或 `.venv/bin/python -m dss.swing_cli ...`）现已默认路由到多策略平台，原有 `run` / `pool` / `history` / `buy` / `sell` 命令名保持兼容，并新增 `status`、`export-legacy`。
2. **持久化改为 SQLite v3 账本**：日常决策、模拟订单/成交（含 A 股佣金/印花税/过户费/滑点）、分策略持仓与每日净值快照统一写入 `data/decisions.db`（带 `strategy_id`/`sleeve_id` 与幂等主键），每日参考报告写入 `data/reports/platform_daily_YYYYMMDD.{md,json}`；旧 `data/swing/swing_pool.json` 退役为只读导出。
3. **默认策略组合由清单驱动**：通过 `config/strategies.json` 统一启停与版本校验（当前模拟启用 `size-switch-v1`）。
4. **盘中 14:30 实时 fail-closed + 本地批量仓**：盘后/历史日期直接从本地批量仓 `data/warehouse/market.db` 增量同步并计算全市场特征；14:30 盘中当日尚无日线时，自动用实时行情（`sh000001` 指数 + 全主板批量实时报价）在内存合成当日特征与市场宽度，非交易日或关键实时数据异常时直接 `DataUnavailable` 阻断新开仓，绝不回退 T-1。
5. **一键回滚旧路径**：如需回退旧版 `SwingOrchestrator` + LLM 辩论路径，只需传 `--legacy` 或设置 `DSS_LEGACY_SWING=1`。

---

## 快速开始

默认模拟账户本金为 10 万元，使用 `data/decisions.db`。本金与文件名独立。切换前的交易和净值保留在同库 `archive_*` 表，使用 `.venv/bin/python -m dss.platform_cli history --include-legacy` 查看历史平仓。旧记录不参与当前资金、持仓、风控与绩效计算。日常执行按当时报价模拟，原有费用和滑点仍计入成本。指定历史日期或本地仓回退至往日时，默认使用 `data/replays/YYYYMMDD/` 中的独立账本和报告。

模拟账户连续 5 笔扣费后亏损或本轮权益回撤达到 10% 时，只处理退出。触发日记为第 0 日。自第 5 个交易日起，数据有效且至少一个启用策略允许开仓时，系统记录恢复事件并重设本轮风控统计起点。恢复日起 5 个交易日内新仓风险预算减半，之后恢复常规预算。期间再次触发可重新暂停。累计净值、历史回撤和持仓不会清零。10% 是暂停触发值，账户全程回撤仍可能超过该值。

用 `.venv/bin/python -m dss.platform_cli status` 查看暂停原因。升级前的人工暂停与全局手动停机不会自动解除。人工复核后可用 `.venv/bin/python -m dss.platform_cli reset-risk --reason "填写复核结论"` 恢复账户风控。全局停机仍由 TradingGuard 独立控制。

同日重复执行保留首次持久化报告，后续文件用 `attempt_日期_时间_标识` 命名。当次买卖列表只包含新增指令，`daily_fills` 供核对当日累计成交，勿重复跟单。运维日报读取最新持久化结果 `platform_latest_YYYYMMDD.json`。

盘后独立执行 `.venv/bin/python scripts/generate_ops_report.py --sync-close` 可补齐行情并核查当天是否漏跑。分钟采集只请求批量实时快照，历史分钟线接口不参与运行。连续历史对照用 `.venv/bin/python scripts/replay_portfolio.py`，输出目录中 `fixed` 执行暂停，`observe` 仅记录触发情况并继续模拟交易，均使用隔离账户。

### 运行环境
在项目根目录（`/home/administrator/.openclaw/workspace/skills/decision-support-system`）下使用项目虚拟环境 `.venv/bin/python` 执行：

```bash
# 查看平台状态、当前模式、启用策略与账本余额
.venv/bin/python -m dss.platform_cli status
```

### 环境变量配置（`.env`）
复制 `.env.example` 为 `.env` 并配置关键项：

```bash
# Tushare Pro 数据源（必填）
TUSHARE_TOKEN=your_token_here

# 运行模式：
#   paper  = 默认（产出每日参考决策 + 模拟成交落 SQLite v3 账本）
#   off    = 冻结（只输出报告，不写账本）
#   shadow = 影子对照（只出信号/意向，不写账本）
#   live   = 真实券商自动下单（尚未接入券商，fail-closed 拒绝启动）
TRADING_MODE=paper

# 回滚开关：0=默认多策略平台；1=回滚旧版 SwingOrchestrator
DSS_LEGACY_SWING=0

# 数据库与并行配置
DB_PATH=./data/decisions.db
MAX_WORKERS=20

# 可选 LLM 配置（旧路径或可选标注用；平台规则主链路默认不依赖 LLM 方向决策）
DSS_LLM_PROVIDER=deepseek
DSS_QUICK_THINK_LLM=deepseek-v4-pro
DEEPSEEK_API_KEY=sk-xxx
DSS_LLM_BACKEND_URL=https://api.deepseek.com
LLM_DIRECTION_ENABLED=false
```

---

## 常用运行命令（OpenClaw 调用速查）

### 1. 多策略平台每日运行（核心功能）

```bash
# 每日运行（14:30 盘中自动实时合成；盘后自动增量同步日线；TRADING_MODE=paper 时落账本）
.venv/bin/python -m dss.platform_cli run
# 等价兼容命令（默认路由到 platform_cli）：
.venv/bin/python -m dss.swing_cli run

# 试运行（只输出决策参考报告，不写账本）
.venv/bin/python -m dss.platform_cli run --dry-run
.venv/bin/python -m dss.platform_cli run --mode off

# 指定历史/已完成交易日运行（可加 --no-sync 仅读本地仓）
.venv/bin/python -m dss.platform_cli run --date 20261207
.venv/bin/python -m dss.platform_cli run --date 20261204 --dry-run --no-sync

# JSON 输出（便于脚本/Agent 消费）
.venv/bin/python -m dss.platform_cli run --json
```

### 2. 查看持仓、历史绩效、状态与手动记账

```bash
# 查看当前多策略模拟持仓（支持 pool 或 positions）
.venv/bin/python -m dss.platform_cli pool

# 查看平仓记录与分策略绩效（--no-legacy 仅看新平台策略）
.venv/bin/python -m dss.platform_cli history
.venv/bin/python -m dss.platform_cli history --no-legacy --limit 30

# 查看平台状态（模式、kill switch、config_hash、启用策略、权益与现金）
.venv/bin/python -m dss.platform_cli status

# 手动在平台账本 v3 记录买入 / 卖出（默认 strategy_id=manual）
.venv/bin/python -m dss.platform_cli buy 000002.SZ --price 18.50 --qty 200
.venv/bin/python -m dss.platform_cli sell 000002.SZ --price 19.20 --reason TAKE_PROFIT

# 只读导出已退役的旧 swing_pool.json
.venv/bin/python -m dss.platform_cli export-legacy
```

### 3. 运维日报与熔断控制（Kill Switch）

日报先核对当日交易日历再计算持仓交易日数。遇到 `CALENDAR_UNKNOWN` 时保留待核实状态，禁止据此补单。18:15 收盘任务补齐日历并刷新在市和退市清单。14:58 过期指数在快照发布后延迟批量重试一次，保留原始和补充记录，重试失败仍须报告。

按每场 121 轮批量快照检查覆盖、时效和指数。禁止访问受限分钟 K 线接口、逐股轮询或因无标准线误报。不能用日内累计高低价冒充标准线。盘后数据尚未发布时参考 `CLOSE_PENDING`，晚间按 `close_sync_YYYYMMDD.json` 核实补采。版本交接期间旧仓仍按原版本归因，首个无旧仓及其成交的观测日起计前向窗口。

沿用原有盘后日报任务。命令同时写入 `data/reports/performance_YYYYMMDD.json`，更新当周 `performance_weekly_YYYY-Www.md`，并在 `data/validation/forward/` 和 `data/validation/strategy_forward/` 分别留存组合及各策略的首 60 日。按日报说明转述是否重置、原因和交接天数。软件版本更新可延续原验证，不能据此清零或改写登记。仅统计行情时点在 14:30 这一分钟的有效模拟观察，每日只计一次。日报和周报区分已平仓胜率与含浮盈亏的净收益，提示样本、成本、仓位、基准、走弱与回放偏差。仅转述报告，不能据此停用策略、清仓、改动风控或重复下单。定时任务无需运行研发检查。

```bash
# 生成运维日报（输出 data/reports/ops_report_YYYYMMDD.md，供 Feishu/cron 推送）
.venv/bin/python scripts/generate_ops_report.py --date $(date +%Y%m%d)

# 查看 / 启用 / 关闭账户级 Kill Switch（触发后阻断新开仓并写入审计日志）
.venv/bin/python -m dss.controls.trading_guard --status
.venv/bin/python -m dss.controls.trading_guard --on "手动暂停新开仓"
.venv/bin/python -m dss.controls.trading_guard --off "人工复核后恢复"
```

### 4. 回滚旧版 Swing 路径（仅应急使用）

```bash
.venv/bin/python -m dss.swing_cli run --legacy --dry-run
# 或通过环境变量全局切回旧路径：
DSS_LEGACY_SWING=1 .venv/bin/python -m dss.swing_cli run --dry-run
```

### 5. 保留的独立辅助模块（尾盘分析 / 分钟采集 / 反馈闭环）

```bash
# 超短线尾盘分析（14:15-15:00）
.venv/bin/python -m dss.interface_layer.tail_analysis --top 5

# 沪深主板全量快照与 7 个指数快照，存入 data/minute_data/minutes.db
.venv/bin/python -m dss.interface_layer.minute_collector --session morning
.venv/bin/python -m dss.interface_layer.minute_collector --session afternoon

# 尾盘反馈优化闭环
.venv/bin/python -m dss.optimization_engine.run_feedback_loop --mode verify-optimize
```

---

## 多策略清单（`config/strategies.json`）

| Strategy ID | Sleeve | Horizon | 默认状态 | 核心逻辑 |
|---|---|---|---|---|
| `size-switch-v1` | `size-switch-v1` | 1–5 日 | 模拟启用，权重 100% | 主板小市值轮动，风格持续走弱时转大盘低波 |
| 其余策略 | — | — | 停用 | 用于历史比较及存量持仓复核 |

10 万元全部纳入策略预算，单票不超过权益 20%，同时最多 3 只，每日最多 1 次新开仓，单笔计划止损风险不超过 0.8%。整手定仓后估算往返成本不得超过 0.30%。运行 `.venv/bin/python scripts/compare_active_short.py` 比较持续交易及日常风控暂停两种情况。新增模拟暂停遵循交易日冷却及减半恢复规则。

> 修改 `config/strategies.json` 的 `enabled` 即可启用或停用单个策略；每次运行都会计算并记录 `config_hash`。

---

## 系统架构（v13 六边形多策略平台）

```text
decision-support-system/
├── config/
│   └── strategies.json          # 多策略清单（启停、版本、sleeve、参数）
├── dss/
│   ├── platform_cli.py          # 🆕 平台统一 CLI（run/pool/history/status/buy/sell/export-legacy）
│   ├── swing_cli.py             # 短线 CLI（默认路由至 platform_cli；--legacy 回滚旧路径）
│   ├── bootstrap.py             # 组合根：按模式装配 adapter（backtest/off/shadow/paper/live）
│   ├── config.py                # 全局配置（.env → Config）
│   ├── domain/                  # 纯领域模型与风控/组合/kill switch 规则（零 I/O）
│   ├── ports/                   # Protocol 端口定义
│   ├── application/             # 用例编排（RunDailyCycle/AllocateCapital/ReviewPositions/RegimeService）
│   ├── kernel/                  # TradingKernel、EventBus、StrategyRegistry、manifest/config_hash
│   ├── adapters/                # PlatformMarketDataAdapter、SqliteLedgerAdapter、SimBroker、Notifier
│   ├── strategies/              # 可插拔策略实现（只依赖 domain/ports）
│   ├── data_layer/              # TushareBatchClient、本地仓 Warehouse、限流/缓存、fail-closed 宽度
│   ├── ledger/                  # SQLite v3 账本（positions/orders/fills/decisions/equity_snapshots）
│   ├── risk_management/         # 定仓（固定分数）、硬止损/移动止盈/时间止损
│   ├── performance/             # 开仓版本、分期绩效、预警、周报和试验记录
│   ├── backtest/                # 事件驱动回测、walk-forward、DSR/PBO、TrialRegistry、gates
│   ├── controls/                # TradingGuard 与 Kill Switch 控制
│   ├── governance/              # 审计日志、监控告警、ops_report 生成
│   └── interface_layer/         # 尾盘分析、分钟采集与旧版 SwingOrchestrator（保留回滚）
├── scripts/                     # 运维日报、回测、预计算、备份与回滚演练脚本
├── openspec/specs/              # 13 份已校验的主规范（Source of Truth）
└── data/
    ├── decisions.db             # SQLite v3 主账本（持仓/订单/成交/决策/净值）
    ├── warehouse/market.db      # 本地批量行情仓（全市场日线/估值/ST/停牌/宽度/指数）
    ├── reports/                 # platform_daily_YYYYMMDD.{md,json} & ops_report_YYYYMMDD.md
    └── audit/alerts.jsonl       # 告警审计日志
```

---

## 定时任务参考（Cron）

```bash
# 多策略平台每日决策参考与模拟落盘 — 交易日 14:30
30 14 * * 1-5 cd /home/administrator/.openclaw/workspace/skills/decision-support-system && .venv/bin/python -m dss.platform_cli run

# 运维日报生成 — 交易日 15:20（供 OpenClaw / Feishu 推送）
20 15 * * 1-5 cd /home/administrator/.openclaw/workspace/skills/decision-support-system && .venv/bin/python scripts/generate_ops_report.py --date $(date +\%Y\%m\%d)

# 盘后补采 — 交易日 18:15，OpenClaw 独立命令任务，不投递消息
15 18 * * 1-5 cd "$HOME/.openclaw/workspace/skills/decision-support-system" && .venv/bin/python scripts/sync_close.py

# 尾盘分析 — 交易日 14:15（可选）
15 14 * * 1-5 cd /home/administrator/.openclaw/workspace/skills/decision-support-system && .venv/bin/python -m dss.interface_layer.tail_analysis --cron --top 5

# 尾盘反馈验证 — 次日 11:00（可选）
0 11 * * 1-5 cd /home/administrator/.openclaw/workspace/skills/decision-support-system && .venv/bin/python -m dss.optimization_engine.run_feedback_loop --mode verify-optimize
```

---

## 注意事项与安全规则

1. **无自动实盘下单**：系统未接入券商实盘 API（`TRADING_MODE=live` 会直接抛 `NotImplementedError`），每日输出的买卖建议仅供人工交易参考，`paper` 模式负责在 `data/decisions.db` 中持久化模拟成交与净值，方便后续复盘迭代。
2. **关键数据 fail-closed**：14:30 实时行情或指数（`sh000001`）拉取失败、日期不是当日（非交易日/开盘前）或宽度覆盖不足时，抛出 `DataUnavailable` 阻断新开仓并记录告警，绝不回退 T-1 伪造当日信号。
3. **A 股规则与幂等**：严格执行 T+1（当日买入当日不可卖）、跌停/停牌顺延、100 股整手与 A 股费用模型（佣金最低 5 元 + 卖出印花税 + 过户费 + 滑点）；同一交易日重复运行 `run` 对订单/成交/持仓严格幂等，不会重复记账。
4. **测试验证**：随时运行 `.venv/bin/python -m pytest -q` 验证全部单元测试与六边形架构依赖检查。
5. **投资风险**：本系统仅供学习研究与辅助决策，不构成投资建议。

---

**版本**: v13.0 | **最后更新**: 2026-12-08

### 版本演进摘要
- **v13.0 (2026-12-08)** — 多策略交易平台全面落地并切为默认入口：DDD + 六边形端口/适配器架构、本地批量行情仓 + 14:30 盘中实时 fail-closed 合成、SQLite 账本 v3（全链路 `strategy_id`/`sleeve_id` + 幂等）、sleeve 风险预算与分层 kill switch、新增 `dss.platform_cli`（`swing_cli` 默认切至平台并保留 `--legacy`/`DSS_LEGACY_SWING=1` 回滚）、默认启用 `TRADING_MODE=paper` 产出每日决策参考并持久落盘供复盘迭代。
- **v12.0 (2026-11-28)** — 交易系统底层重建：引入 `TradingGuard`、SQLite 账本、事件驱动回测框架、市场 regime 与数据新鲜度校验。
- **v11.1 (2026-08-20)** — LLM 交互层强制结构化输出 + fail-fast + 盘中实时指数修复。
- **v11.0 (2026-08-16)** — 数据层解耦，新增自包含 `tushare_vendor.py`，零 TradingAgents 运行期依赖。
