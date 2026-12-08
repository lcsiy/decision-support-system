## Purpose

定义每日市场状态（regime）的判定、现金与总仓位闸门，确保系统在弱市不新开仓、在危机时不扩大敞口；这是短线策略的第一层生存条件。

## ADDED Requirements

### Requirement: 每日输出可审计的 regime 分类

系统 SHALL 在每个交易日、任何选股或交易决策之前，输出一个明确的 regime 分类，取值为 `uptrend`、`range`、`downtrend`、`crisis` 之一。判定 MUST 至少使用以下输入：基准指数收盘价与 MA20/MA60 的位置关系、MA20 斜率、市场宽度（上涨家数占比或全市场中位数收益）、指数/市场波动状态。每条判定 MUST 记录输入值、阈值、数据时间戳与判定结果。

#### Scenario: 指数跌破 MA20 且宽度转弱

- **WHEN** 上证收盘低于 MA20、MA20 斜率为负，且当日上涨家数占比低于 40%
- **THEN** regime 必须判为 `downtrend` 或 `crisis`，并记录触发该判定的具体指标值

#### Scenario: 数据缺失或过期

- **WHEN** 指数、宽度或波动数据缺失，或最新数据时间戳早于最近一个交易日
- **THEN** regime 必须按最保守档位（`crisis` 或 `downtrend`）处理，并标记 `data_stale=true`，不得按中性 50 分继续交易

### Requirement: 开仓闸门与 regime 绑定

系统 SHALL 仅在 regime 为 `uptrend` 或 `range` 且市场评分达到配置阈值时允许新开仓。`downtrend` MUST 禁止新开仓、只允许减仓或持有；`crisis` MUST 禁止新开仓并将总敞口压到配置的防御上限以下。

#### Scenario: 低分弱势市场仍想买

- **WHEN** 市场评分为 36.3 或 45.1、regime 为 `downtrend`，选股模块产生候选
- **THEN** 系统必须拒绝新开仓，并记录“regime 闸门拒绝”的原因，而不是把候选送入买入执行

#### Scenario: 强势市场允许开仓

- **WHEN** regime 为 `uptrend`、市场评分高于阈值、候选通过全部过滤
- **THEN** 系统允许按仓位规则开仓，并在决策记录中写入 regime 与市场评分

### Requirement: 总仓位上限随 regime 缩放

系统 SHALL 为每个 regime 定义最大总敞口与现金下限（例如 `uptrend` 最高 80%、`range` 最高 50%、`downtrend` 最高 20%、`crisis` 最高 10% 或空仓）。任何买入指令 MUST 在加总后仍满足该上限；超限时 MUST 缩减或拒绝。

#### Scenario: 加仓后超过总敞口

- **WHEN** 当前总敞口 45%、regime 为 `range`（上限 50%），新买入计划为 10%
- **THEN** 系统必须将新买入缩减到 5% 或拒绝，并记录缩减原因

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
