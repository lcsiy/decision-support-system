## Why

十万元短线组合、分钟仓与历史回放已经上线，主规范仍有旧口径。需要把可复现的业务约束和本地质量检查纳入每次开发。

## What Changes

- 同步模拟成交、停用策略、风险预算、回放与归因规则，补充短线轮动和分钟数据契约。
- 为 223bed0 到 d1ebaac 做隔离审查，修复可复现的异常处理与校验问题。
- 增加项目级代理规则、离线提交检查和默认关闭自动审查的 CodeRabbit 配置。

## Capabilities

### New Capabilities
- short-term-rotation
- minute-market-data
- local-development

### Modified Capabilities
- strategy-platform
- portfolio-allocation
- risk-management
- trade-execution
- data-quality
- backtest-validation
- performance-measurement

## Impact

影响研发流程、回放汇总和异常数据处理。保持选股参数、交易时点、数据库布局与日常模拟账户不变。
