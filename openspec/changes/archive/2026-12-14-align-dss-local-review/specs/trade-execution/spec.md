## MODIFIED Requirements

### Requirement: 决策记录与成交记录分离

系统 SHALL 为每笔交易分别记录决策价（decision price）、委托价（order price）、成交价（fill price）、成交数量、成交时间、费用、滑点与订单状态。真实交易没有成交回报时，交易只能标记为 `decision` 或 `simulated`，MUST NOT 标记为 `filled`。盈亏计算 MUST 基于成交价与费用，而不是决策价。

#### Scenario: 决策后未成交

- **WHEN** 真实交易在 14:30 生成买入决策，但没有成交回报
- **THEN** 该记录必须保持 `decision` 状态，不得计入持仓、盈亏或胜率

#### Scenario: 部分成交

- **WHEN** 买入委托只成交了一部分
- **THEN** 系统必须按实际成交数量建仓，剩余数量标记为未成交或撤销，不得按计划数量记账

## ADDED Requirements

### Requirement: 模拟成交事务

paper 模式 MUST 使用决策报价生成模拟回报，明确 filled_paper，费用和滑点各计一次。账户使用统一 decisions.db，不按初始本金分库。不得把模拟回报当作券商确认。

#### Scenario: 观察或拒单

- **WHEN** dry-run、全局停机、委托未受理或已撤销
- **THEN** 不得写入模拟成交。live 未接券商时显式失败

#### Scenario: 交易一致性

- **WHEN** 持久化模拟会话
- **THEN** 按成交标识去重，持仓、委托、成交、净值及决策快照一起提交。禁止向已有后续净值的账户回填或以不同本金续写
