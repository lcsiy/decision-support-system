## ADDED Requirements

### Requirement: 分策略与合并账户双口径

系统 SHALL 同时输出每策略/sleeve 与合并账户的资金曲线、收益、最大回撤、波动、Sharpe/Sortino、费用与基准。策略贡献 MUST 可归因；同一笔成交 MUST NOT 重复计入。

#### Scenario: 分策略绩效

- **WHEN** 生成绩效报告
- **THEN** 必须列出每个策略的净值/收益/回撤/费用与基准，以及合并账户值

#### Scenario: 净值对账

- **WHEN** 计算合并净值
- **THEN** 必须等于各 sleeve 净值 + 现金，并与成交账本一致

### Requirement: 策略基准与多重检验

每个策略 SHALL 使用其 horizon 对应的基准。样本统计 MUST 报告样本量、均值、标准差、t 统计、DSR/PBO（如适用），并登记参数试验次数；MUST NOT 只报最优参数或最优策略。

#### Scenario: 参数试验

- **WHEN** 同一策略族进行了多次参数试验
- **THEN** 必须按试验族计算 DSR/PBO，不得把单次最优结果当作独立样本

#### Scenario: 样本不足

- **WHEN** 某策略样本量低于门槛
- **THEN** 报告必须标注“不显著”，不得据此上线

### Requirement: 归因按策略、因子、行业与持有期

系统 SHALL 按策略、因子、行业与持有期归因；费用/滑点 MUST 单列；跨策略同票的收益与风险 MUST 归属到对应 sleeve。

#### Scenario: 跨策略同票归因

- **WHEN** 两个策略持有同一股票
- **THEN** 各自的收益/费用必须归属到对应 sleeve，不得混算

#### Scenario: 费用单列

- **WHEN** 生成归因报告
- **THEN** 毛收益、费用、滑点、净收益必须分列
