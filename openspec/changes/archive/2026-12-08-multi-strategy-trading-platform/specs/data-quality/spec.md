## ADDED Requirements

### Requirement: 关键数据失败必须阻断

系统 SHALL 把以下数据定义为“关键数据”：当日实时价格/报价、当日实时宽度、指数实时状态、交易日历/交易状态、涨跌停/停牌状态、当前持仓/止损/成交/可用数量。关键数据缺失、过期、覆盖不足或来源失败时，系统 MUST 抛出/记录 `DataUnavailable`，并禁止新开仓；已有仓位只能按可验证的规则减仓，MUST NOT 用默认值、中性分或旧数据继续决策。

#### Scenario: 实时宽度失败

- **WHEN** 14:30 全市场实时宽度抓取失败或覆盖不足
- **THEN** regime 必须按数据不可用处理，禁止新开仓，并记录 `data_unavailable`；不得使用 T-1 宽度

#### Scenario: 实时价格过期

- **WHEN** 当前价格的时间戳不是当日交易时段
- **THEN** 必须拒绝该价格，禁止基于它下单

#### Scenario: 涨跌停/停牌未知

- **WHEN** 执行前无法确认涨跌停或停牌状态
- **THEN** 必须拒绝订单，不得假设可成交

### Requirement: 禁止关键实时数据回退 T-1

对于关键实时数据，系统 MUST NOT 回退到上一交易日日线、上一快照或缓存值来“继续运行”。T-1 日线只能作为**历史参考**并显式标注 `as_of=T-1`，MUST NOT 被表述为“今日实时”；当日决策若需要实时数据而实时数据不可用，必须失败或暂停该策略。

#### Scenario: 回退请求

- **WHEN** 实时宽度不可用，代码尝试读取昨日日线宽度
- **THEN** 必须拒绝该回退，标记 `critical_data_unavailable`

#### Scenario: 历史参考

- **WHEN** 策略使用 T-1 日线计算 MA/ATR
- **THEN** 必须显式标注 `as_of` 为 T-1，并在今日实时 bar 缺失时不得生成基于“今日”的买卖信号

### Requirement: 非关键数据可显式降级

新闻、研报、历史行业分类、旧财报等非关键数据 MAY 降级：必须记录 `data_gap`、原因与影响范围；MUST NOT 用降级数据改变硬风控（止损/仓位/regime 关键判定）。降级信息 MUST 出现在决策审计与报告中。

#### Scenario: 新闻缺失

- **WHEN** 新闻接口不可用
- **THEN** 可继续运行，但必须记录 `data_gap=news`，且不得因“无新闻”而提升买入置信度

#### Scenario: 行业历史缺失

- **WHEN** 无 point-in-time 行业分类
- **THEN** 行业归因必须标注近似，不得用于硬风控

### Requirement: 数据可用性审计

每次决策 SHALL 记录关键数据集的 `as_of`、`source`、`is_stale`、`coverage`、`data_gap` 与是否允许降级。数据可用性状态 MUST 可被报告/告警读取，并用于解释“为什么今天没有交易”。

#### Scenario: 决策记录

- **WHEN** 生成买入/卖出决策
- **THEN** 审计中必须包含关键数据状态；若关键数据不可用，记录 `blocked_by_data=true`

#### Scenario: 运维日报

- **WHEN** 生成运维日报
- **THEN** 必须列出关键数据失败/降级项与影响
