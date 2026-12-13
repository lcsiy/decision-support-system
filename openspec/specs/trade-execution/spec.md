# trade-execution Specification

## Purpose
把“决策”与“成交”彻底分离，保证记录的价格、数量、费用与状态都是可成交、可审计的，并正确执行 A 股 T+1、涨跌停、停牌与交易时段约束。

## Requirements

### Requirement: 决策记录与成交记录分离

系统 SHALL 为每笔交易分别记录决策价（decision price）、委托价（order price）、成交价（fill price）、成交数量、成交时间、费用、滑点与订单状态。真实交易没有成交回报时，交易只能标记为 `decision` 或 `simulated`，MUST NOT 标记为 `filled`。盈亏计算 MUST 基于成交价与费用，而不是决策价。

#### Scenario: 决策后未成交

- **WHEN** 真实交易在 14:30 生成买入决策，但没有成交回报
- **THEN** 该记录必须保持 `decision` 状态，不得计入持仓、盈亏或胜率

#### Scenario: 部分成交

- **WHEN** 买入委托只成交了一部分
- **THEN** 系统必须按实际成交数量建仓，剩余数量标记为未成交或撤销，不得按计划数量记账

### Requirement: T+1 约束

系统 SHALL 强制 A 股 T+1：当日买入的仓位 MUST NOT 当日卖出。任何卖出指令在执行前 MUST 校验该仓位至少已持有 1 个交易日；违反时 MUST 拒绝并记录。

#### Scenario: 当日买入当日卖出

- **WHEN** 系统尝试对当日新建仓位执行卖出
- **THEN** 卖出必须被拒绝，并记录“T+1 限制”，不得静默成交

### Requirement: 涨跌停、停牌与无法成交处理

系统 SHALL 按板块规则判断涨跌停（主板 10%、创业板/科创板 20%、ST 5%），并处理停牌、无量、跌停排队等无法成交场景。涨停时 MUST NOT 假设买入成交；跌停时 MUST NOT 假设卖出成交；无法成交 MUST 记录并给出次日处理建议。

#### Scenario: 涨停买入

- **WHEN** 候选股票开盘或盘中涨停，系统发出买入指令
- **THEN** 买入必须标记为未成交，不得按涨停价计入持仓

#### Scenario: 跌停止损

- **WHEN** 持仓触发止损，但股票跌停无法卖出
- **THEN** 系统必须记录“跌停未成交”，并在下一可交易日优先处理，不得假装已止损

### Requirement: 费用与滑点必须计入

系统 SHALL 在回测、纸面与实盘绩效中计入佣金、印花税、过户费和滑点。每笔交易 MUST 记录费用明细；绩效报告 MUST 使用扣费后的净收益。

#### Scenario: 计算单笔净收益

- **WHEN** 一笔买入和卖出完成
- **THEN** 净收益必须扣除双边佣金、卖出印花税、过户费与配置的滑点，不得只报毛收益

### Requirement: 交易时段与交易日约束

系统 SHALL 只在交易日、交易时段内生成可执行订单。周末、法定节假日、盘后运行 MUST 进入 dry-run 或拒绝写入交易；使用实时行情前 MUST 校验行情日期与交易日历。

#### Scenario: 周六运行

- **WHEN** 系统在周六 14:30 运行
- **THEN** 不得生成真实买入/卖出记录，只能输出 dry-run 报告

#### Scenario: 节假日行情

- **WHEN** 实时或分钟行情返回的日期不是当前交易日
- **THEN** 系统必须拒绝该行情并标记 stale，不得用旧价成交

### Requirement: 可成交性校验

系统 SHALL 在下单前校验价格、成交量、停牌状态与涨跌停状态；价格超出当日涨跌停范围、成交量为 0 或股票停牌时 MUST 拒绝下单。所有拒绝 MUST 记录原因。

#### Scenario: 无量股票

- **WHEN** 候选股票当日成交量为 0
- **THEN** 买入指令必须被拒绝，并记录“无量/停牌”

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

### Requirement: 模拟成交事务

paper 模式 MUST 使用决策报价生成模拟回报，明确 filled_paper，费用和滑点各计一次。账户使用统一 decisions.db，不按初始本金分库。不得把模拟回报当作券商确认。

#### Scenario: 观察或拒单

- **WHEN** dry-run、全局停机、委托未受理或已撤销
- **THEN** 不得写入模拟成交。live 未接券商时显式失败

#### Scenario: 交易一致性

- **WHEN** 持久化模拟会话
- **THEN** 按成交标识去重，持仓、委托、成交、净值及决策快照一起提交。禁止向已有后续净值的账户回填或以不同本金续写

### Requirement: 同日重复运行

系统 SHALL 满足以下条件。

#### Scenario: 同日重复运行验收

- **WHEN** 交易日已有持久化报告
- **THEN** 保留首次有效报告，后续尝试单独留存并区分当次指令与累计成交。运维日报读取最新持久化结果，试运行不更新该入口
