## Why

2022–2025 三年回测显示三个短线策略均未通过 live 门槛：`momentum-daily-v1` 测试期单笔期望 -0.996%、回撤 83%、t=-5.83；`trend-pullback-v1` 测试期期望 +0.245% 但回撤 16.9%、t=0.67；`oversold-reversal-v1` 测试样本仅 31 笔、DSR 0.929。79 个交易日的 legacy shadow 买入一致率仅 11.39%、卖出 63.08%。继续切换入口会把未验证策略投入实盘，因此必须先做策略重设计与重新验证。

## What Changes

- 重设计 `momentum-daily-v1`：加入“预期收益必须覆盖 2 倍往返成本”的硬过滤、降低每日/每年换手、改进 T+1 退出与隔夜跳空处理；目标是把负期望转为可验证的正期望。
- 重设计 `trend-pullback-v1`：提高入场确认质量（趋势/量价/相对强度/regime 共振），降低回撤；保留 3–10 日 horizon、1R 保本、MA10 跟踪与 10 日时间止损。
- 重设计 `oversold-reversal-v1`：扩大 setup/确认样本，明确 payoff 结构，保留次日确认、MA5/MA10 止盈、3–5 日时间止损与低相关分散价值。
- 新增统一的**成本感知与实验登记**要求：每个候选信号必须给出预期收益/成本比；每次参数试验进入 TrialRegistry；报告全量试验并做 family-wise 校正。
- 明确重新验证协议：2022–2024 训练、2025 walk-forward 测试；报告 DSR、PBO、2 倍成本压力、MFE/MAE、分年度与合并结果；未过门槛不得 paper/live，也不得切换 14:30 cron 或退役旧编排器。
- 平台、数据、账本 v3、风控、sleeve、kill switch、回测仓与原有 capability 行为保持不变。

## Capabilities

### New Capabilities

- `strategy-redesign`: 定义三个短线策略 v2 的入场/退出/成本过滤/实验与验证契约，以及与平台 v1 策略的兼容边界。

### Modified Capabilities

- `backtest-validation`: 增加成本感知门槛、TrialRegistry/family-wise、DSR/PBO、MFE/MAE、分年度 walk-forward 与“负期望必须停止”的硬要求。

## Impact

- 代码：`dss/strategies/`（三个策略 v2 与共享成本过滤）、`dss/backtest/`（实验配置/报告）、`dss/kernel/strategy_config.py`（参数版本/试验登记）、相关测试。
- 数据：继续只读本地批量仓；不新增 Tushare 逐股/逐 bar 调用。
- 运行：不切换 cron、不改 `TRADING_MODE`、不迁移/写生产账本、不启用 paper/live；旧 `SwingOrchestrator` 保持原样，直到新策略和 shadow 均过门槛。
