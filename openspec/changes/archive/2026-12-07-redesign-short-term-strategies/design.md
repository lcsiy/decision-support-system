## Context

平台、批量仓、v3 账本、regime、回测与 shadow 工具已存在；v1 三个策略在 2022–2025 回测和 79 日 shadow 中均未过门槛。现有回测支持本地特征面板、分年度报告、DSR/PBO、2 倍成本压力与 MFE/MAE，但策略本身缺少成本感知过滤和换手控制。见 `proposal.md` 的失败数据。

## Goals / Non-Goals

**Goals:**

- 在不改平台/数据/账本/风控的前提下，交付可独立启停的 v2 策略配置与信号逻辑。
- 把“预期收益是否覆盖成本”变成信号生成的硬条件，而不是事后统计。
- 用固定协议重新验证：2022–2024 训练、2025 walk-forward、TrialRegistry、DSR/PBO、2 倍成本、MFE/MAE。
- 在未过门槛前保持旧路径、`TRADING_MODE=off`，不做 cron/入口切换。

**Non-Goals:**

- 不新增数据源、不逐股/逐 bar 调 Tushare、不改账本 schema。
- 不优化参数直到“看起来能过”；不改变回测/上线门槛来迁就策略。
- 不启用 paper/live，不退役旧 `SwingOrchestrator`。
- 不做盘中实时交易或 LLM 方向决策。

## Decisions

### D1：v2 独立 strategy_id 与 manifest，v1 只读

使用 `momentum-daily-v2`、`trend-pullback-v2`、`oversold-reversal-v2`，版本 `2.0.0`；v1 保留代码/报告但不进入 enabled manifest。这样 v1/v2 可并排回测、归因，不会混算；archive 后可再决定是否重命名。替代方案是原地改 v1，但会丢失历史对照且违反版本可追溯。

### D2：成本感知的预期收益估计

每个信号用**目标距离**估计毛收益：momentum 取 `min(3%, 1.5×ATR/entry)`；trend 取 `min(前高距离, 2R)`；oversold 取 `MA5 距离`。往返成本用 `FeeModel` 的佣金/印花税/过户费 + 配置滑点（默认 0.16%–0.30%）。仅当 `expected_edge_pct >= 2 × round_trip_cost_pct` 时生成 BUY；信号证据记录 `expected_edge_pct/cost_pct/edge_cost_ratio`。替代方案是用历史均值预测收益，但容易引入前视/过拟合，故不用。

### D3：换手控制

每个策略每日最多 3 个新开仓候选；同一标的 5 个交易日内不得重复开仓；候选按风险调整信号强度排序。回测和实盘共用同一排序/冷却逻辑，避免“回测能过、实盘换手翻倍”。替代方案是只靠组合层 max_positions 限制，但无法阻止每日反复交易同一标的。

### D4：momentum 退出保持 T+1 约束

入场为 14:30 或次日开盘可成交价；首日不止损；次日收盘前退出。止损 `max(entry×0.98, entry-ATR)`，目标 `min(entry×1.03, entry+1.5ATR)`；隔夜跳空风险按 `ATR/entry` 折算仓位。这样保留原策略 horizon，但降低成本和隔夜损耗。

### D5：trend 入场质量优先于数量

在 v1 条件上增加：相对强度不低于基准、量能不放大（vol_ratio ≤1.2）、regime 非 crisis/数据完整；回踩区间 2%。止损/目标/保本/MA10/10 日时间止损不变。目标是把 2025 测试期 16.9% 回撤压到 15% 以内，同时保持正期望。

### D6：oversold 扩大确认样本并约束 payoff

保留 RSI2/BIAS/布林 + 恐慌 + capitulation setup；次日确认必须为反包/收复前高/长下影缩量之一；每日最多 3 个信号并视为一个风险单元；止损 `max(min(信号低点, entry-1.5ATR), entry×0.95)`；目标 MA5/MA10 或 RSI2>60–70；3–5 日时间止损；不追踪。用分年度报告确认训练/测试 payoff 是否改善。

### D7：验证协议与试验登记

回测固定为 2022–2024 训练、2025 测试；每年单独报告并合并；每笔交易记录 MFE/MAE；每个参数组合进入 `TrialRegistry`，报告全部试验 + Bonferroni/DSR/PBO；2 倍成本压力后期望必须仍为正。参数冻结后不得再改，除非新开变更。

### D8：晋升与切换闸门

v2 策略未同时满足：≥100–200 笔、扣费后正期望、回撤≤15%、t≥2、DSR≥0.95、PBO≤0.5、2 倍成本正、2025 测试期正——不得 paper；shadow ≥20 日且买入一致率≥80% 或差异有书面解释，才允许讨论 cron 切换。否则保持旧路径。

## Risks / Trade-offs

- [过拟合] → 只用训练期调参，2025 只评估一次；全量试验登记 + DSR/PBO；禁止反复看测试期调参。
- [成本估计偏低] → 使用 FeeModel + 滑点，并做 2 倍压力；若成本覆盖不足则减少交易。
- [策略仍无 edge] → 允许结论是“停止”，不强行上线；保留平台和旧路径。
- [v1/v2 并存复杂] → v1 默认 disabled，报告分 strategy_id；v2 通过 manifest 显式启用。
- [shadow 一致率低] → 先解释差异（新策略本应不同），但不把“不同”当成“更好”；以回测门槛为准。

## Migration Plan

1. 新增 v2 策略类/配置，不修改 v1 行为；测试全部通过。
2. 在本地仓跑 2022–2025 分年度 + 合并回测，输出 TrialRegistry/报告。
3. 若未过门槛：记录结论，保持 `TRADING_MODE=off`，结束。
4. 若过门槛：再跑 ≥20 日 shadow，达到一致率/解释要求后才讨论 paper；cron/入口切换另开变更。
5. 回滚：v2 仅通过 manifest 启用，删除/禁用 manifest 即回旧路径；不触碰生产账本。

## Open Questions

- 成本模型是否把印花税/过户费按最新规则固定？实现时用现有 `FeeModel`，若规则变化另开变更。
- v2 过门槛后是否复用 v1 的 strategy_id？当前决定不复用，保留 `-v2` 后缀。
