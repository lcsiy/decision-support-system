## ADDED Requirements

### Requirement: 策略专属股票池

每个策略 SHALL 声明自己的 universe policy；共享筛选流水线 MUST 按该 policy 执行。默认全局安全过滤（ST、停牌、流动性、上市天数、301/688/8）仍然生效；策略只能在显式 policy 中增加/放宽，且必须记录并回测。短线 momentum v2 默认排除 688/301/ETF；中长线若放开，必须有独立 policy 与风险参数。

#### Scenario: 不同策略不同股票池

- **WHEN** 短线策略与中长线策略同时筛选
- **THEN** 各自按自己的板块/价格/流动性/上市天数规则得到候选，不得共用同一 hardcode

#### Scenario: 策略未声明股票池

- **WHEN** 策略没有 universe policy
- **THEN** 该策略不得启用

### Requirement: 漏斗按策略记录

每次筛选 SHALL 记录该策略的 universe 总数、各层过滤后数量、排除原因、评分阈值后数量与最终候选。候选为空时 MUST 区分“无合格股票”与“数据失败”。

#### Scenario: 空候选

- **WHEN** 某策略当日候选为 0
- **THEN** 必须输出该策略的漏斗计数；若存在数据异常，标记为“数据失败”

### Requirement: 跨策略同票与去重

同一股票 MAY 被多个策略选中，但 MUST 在组合层合并风险/集中度；同一 sleeve 内未清仓的股票 MUST NOT 被重复下单。

#### Scenario: 同一 sleeve 重复选中

- **WHEN** 同一策略对已持仓股票再次产生 BUY 信号
- **THEN** 必须拒绝或按加仓规则处理，不得生成重复仓位

#### Scenario: 跨策略同票

- **WHEN** 两个策略选中同一股票
- **THEN** 允许各自建仓，但账户集中度/风险按合计计算
