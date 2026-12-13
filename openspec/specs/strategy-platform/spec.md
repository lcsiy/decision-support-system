# strategy-platform Specification

## Purpose

定义多策略交易平台的策略插件契约、元数据、注册/生命周期、隔离边界与配置规范，使不同逻辑、不同 horizon 的策略共享数据/执行/风控/账本，而平台本身不被锁死在任一策略。

## Requirements

### Requirement: 策略元数据必须完整

系统 SHALL 要求每个策略声明并持久化：`strategy_id`（唯一、kebab-case）、显示名、`horizon`（如 `SHORT_1_10D` / `SHORT_1_5D` / `MEDIUM_1_2M`）、股票池策略、regime policy、风险画像（单笔风险/最大持仓/止损参数）、资金权重、最大持有期、评估基准、版本号。缺少任一必需字段或取值非法时，注册 MUST 被拒绝。

#### Scenario: 元数据完整

- **WHEN** 策略注册时提供完整元数据且 `strategy_id` 未被占用
- **THEN** 系统必须注册成功，并在注册表中记录版本与配置摘要

#### Scenario: 缺少 horizon

- **WHEN** 策略注册时缺少 `horizon`
- **THEN** 注册必须被拒绝，并返回缺失字段

#### Scenario: 重复 strategy_id

- **WHEN** 两个策略使用相同 `strategy_id` 且未提升版本
- **THEN** 后注册者必须被拒绝

### Requirement: 策略必须隔离于外部系统

策略 SHALL 只通过 `MarketSnapshot`、`PortfolioView` 和声明的 ports 读取数据/提交信号；MUST NOT 直接访问 Tushare、SQLite、broker、文件系统或另一个策略的状态。策略产生的订单 MUST 经共享风险引擎与执行服务。

#### Scenario: 策略绕过端口

- **WHEN** 策略尝试直接调用数据适配器或写数据库
- **THEN** 该策略必须无法通过契约测试/运行期注入，不得启用

#### Scenario: 策略信号

- **WHEN** 策略输出一个 `Signal`
- **THEN** 该信号必须经共享风险引擎校验后才可转为 `OrderIntent`

### Requirement: 注册表与失败隔离

系统 SHALL 支持策略注册、启用、停用、版本管理。停用的策略 MUST NOT 产生新开仓信号。保留原策略供存量持仓复核，执行仍受共享风控约束；单个策略异常 MUST NOT 中止其他策略或全局风控；异常 MUST 记录 `strategy_id` 与原因。

#### Scenario: 停用策略

- **WHEN** 某策略被停用
- **THEN** 不调用其信号生成方法。已有持仓按原 strategy_id 复核，复核失败时禁止新增仓位并记录原因

#### Scenario: 单策略异常

- **WHEN** 一个策略在信号生成时抛异常
- **THEN** 其他策略继续运行，异常策略当日不产生新信号，并写入审计/告警

### Requirement: 每策略配置

系统 SHALL 使用 global 配置 + 每策略配置。策略特有阈值 MUST NOT 硬编码在共享配置或共享代码中；策略配置 MUST 通过校验，且不得超过全局风险上限（超过时拒绝或按全局上限裁剪并记录）。

#### Scenario: 策略风险超过全局

- **WHEN** 策略配置的单笔风险大于全局上限
- **THEN** 系统必须拒绝启用或裁剪到全局上限，并记录原因

#### Scenario: 缺失策略配置

- **WHEN** 策略没有配置文件且没有可用默认值
- **THEN** 该策略不得启用

### Requirement: 策略契约测试

每个策略 SHALL 通过共享契约测试：元数据、股票池、信号、风险/执行集成、T+1/费用、报告、回测/paper。未通过 MUST NOT 启用。

#### Scenario: 新策略未通过

- **WHEN** 新策略提交注册但契约测试失败
- **THEN** 系统必须保持其 disabled，并输出失败项

#### Scenario: 版本变更

- **WHEN** 策略版本变更
- **THEN** 必须重新跑契约测试与回测/paper 门槛后才可启用

### Requirement: 策略审计与版本

每条信号、订单、持仓、决策、绩效记录 SHALL 携带 `strategy_id` 与策略版本；缺少时 MUST 被拒绝或标记。策略版本变更 MUST 记录变更人、原因、回测结果与审批。

#### Scenario: 订单缺 strategy_id

- **WHEN** 执行服务收到缺少 `strategy_id` 的订单
- **THEN** 必须拒绝并告警

#### Scenario: 版本回滚

- **WHEN** 策略回滚到旧版本
- **THEN** 系统必须恢复该版本的配置/规则快照，并记录回滚
