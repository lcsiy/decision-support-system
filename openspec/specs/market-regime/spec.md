# market-regime Specification

## Purpose
定义每日市场状态（regime）的判定、现金与总仓位闸门，确保系统在弱市不新开仓、在危机时不扩大敞口；这是短线策略的第一层生存条件。

## Requirements

### Requirement: 每日输出可审计的 regime 分类

系统 SHALL 在每个交易日、任何选股或交易决策之前，输出一个明确的 regime 分类，取值为 `uptrend`、`range`、`downtrend`、`crisis` 之一。判定 MUST 至少使用以下输入：基准指数收盘价与 MA20/MA60 的位置关系、MA20 斜率、市场宽度（上涨家数占比或全市场中位数收益）、指数/市场波动状态。每条判定 MUST 记录输入值、阈值、数据时间戳与判定结果。

#### Scenario: 指数跌破 MA20 且宽度转弱

- **WHEN** 上证收盘低于 MA20、MA20 斜率为负，且当日上涨家数占比低于 40%
- **THEN** regime 必须判为 `downtrend` 或 `crisis`，并记录触发该判定的具体指标值

#### Scenario: 数据缺失或过期

- **WHEN** 指数、宽度或波动数据缺失，或最新数据时间戳早于最近一个交易日
- **THEN** regime 必须按最保守档位（`crisis` 或 `downtrend`）处理，并标记 `data_stale=true`，不得按中性 50 分继续交易

### Requirement: 开仓闸门与 regime 绑定

系统 SHALL 按每个策略的 regime policy 决定该 sleeve 的新开仓许可与最大敞口。默认规则：`uptrend`/`range` 允许新开仓；`downtrend` 默认禁止新开仓，仅允许策略显式声明的 `rebound` 状态以受限敞口参与；`crisis` MUST 禁止新开仓并将总敞口压到防御上限以下。`rebound` MUST 同时满足策略定义的条件（如 breadth thrust/今日宽度、指数单日涨幅、收盘位置），且不得超过该 sleeve 的 20% 敞口、1 个仓位与更紧止损；没有有效 rebound 信号时，`downtrend` 仍必须拒绝新开仓。市场评分/战略分 MUST 作为附加门槛，不得覆盖 `crisis`。

#### Scenario: 低分弱势市场仍想买

- **WHEN** 市场评分为 36.3 或 45.1、regime 为 `downtrend`，且策略没有有效的 rebound 信号
- **THEN** 系统必须拒绝新开仓，并记录“regime 闸门拒绝”的原因

#### Scenario: 弱势中的有效 rebound

- **WHEN** regime 为 `downtrend`，但策略的 rebound 条件成立（如 breadth thrust、指数单日 ≥+2%、收盘 ≥MA10/MA20）
- **THEN** 仅允许该 sleeve 1 个仓位、≤20% 敞口、紧止损，并记录为 `rebound` 而非趋势翻转

#### Scenario: 强势市场允许开仓

- **WHEN** regime 为 `uptrend`、市场评分高于阈值、候选通过全部过滤
- **THEN** 系统允许按该策略仓位规则开仓，并记录 regime、策略 policy 与市场评分

### Requirement: 总仓位上限随 regime 缩放

系统 SHALL 为每个策略的 regime policy 定义该 sleeve 的最大敞口与现金下限，并由 portfolio-allocation 汇总为账户级上限。默认参考：`uptrend` 单 sleeve 最高 80%、`range` 最高 50%、`downtrend` 最高 20%、`crisis` 最高 10% 或空仓；`rebound` 状态不得超过 20% 且最多 1 个仓位。任何买入指令 MUST 同时满足 sleeve 与账户级上限；超限时 MUST 缩减或拒绝。

#### Scenario: 加仓后超过总敞口

- **WHEN** 当前 sleeve 敞口 45%、regime 为 `range`（上限 50%），新买入计划为 10%
- **THEN** 系统必须将新买入缩减到 5% 或拒绝，并记录缩减原因

#### Scenario: rebound 敞口

- **WHEN** regime 为 `downtrend` 且 rebound 信号成立
- **THEN** 该 sleeve 的敞口上限不得超过 20%，且最多 1 个仓位

### Requirement: regime 变化触发降档

系统 SHALL 在 regime 从高档位降到低档位时，自动收紧止损、降低总仓位上限，并禁止加仓；不得因为单日反弹立即恢复高档位，恢复 MUST 满足连续确认条件。

#### Scenario: 从 range 跌入 downtrend

- **WHEN** 前一日 regime 为 `range`，当日指数跌破 MA20 且宽度低于阈值
- **THEN** 系统必须切换到 `downtrend`，将总敞口上限降至配置值，并禁止当日新开仓

### Requirement: regime 评估可复现

系统 SHALL 将 regime 评估所需的原始数据快照、指标计算、阈值与结论持久化；相同输入在相同规则版本下 MUST 得到相同结论。

#### Scenario: 重放某日 regime

- **WHEN** 使用已保存的某交易日输入快照与相同规则版本重放
- **THEN** 系统必须输出与当日完全一致的 regime 分类和闸门结论

### Requirement: 每策略 regime policy

市场 regime 的共享特征（指数、宽度、波动、斜率）SHALL 由共享服务计算；每个策略 MUST 声明自己的 regime policy，并决定其 sleeve 的最大敞口与新开仓许可；共享风险引擎 MUST 按该策略 policy 执行，MUST NOT 将某一策略的 MA60/MA20 阈值硬编码为全局规则。

#### Scenario: 两个策略不同 horizon

- **WHEN** 短线策略与中长线策略同时运行
- **THEN** 短线可使用战术层/rebound，中长线使用更慢的 MA60/MA120；两者共享特征但决策不同

#### Scenario: 策略 policy 缺失

- **WHEN** 策略未声明 regime policy
- **THEN** 该策略不得启用

### Requirement: 宽度 thrust 与单日宽度分离

共享 regime 特征 SHALL 提供 `breadth_ema10` 与 `breadth_thrust`（10 日 EMA 宽度从 <0.40 升到 >0.615）。单日宽度 MUST NOT 被当作 thrust 或满仓许可；单日极端宽度只能用于恐慌/rebound 识别，且必须结合收盘位置与次日确认。数据缺失/过期 MUST fail-closed。

#### Scenario: 单日 96% 宽度

- **WHEN** 当日宽度 96%，但 10 日 EMA 宽度未完成 <0.40 → >0.615 的 thrust
- **THEN** 不得按 thrust 放行满仓；最多按 rebound/战术规则小仓

#### Scenario: 10 日 breadth thrust

- **WHEN** 10 日 EMA 宽度从 <0.40 升到 >0.615，且指数站回 MA10/MA20
- **THEN** 可按策略 policy 提高敞口，并记录 thrust 证据

### Requirement: 连续战略分与敞口

Regime policy SHALL 支持 0–100 战略分与连续/分档敞口（如 <40 不开、40–60 半仓、>60 全仓），不得只支持二元 `allow_new`。战略分与阈值 MUST 可配置、可回测、可审计；`crisis` 仍为硬阻断。

#### Scenario: 战略分 45

- **WHEN** 战略分为 45、regime 非 crisis
- **THEN** 最多允许半仓，不得满仓

#### Scenario: 战略分 65

- **WHEN** 战略分为 65、无数据缺失、regime 允许
- **THEN** 可按策略 policy 允许至该 sleeve 的敞口上限
