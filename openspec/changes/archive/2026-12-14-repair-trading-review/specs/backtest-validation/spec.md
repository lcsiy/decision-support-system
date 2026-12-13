## ADDED Requirements

### Requirement: 完整回放

系统 SHALL 满足以下条件。

#### Scenario: 完整回放验收

- **WHEN** 期间策略停用、跨日缺失或触发风控
- **THEN** 历史持仓必须纳入归因，缺交易日拒绝执行。回放隔离账本、告警和报告，分别统计观察及实际风控组
