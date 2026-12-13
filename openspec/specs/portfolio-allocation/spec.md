# portfolio-allocation Specification

## Purpose

在多个策略之间分配资金与风险，保证账户级总敞口、集中度、相关性、现金缓冲与 kill switch 可控，并在合并账户与分策略两个层面都可审计。

## Requirements

### Requirement: Sleeve 与资金权重

每个策略 SHALL 对应一个 sleeve，sleeve 有明确的资金权重与现金缓冲。所有 sleeve 权重 + 最低现金缓冲 MUST ≤ 100%。再平衡 MUST 按配置周期（如周/月）执行并记录，不得因单日信号临时改变资金权重。

#### Scenario: 权重超 100%

- **WHEN** 配置的 sleeve 权重之和 + 最低现金大于 100%
- **THEN** 系统必须拒绝启动或按比例缩减，并记录

#### Scenario: 现金缓冲

- **WHEN** 账户现金低于配置的最低缓冲
- **THEN** 新开仓必须被缩减或拒绝，优先保留缓冲

### Requirement: 风险预算与单 sleeve 贡献

每个 sleeve SHALL 有独立的风险预算（按止损距离计算的最大账户风险）。任何订单 MUST 同时满足 sleeve 风险预算与账户总风险预算；多策略若配置了单组贡献上限则 MUST 执行。active-short 单策略按账户权益定仓并受组合风险总额约束。

#### Scenario: 单 sleeve 风险超限

- **WHEN** 配置贡献上限为 40% 且新仓将导致超限
- **THEN** 订单必须缩减或拒绝

#### Scenario: 账户总风险

- **WHEN** 所有 sleeve 的潜在止损风险之和超过账户预算
- **THEN** 新订单必须按优先级缩减或拒绝

### Requirement: 账户级敞口、集中度与相关性

系统 SHALL 在账户级计算 gross/net 敞口、单票、行业与策略相关性。同一股票被多个 sleeve 持有时 MUST 按合计市值计入集中度；相关性超过阈值（如 0.7）的 sleeve MUST 合并计算风险/敞口；极端行情 MUST 做压力测试。

#### Scenario: 跨策略同票

- **WHEN** 两个 sleeve 同时持有同一股票
- **THEN** 该股票的账户集中度按合计市值计算，超过上限时新订单被拒绝或缩减

#### Scenario: 高相关 sleeve

- **WHEN** 两个 sleeve 的 60 日收益相关性超过 0.7
- **THEN** 系统必须按合并风险预算约束两者，而不是各自独立放行

### Requirement: 分层 kill switch

系统 SHALL 支持账户级、sleeve 级、标的级 kill switch。账户回撤/日亏/数据异常触发 reduce-only 或 halt；sleeve 回撤触发预算减半/停用；标的停牌/跌停/数据过期禁止新单。触发后 MUST 只允许减仓，实盘和手动停机恢复 MUST 人工复核并记录，模拟策略暂停按交易日恢复。

#### Scenario: 账户回撤

- **WHEN** 账户回撤达到配置阈值
- **THEN** 所有 sleeve 停止新开仓，只允许减仓，并输出告警

#### Scenario: 单 sleeve 回撤

- **WHEN** 某 sleeve 回撤达到其阈值
- **THEN** 该 sleeve 预算减半或停用，其他 sleeve 不受影响（除非触发账户级）

### Requirement: 资金竞争与分配顺序

当多个策略同时产生买入信号而资金/风险预算不足时，系统 SHALL 按预定义、可审计的优先级分配（如风险调整后信号强度 > sleeve 权重 > strategy_id 字典序），不得由最后运行的策略抢占。分配结果 MUST 记录。

#### Scenario: 资金不足

- **WHEN** 两个 sleeve 同时请求买入且只剩一个仓位预算
- **THEN** 系统必须按优先级选择一个，另一个标记为未分配，并记录原因

### Requirement: 合并与分策略报表

系统 SHALL 同时输出账户合并报表与每 sleeve/策略报表：净值、收益、最大回撤、敞口、费用、归因、基准。现金 MUST 可对账；不得重复计算同一笔成交。

#### Scenario: 合并净值

- **WHEN** 生成日报
- **THEN** 合并净值必须等于各 sleeve 净值 + 现金，且与成交账本一致

#### Scenario: 策略贡献

- **WHEN** 生成绩效报告
- **THEN** 必须列出每策略对账户收益/风险的贡献，不能只报合并数

### Requirement: 主动短线资金配置

active-short SHALL 以初始十万元、卖出后最新权益和可用现金计算预算，无固定现金缓冲，默认单策略权重 100%，最多三只，单股 20%，单笔计划风险 0.8%，组合 4%。同一账户不得混用两类资金规则。

#### Scenario: 成本门槛

- **WHEN** 按止损距离、剩余现金与 100 股整手量定仓后
- **THEN** 计入最低佣金、印花税、过户费和双边滑点。往返成本超过 0.30% 或现金不足时拒绝。已批准的同批订单预占现金和行业额度

### Requirement: 持仓预算与风险口径

系统 SHALL 将持仓累计等价权益计入已使用的策略预算、行业市值、组合市值与止损风险。独立资金分组缺失时仍须执行单策略限制。

#### Scenario: 分配前复核已有持仓

- **WHEN** 持仓原始市值 4000 元、等价权益增加 1000 元、环境允许的总敞口为 5000 元
- **THEN** 不允许新增仓位，原始成交数量保持不变
