## Why

项目已授权使用 CodeRabbit 托管审查。原流程只做本地检查，无法获取独立审查意见。需要明确托管审查触发时机、文件范围和异常处置，保护交易账户与本地数据。

## What Changes

在开发流程中加入隔离的 CLI 审查步骤。保留离线提交钩子和对外发送范围限制。

## Capabilities

### Modified Capabilities
- local-development

## Impact

影响开发代理和审查工具，不涉及日常交易、采集或策略。
