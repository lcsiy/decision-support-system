# CodeRabbit CLI 首次托管审查

2026-12-14，使用已登录的 CLI 0.9.9，在临时 Git 仓库执行 `coderabbit review --agent --uncommitted --base main --fresh -c .coderabbit.yaml`。首次沙箱内 WebSocket 连接失败，获准联网后执行成功。未启用额外付费额度。

服务端返回 review_completed，退出码 0，共 16 个文件，0 条发现。涉及上一轮 P0 的六个 dss 模块、两个脚本、五个测试文件、pyproject.toml、提交钩子与审查配置。未送审交易数据、账户文件与报告。结果只覆盖发起请求时的版本，不能证明代码没有缺陷。

本轮新增的 review_changes.py 在请求发起后编写。其预览、范围限制、隔离、显式发送与错误退出通过本地测试（替身模拟 CLI），未重复消耗托管审查额度。
