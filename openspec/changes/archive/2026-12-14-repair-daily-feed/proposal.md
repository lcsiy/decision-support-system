## Why

标准线接口额度耗尽时仍全天发请求，收盘行情尚未发布时同步告警，首日绩效提示被误判为偏差。需要保证批量快照持续可用，区分行情故障和验证提示，避免无效请求。

## What Changes

- 移除受限分钟线接口，仅验收批量快照，保留有时点约束的快照区间量额。
- 收盘数据完整后再入库，支持独立重试。区分绩效提示和实际偏差。
- 不重放交易，不改策略、交易时点、风险或资金。

## Capabilities

### Modified Capabilities

- minute-market-data
- data-quality
- performance-measurement

## Impact

涉及采集、运维和报告。继续使用原数据库，不以快照伪造标准线。
