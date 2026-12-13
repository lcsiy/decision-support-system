## MODIFIED Requirements

### Requirement: 注册表与失败隔离

系统 SHALL 支持策略注册、启用、停用、版本管理。停用的策略 MUST NOT 产生新开仓信号。保留原策略供存量持仓复核，执行仍受共享风控约束；单个策略异常 MUST NOT 中止其他策略或全局风控；异常 MUST 记录 `strategy_id` 与原因。

#### Scenario: 停用策略

- **WHEN** 某策略被停用
- **THEN** 不调用其信号生成方法。已有持仓按原 strategy_id 复核，复核失败时禁止新增仓位并记录原因

#### Scenario: 单策略异常

- **WHEN** 一个策略在信号生成时抛异常
- **THEN** 其他策略继续运行，异常策略当日不产生新信号，并写入审计/告警
