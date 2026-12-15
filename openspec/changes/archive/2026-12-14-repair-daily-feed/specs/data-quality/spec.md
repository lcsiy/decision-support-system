## ADDED Requirements

### Requirement: 收盘同步发布与重试

系统 SHALL 满足以下条件。

#### Scenario: 收盘同步发布与重试

- **WHEN** 早期日报缺日线或指数
- **THEN** 报告未就绪，盘后另行补采核对完整性，不触发订单或改写交易账户
