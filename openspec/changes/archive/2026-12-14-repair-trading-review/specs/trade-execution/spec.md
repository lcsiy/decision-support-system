## ADDED Requirements

### Requirement: 同日重复运行

系统 SHALL 满足以下条件。

#### Scenario: 同日重复运行验收

- **WHEN** 交易日已有持久化报告
- **THEN** 保留首次有效报告，后续尝试单独留存并区分当次指令与累计成交。运维日报读取最新持久化结果，试运行不更新该入口
