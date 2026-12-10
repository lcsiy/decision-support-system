# decision-governance Specification

## Purpose
明确规则引擎与 LLM 的职责边界，保证买卖方向、止损、仓位由确定性规则决定，LLM 只做风险标注与解释；所有决策可复现、可审计、失败方向保守。

## Requirements

### Requirement: 规则优先

系统 SHALL 由确定性规则决定买卖方向、止损、止盈、时间止损、仓位与 regime 闸门。LLM MUST NOT 改变买卖方向、取消止损、突破仓位上限或修改 regime 结论；LLM 输出只能作为风险标注、解释或新闻摘要。

#### Scenario: LLM 与规则冲突

- **WHEN** 规则判定应止损，LLM 输出 HOLD
- **THEN** 系统必须按规则卖出，并在审计记录中保存 LLM 的反对意见

#### Scenario: LLM 推荐买入但闸门关闭

- **WHEN** 规则判定 regime 为 downtrend、禁止新开仓，LLM 推荐 BUY
- **THEN** 系统必须拒绝买入，不得因为 LLM 置信度高而放行

### Requirement: LLM 输入必须完整

若系统启用 LLM 参与分析，MUST 向其提供真实 OHLCV、当前价、当日涨跌幅、量比、持仓成本、regime 与止损价。缺少关键数据时，LLM MUST NOT 输出 BUY 或 SELL 方向；系统 MUST NOT 把“无数据”解释为中性或看多。

#### Scenario: 无日线数据

- **WHEN** 某候选的 OHLCV 缺失或为空
- **THEN** 系统必须禁止该候选进入 LLM 买入判定，并记录“数据不足”，不得让 LLM 在“无日线数据”下给出 BUY

### Requirement: 决策可复现

系统 SHALL 为每轮决策保存输入快照、规则版本、参数、LLM 模型与提示词版本、LLM 原始输出、最终动作与原因。使用相同输入与相同版本 MUST 能重放出相同的最终动作（LLM 非确定性部分必须记录并标注）。

#### Scenario: 重放某日决策

- **WHEN** 使用保存的输入快照与规则版本重放
- **THEN** 规则引擎的最终动作必须一致；LLM 输出若不一致，必须显示两次输出并标注为“非确定性”

### Requirement: 失败方向保守

系统 SHALL 在买入链路异常时拒绝买入；在卖出、风控或数据链路异常时执行保守退出或降低敞口。任何异常 MUST NOT 静默回退为 HOLD 或继续满仓。

#### Scenario: 买入 LLM 校验失败

- **WHEN** 买入侧 LLM 输出校验失败或超时
- **THEN** 系统必须跳过该候选或中止本轮买入，不得用默认 BUY/HOLD 继续

#### Scenario: 卖出风控异常

- **WHEN** 卖出侧风控或 LLM 异常
- **THEN** 系统必须按量化规则退出/减仓，并记录“风控降级”，不得默认继续持有

### Requirement: 全链路审计

系统 SHALL 记录从数据输入、候选、评分、规则判定、LLM 标注、订单、成交、持仓到绩效的完整链路。人工干预 MUST 记录操作人、时间、原因与授权来源，且不得绕过硬风控。

#### Scenario: 人工卖出

- **WHEN** 人工执行一笔卖出
- **THEN** 系统必须记录“manual”来源、原因与时间，并在绩效中单独标注

#### Scenario: 人工覆盖规则

- **WHEN** 人工尝试取消硬止损或提高仓位上限
- **THEN** 系统必须拒绝或要求显式高风险授权，并记录审计日志

### Requirement: 模型可降级

系统 SHALL 在 LLM 不可用、超时或输出异常时继续运行规则引擎、风控与数据链路；LLM 故障 MUST NOT 导致风控停止或持仓失管。

#### Scenario: LLM 服务不可用

- **WHEN** LLM API 连续失败
- **THEN** 系统必须切换到纯规则模式，继续执行止损/时间止损/仓位检查，并输出“LLM 不可用”告警

### Requirement: 策略级审计

每条决策 SHALL 记录 `strategy_id`、策略版本、配置、规则版本、`data_as_of`、输入快照、输出与 LLM 标注。重放 MUST 按策略版本执行；缺少 `strategy_id` 的决策记录 MUST 被拒绝或标记为 legacy。

#### Scenario: 重放策略决策

- **WHEN** 使用保存的输入快照与策略版本重放
- **THEN** 该策略的规则动作必须可复现；LLM 非确定性输出必须单独标注

#### Scenario: 缺少策略标识

- **WHEN** 写入决策审计时缺少 `strategy_id`
- **THEN** 必须拒绝并告警

### Requirement: LLM 证据按策略隔离

LLM 的证据/上下文 MUST 按策略构造，不得混入其他策略的持仓、信号或规则；LLM MUST NOT 改变任何策略的买卖方向或硬止损；一个策略的 LLM 失败 MUST NOT 中止其他策略。

#### Scenario: 跨策略上下文

- **WHEN** 为策略 A 构造 LLM 上下文
- **THEN** 不得包含策略 B 的持仓/信号/配置

#### Scenario: LLM 失败

- **WHEN** 策略 A 的 LLM 调用超时
- **THEN** 仅策略 A 降级，策略 B 与全局风控继续运行

### Requirement: 策略级人工干预审计

人工干预 MUST 记录 `strategy_id`、操作人、时间、原因与授权来源；硬止损与仓位上限 MUST NOT 被人工覆盖；跨策略干预 MUST 明确目标 sleeve。

#### Scenario: 人工取消止损

- **WHEN** 人工请求取消某策略的硬止损
- **THEN** 必须拒绝并写入审计

#### Scenario: 人工调仓

- **WHEN** 人工卖出某策略持仓
- **THEN** 必须记录 strategy_id/sleeve_id，并在分策略绩效中单独标注
