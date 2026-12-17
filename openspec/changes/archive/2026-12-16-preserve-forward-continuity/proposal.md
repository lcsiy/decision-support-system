## Why
独立行情维护连续打断 14:30 的事前登记，旧持仓被误判为策略交接。频繁维护会使未改变交易行为的组合无法完成连续六十日观察，影响前向验证和历史对照。

## What Changes
保留软件审计身份，组合和策略分别连续验证。以原始事前登记、历史差异与逐日行为核实历史关系，报告换版原因。保持日常命令和交易决策不变。

## Capabilities
### Modified Capabilities
- performance-measurement 组合与策略分别验证
- local-development 逐日行为核对

## Impact
影响绩效读取、验证产物、日报与周报。旧账本只读，禁止补造登记。无并行交易。
