# strategy-redesign Specification

## Purpose

定义三个短线策略 v2 的入场、退出、成本过滤与重新验证契约，确保在 2022–2025 回测和 shadow 未过门槛前不切换实盘入口。

## Requirements

### Requirement: v2 策略版本与兼容边界

系统 SHALL 提供 `momentum-daily-v2`、`trend-pullback-v2`、`oversold-reversal-v2` 三个独立策略实例，版本号为 `2.0.0`；v1 实例保留只读/禁用状态，MUST NOT 默认启用。平台、数据、账本、风控、sleeve 与 kill switch 行为 MUST 保持不变。

#### Scenario: v1 默认禁用

- **WHEN** 未显式启用 v2 manifest
- **THEN** 系统只运行旧路径/只读分析，不得产生 v1 或 v2 的新订单

#### Scenario: 版本隔离

- **WHEN** 同一策略族同时存在 v1 与 v2
- **THEN** 两者的 `strategy_id`、sleeve、绩效与回测报告必须可独立识别，不得混算

### Requirement: 成本感知入场过滤

每个 v2 候选信号 SHALL 计算预期毛收益、往返成本与 `edge_cost_ratio`；当预期毛收益不高于配置的 2 倍往返成本时 MUST NOT 产生买入信号。信号证据 MUST 记录预期收益、成本、ratio 与数据来源。

#### Scenario: 低成本覆盖不足

- **WHEN** 预期毛收益 1.2%，往返成本 0.3%，ratio=4
- **THEN** 允许进入后续风控/排序

#### Scenario: 成本吞噬边缘

- **WHEN** 预期毛收益 0.4%，往返成本 0.3%，ratio=1.33
- **THEN** 必须拒绝该信号并记录 `edge_below_cost`

### Requirement: momentum-daily-v2

`momentum-daily-v2` SHALL 保留 1–2 日 horizon，但必须：每日最多产生 3 个新开仓候选；同一标的 5 个交易日内不得重复开仓；只从池内前 10% 且量比 >1.5、收盘位置 >70% 的候选中选择；入场为 14:30 或次日开盘可成交价；次日收盘前退出。止损默认 -2% 或 1 ATR 取更近者，目标 +2%–3% 或 1.5–2 ATR 取更保守者；首日不得止损，隔夜跳空风险 MUST 折算仓位。

#### Scenario: 降低换手

- **WHEN** 同一交易日有 10 个满足条件的候选
- **THEN** 最多输出 3 个按风险调整强度排序的信号

#### Scenario: 重复开仓冷却

- **WHEN** 某标的在 5 个交易日内已开仓并退出
- **THEN** 不得再次产生买入信号

### Requirement: trend-pullback-v2

`trend-pullback-v2` SHALL 保留 3–10 日 horizon，并要求：MA20>MA60、价格回踩 MA5/MA10 的 2% 区间、RSI(6) 30–45、止跌阳线且量能不放大、相对强度不低于基准；regime 为 crisis 或数据缺失时 MUST NOT 开仓。止损为 swing low 或 1.5 ATR 更近者；目标为前高或 2R；+1R 保本；MA10 跟踪；10 日时间止损。每日最多 3 个候选。

#### Scenario: 趋势回踩确认

- **WHEN** 均线多头、回踩 MA10、RSI6=38、止跌阳线、相对强度为正
- **THEN** 允许产生一个买入候选

#### Scenario: 弱势中回踩

- **WHEN** 指数处于 crisis 或数据不完整
- **THEN** 不得产生买入信号

### Requirement: oversold-reversal-v2

`oversold-reversal-v2` SHALL 保留 1–5 日 horizon，并要求：RSI(2)<10 或 BIAS(20) 低于 -2σ 或跌破布林下轨；同时出现恐慌宽度（上涨占比<20% 或跌停家数>2×20 日均值）与放量 capitulation；setup 后次日必须出现反包/收复前高/长下影缩量止跌之一才入场；crisis/跌停链 MUST NOT 开仓。每日最多 3 个信号并视为一个风险单元；止损为信号低点/-1.5 ATR/硬 -5%；目标 MA5/MA10 或 RSI(2)>60–70；3–5 日时间止损；+1R 保本；MUST NOT 使用追踪止损。

#### Scenario: 超跌未确认

- **WHEN** setup 满足但次日继续放量下跌
- **THEN** 不得入场，继续观察

#### Scenario: 低相关分散

- **WHEN** 与 momentum v2 同时运行
- **THEN** 必须有独立 sleeve、独立风险预算，并报告两者月收益相关性

### Requirement: 重新验证协议

v2 策略 MUST 使用 2022–2024 训练、2025 walk-forward 测试；只读本地批量仓，不逐 bar 调 Tushare；报告至少包括分年度与合并的笔数、扣费后期望、胜率、盈亏比、最大回撤、t 统计、DSR、PBO、2 倍成本压力、MFE/MAE 与相对基准。所有参数试验 MUST 进入 TrialRegistry 并做 family-wise 校正。

#### Scenario: 样本外不显著

- **WHEN** 2025 测试期 t<2 或 DSR<0.95
- **THEN** 必须判定不通过，不得以训练期表现替代

#### Scenario: 成本压力失败

- **WHEN** 2 倍成本压力后期望转负
- **THEN** 必须停止该策略，不得上线

### Requirement: 晋升与切换约束

在无真实券商自动下单的场景下，系统 SHALL 允许取消长周期等待与冻结限制，直接启用多策略平台默认入口并以 `TRADING_MODE=paper` 运行（产出每日人工参考决策并将模拟成交与持仓持久化至 SQLite v3 账本，同时保留 `DSS_LEGACY_SWING=1` / `--legacy` 一键回滚与旧追踪池只读导出）。真实券商自动下单（`live`）在回测、风险与券商适配器均达标前 MUST NOT 启用。

#### Scenario: 无券商参考模式直接运行

- **WHEN** 系统以 `TRADING_MODE=paper` 运行且未接入真实券商
- **THEN** 系统正常输出每日策略参考建议并持久化模拟成交与净值快照，支持按日回顾迭代

#### Scenario: 真实券商自动实盘受限

- **WHEN** 尝试启用 `TRADING_MODE=live` 但未接入真实券商适配器或未过实盘门槛
- **THEN** 系统必须 fail-closed 拒绝启动，禁止静默使用模拟成交替代实盘
