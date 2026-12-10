## MODIFIED Requirements

### Requirement: 上线门槛

系统 SHALL 定义明确的上线门槛，至少包括：最低交易样本量、扣费后正期望、最大回撤上限、风险调整收益下限、统计显著性（如 t 统计/置信区间）、DSR、PBO、2 倍成本压力与纸面交易时长。未达到门槛 MUST NOT 投入实盘资金。

#### Scenario: 样本不足

- **WHEN** 回测样本量低于配置门槛
- **THEN** 系统必须判定“不足以支持上线”，不得用小样本高收益作为依据

#### Scenario: 扣费后负期望

- **WHEN** 回测扣费后期望为负
- **THEN** 系统必须拒绝上线，并输出失败原因与建议（停止、改策略或继续研究）

#### Scenario: 多重试验与成本压力

- **WHEN** 某策略在多次参数试验后 DSR < 0.95、PBO > 0.5，或 2 倍成本压力后期望转负
- **THEN** 系统必须拒绝上线，并在报告中列出全部试验，不得只报最优参数

## ADDED Requirements

### Requirement: 策略重设计实验登记

系统 SHALL 为策略重设计建立 TrialRegistry，记录每次试验的配置、训练期指标、测试期指标、DSR、PBO、MFE/MAE 与结论。报告 MUST 包含全部试验和 family-wise 校正结果，MUST NOT 只报告最优参数。

#### Scenario: 只报最优参数

- **WHEN** 报告仅包含表现最好的参数组合
- **THEN** 必须判定报告无效，拒绝进入 paper/live

### Requirement: 分年度 walk-forward 与 MFE/MAE

策略回测 SHALL 报告分年度与合并结果，并至少使用 3 年训练 + 1 年 walk-forward；每笔交易 MUST 记录最大有利变动（MFE）与最大不利变动（MAE）。测试期未过门槛时 MUST 停止，不得用训练期指标替代。

#### Scenario: 训练期好、测试期差

- **WHEN** 训练期正期望但 walk-forward 测试期负期望或不显著
- **THEN** 必须判定不通过，保持旧路径

#### Scenario: 缺少 MFE/MAE

- **WHEN** 回测报告缺少 MFE/MAE
- **THEN** 报告不完整，不得作为上线依据
