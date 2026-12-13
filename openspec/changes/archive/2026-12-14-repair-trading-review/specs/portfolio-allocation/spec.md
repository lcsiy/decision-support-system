## MODIFIED Requirements

### Requirement: 分层 kill switch

系统 SHALL 支持账户级、sleeve 级、标的级 kill switch。账户回撤/日亏/数据异常触发 reduce-only 或 halt；sleeve 回撤触发预算减半/停用；标的停牌/跌停/数据过期禁止新单。触发后 MUST 只允许减仓，实盘和手动停机恢复 MUST 人工复核并记录，模拟策略暂停按交易日恢复。

#### Scenario: 账户回撤

- **WHEN** 账户回撤达到配置阈值
- **THEN** 所有 sleeve 停止新开仓，只允许减仓，并输出告警

#### Scenario: 单 sleeve 回撤

- **WHEN** 某 sleeve 回撤达到其阈值
- **THEN** 该 sleeve 预算减半或停用，其他 sleeve 不受影响（除非触发账户级）

## ADDED Requirements

### Requirement: 持仓预算与风险口径

系统 SHALL 将持仓累计等价权益计入已使用的策略预算、行业市值、组合市值与止损风险。独立资金分组缺失时仍须执行单策略限制。

#### Scenario: 分配前复核已有持仓

- **WHEN** 持仓原始市值 4000 元、等价权益增加 1000 元、环境允许的总敞口为 5000 元
- **THEN** 不允许新增仓位，原始成交数量保持不变
