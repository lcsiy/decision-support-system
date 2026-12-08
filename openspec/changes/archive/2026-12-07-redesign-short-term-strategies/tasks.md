# Tasks

> 约束：不切换 cron、不改 `TRADING_MODE`、不启用 paper/live、不写生产账本；v2 只通过 manifest 显式启用。
> 所有回测只读本地批量仓（2022–2025 已预计算）。

## 1. 基线与保护

- [x] 1.1 为 v1 三个策略记录基线快照（单测：v1 信号/指标与当前报告一致），并确认 v1 默认 disabled。
- [x] 1.2 在 `StrategyManifest` 中加入 v2 的 `strategy_id/version/enabled` 配置；单测 v1/v2 并存时 manifest 校验通过且默认不启用。
- [x] 1.3 确保 `TRADING_MODE=off` 下平台入口只产出信号/报告，不提交订单；单测 `off/shadow` executions 为空。

## 2. 成本感知与换手控制（共享）

- [x] 2.1 实现 `expected_edge_pct` 与 `round_trip_cost_pct` 计算（FeeModel + 配置滑点）；单测成本覆盖/不覆盖两个边界。
- [x] 2.2 实现 `edge_cost_ratio >= 2` 的硬过滤与信号证据字段；单测低 ratio 信号被拒绝并记录原因。
- [x] 2.3 实现每策略每日最多 3 个候选与同标的 5 日冷却；单测 10 个候选只出 3 个、冷却期内不重复。
- [x] 2.4 把冷却/排序逻辑放入策略共享组件，回测与实盘共用；单测两路径输出一致。

## 3. momentum-daily-v2

- [x] 3.1 实现 `momentum-daily-v2` 元数据（id/version/horizon/sleeve/regime policy）；单测 manifest/注册表通过。
- [x] 3.2 实现 v2 入场：池内前 10%、量比>1.5、收盘上 30%、成本过滤、每日/冷却限制；单测边界与拒绝原因。
- [x] 3.3 实现退出：首日不止损、次日收盘前退出、-2%/1 ATR 止损、+2–3%/1.5–2 ATR 目标、隔夜跳空折算仓位；单测 T+1/跳空。
- [x] 3.4 跑 2022–2024 训练 + 2025 walk-forward 回测，报告笔数/期望/回撤/t/DSR/PBO/2 倍成本/MFE-MAE；未过门槛则记录停止。

## 4. trend-pullback-v2

- [x] 4.1 实现 `trend-pullback-v2` 元数据与 universe；单测 manifest/注册表通过。
- [x] 4.2 实现增强入场：MA20>MA60、回踩 MA5/10、RSI6 30–45、止跌阳线、量能≤1.2、相对强度、regime 非 crisis；单测通过/拒绝。
- [x] 4.3 实现退出：swing low/1.5 ATR、2R/前高、+1R 保本、MA10 跟踪、10 日时间止损；单测各触发条件。
- [x] 4.4 跑 2022–2024 + 2025 回测并报告全部门槛指标；若回撤/t 不达标记录停止。

## 5. oversold-reversal-v2

- [x] 5.1 实现 `oversold-reversal-v2` 元数据/独立 sleeve/universe；单测 manifest/隔离。
- [x] 5.2 实现 setup（RSI2/BIAS/布林 + 恐慌 + capitulation）与次日确认；单测未确认不买、crisis/跌停链不买。
- [x] 5.3 实现出场（MA5/MA10、RSI2、信号低点/-1.5 ATR/硬 -5%、3–5 日时间止损、+1R 保本、不追踪）；单测。
- [x] 5.4 跑 2022–2024 + 2025 回测，报告与 momentum 的相关性、payoff、DSR/PBO/2 倍成本/MFE-MAE；未达门槛记录停止。

## 6. 实验登记与回测报告

- [x] 6.1 实现 v2 参数试验的 TrialRegistry 记录（配置/训练/测试/DSR/PBO/MFE-MAE/结论）；单测计数与全量报告。
- [x] 6.2 回测脚本支持 v2 strategy_id、分年度 + 合并、2 倍成本、MFE/MAE 输出；单测报告字段完整。
- [x] 6.3 实现 family-wise 校正报告，验证不只报最优参数；单测多试验输出。
- [x] 6.4 固定参数冻结：回测通过后写 config hash/manifest；单测变更检测为 drift。

## 7. Shadow 与晋升闸门

- [x] 7.1 用 v2 策略对 2026 legacy 快照跑 shadow（≥20 日），输出买入/卖出一致率与差异解释；报告落盘。
- [x] 7.2 实现晋升闸门：回测+shadow 未过门槛时禁止 paper/live/cron 切换；单测 gate 返回拒绝。
- [x] 7.3 若全部通过，输出 paper 启动清单；本变更不执行 paper/live，只交付清单与 rollback 步骤。

## 8. 文档与决策

- [x] 8.1 更新回测总结/策略复核文档，明确每个 v2 的结论（停止/继续研究/可 paper）。
- [x] 8.2 更新运维手册中的 v2 命令与回滚方式；验证命令可执行、链接有效。
- [x] 8.3 输出最终决策记录：是否达到 live 门槛、是否保持旧路径；未达标必须写明停止原因。
