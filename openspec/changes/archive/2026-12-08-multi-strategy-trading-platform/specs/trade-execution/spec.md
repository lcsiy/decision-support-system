## ADDED Requirements

### Requirement: 订单/持仓/成交携带 strategy_id

系统 SHALL 在 orders、positions、fills、decisions 中记录 `strategy_id` 与 `sleeve_id`；缺少时 MUST 拒绝。T+1、费用、滑点、盈亏 MUST 按仓位/策略归属，并支持合并与分策略查询。

#### Scenario: 缺少 strategy_id

- **WHEN** 执行服务收到缺少 `strategy_id` 的订单
- **THEN** 必须拒绝并告警

#### Scenario: T+1 按仓位

- **WHEN** 同一股票存在来自不同策略的多个仓位
- **THEN** T+1 必须按各自仓位的 entry date 校验，不得按股票合并

### Requirement: client_order_id 幂等

系统 SHALL 为每笔订单生成唯一 `client_order_id`（如 `strategy:date:seq`）。网络重试或重复提交 MUST 复用同一 ID，不得生成新单；重复 ID MUST 被拒绝或去重。

#### Scenario: 网络重试

- **WHEN** 同一订单因超时被重发
- **THEN** 系统必须返回原订单状态，不得新增订单或成交

#### Scenario: 重复提交

- **WHEN** 同一 `client_order_id` 被再次提交
- **THEN** 必须去重并记录

### Requirement: 共享账户子账本

系统 SHALL 在单一券商账户内按 sleeve 维护虚拟子账本（cash/position/P&L）。订单与成交 MUST 带 `sleeve_id`；一个 sleeve 的卖出 MUST NOT 平掉另一个 sleeve 的仓位；子账与券商总账 MUST 可对账到每笔 fill。

#### Scenario: 跨 sleeve 卖出

- **WHEN** sleeve A 卖出其持仓
- **THEN** sleeve B 的同代码持仓不得被减少

#### Scenario: 日终对账

- **WHEN** 执行日终对账
- **THEN** 子账持仓/现金之和必须与券商总账一致，差异可解释到 fill/公司行为

### Requirement: 费用与滑点按策略归属

每笔 fill 的佣金、印花税、过户费、规费与滑点 MUST 记录并归属到 `strategy_id`/`sleeve_id`；合并报表可汇总，分策略报表 MUST 不重复计算。

#### Scenario: 分策略费用

- **WHEN** 生成策略绩效
- **THEN** 必须能按策略列出费用/滑点，且各策略之和等于账户总费用
