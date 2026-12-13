## MODIFIED Requirements

### Requirement: 风险预算与单 sleeve 贡献

每个 sleeve SHALL 有独立的风险预算（按止损距离计算的最大账户风险）。任何订单 MUST 同时满足 sleeve 风险预算与账户总风险预算；多策略若配置了单组贡献上限则 MUST 执行。active-short 单策略按账户权益定仓并受组合风险总额约束。

#### Scenario: 单 sleeve 风险超限

- **WHEN** 配置贡献上限为 40% 且新仓将导致超限
- **THEN** 订单必须缩减或拒绝

#### Scenario: 账户总风险

- **WHEN** 所有 sleeve 的潜在止损风险之和超过账户预算
- **THEN** 新订单必须按优先级缩减或拒绝

## ADDED Requirements

### Requirement: 主动短线资金配置

active-short SHALL 以初始十万元、卖出后最新权益和可用现金计算预算，无固定现金缓冲，默认单策略权重 100%，最多三只，单股 20%，单笔计划风险 0.8%，组合 4%。同一账户不得混用两类资金规则。

#### Scenario: 成本门槛

- **WHEN** 按止损距离、剩余现金与 100 股整手量定仓后
- **THEN** 计入最低佣金、印花税、过户费和双边滑点。往返成本超过 0.30% 或现金不足时拒绝。已批准的同批订单预占现金和行业额度
