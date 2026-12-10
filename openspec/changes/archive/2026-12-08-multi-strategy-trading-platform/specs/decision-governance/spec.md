## ADDED Requirements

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
