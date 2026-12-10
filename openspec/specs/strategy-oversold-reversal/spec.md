# strategy-oversold-reversal Specification

## Purpose

定义超跌抄底短线策略 v1 的行为契约：用超跌 + 恐慌宽度 + 放量 capitulation 作为 setup，次日确认才入场；它与动量策略逻辑相反，但共享数据/执行/风控/账本，作为第二个策略插件验证平台多策略能力。

## Requirements

### Requirement: 策略元数据与 horizon

策略 SHALL 声明：`strategy_id`、horizon=1–5 个交易日、最大持仓数默认 3、单笔风险默认 0.5%、独立 sleeve 与评估基准。该策略 MUST NOT 与动量策略共用同一 sleeve 风险预算；持仓超过 5 个交易日未反弹 MUST 时间止损，不得转为中长线。

#### Scenario: 独立 sleeve

- **WHEN** 超跌策略与动量策略同时运行
- **THEN** 两者必须有独立 sleeve、独立风险预算与独立绩效

#### Scenario: 超过 horizon

- **WHEN** 持仓超过 5 个交易日仍未反弹
- **THEN** 必须时间止损

### Requirement: 超跌 setup（不是 trigger）

策略 SHALL 在多数条件满足时产生候选 setup：RSI(2) <10，或 BIAS(20) 低于 -2 个标准差，或收盘跌破布林下轨；同时出现恐慌宽度（收盘价高于 MA20 的股票占比 <20%，或跌停家数 >2×20 日均值）；并出现 capitulation（成交量 >1.5×20 日均量）。Setup 只是观察，不得直接买入；MUST NOT 在下跌中继的第一根大阴线入场。

#### Scenario: 恐慌但未止跌

- **WHEN** 超跌指标满足，但次日仍放量下跌/未收复前低
- **THEN** 不得入场，继续观察

#### Scenario: 跌停链

- **WHEN** 市场出现连续跌停/系统性去杠杆
- **THEN** 禁止抄底，记录“跌停链不可交易”

### Requirement: 次日确认入场

策略 SHALL 只在次日确认后入场：RSI(2) 回升、收盘 > 前一日高点、反包阳线、或长下影+缩量止跌；大盘 breadth thrust 或止跌确认更好。入场价 MUST 是确认日收盘或次日开盘的可成交价；MUST 避免跌停、停牌、无量、涨停开盘。单日最多 1–3 只，且同日多个信号视为一个风险单元。

#### Scenario: 确认入场

- **WHEN** 超跌 setup 后次日出现反包/收复前高/缩量止跌
- **THEN** 允许小仓入场，止损放在信号日低点或 -1.5 ATR

#### Scenario: 未确认

- **WHEN** 次日继续下跌或无法成交
- **THEN** 不得入场，顺延观察

### Requirement: 出场

策略 SHALL 执行：目标 MA5/MA10 或 RSI(2) >60–70；+1R 减半，剩余 +1.5–2R；止损为信号日低点或 -1.5 ATR，硬止损 -5%；3–5 个交易日时间止损；+1R 后保本。均值回归策略 MUST NOT 使用追踪止损（容易被正常波动扫出）。

#### Scenario: 反弹止盈

- **WHEN** 反弹达到 MA5/MA10 或 RSI(2)>60–70
- **THEN** 必须至少减仓/止盈，不得把短线反弹当趋势持有

#### Scenario: 继续下跌

- **WHEN** 价格跌破信号日低点/硬止损
- **THEN** 必须退出，不得加仓摊薄

### Requirement: Regime policy

策略 SHALL 优先在“上升趋势中的急跌”入场：指数 >MA120/MA250、回撤 <10%、波动率 <90 分位；指数 <MA60 且下行时只允许 1/4 战术仓，且必须有 breadth thrust/止跌确认。`crisis` 或系统性去杠杆/跌停链 MUST NOT 开仓；该策略的 regime policy 与动量策略独立，但受账户级 kill switch 与相关性约束。

#### Scenario: 危机状态

- **WHEN** regime=crisis 或数据缺失
- **THEN** 禁止新开仓

#### Scenario: 弱势中的战术仓

- **WHEN** 指数 <MA60 且下行，但出现 breadth thrust + 止跌确认
- **THEN** 只允许正常仓位的 1/4，且独立止损

### Requirement: 仓位与组合约束

策略 SHALL 按固定分数定仓：单笔风险默认 0.5%，最多 3 只；同日多信号合计风险 ≤1.5%；分 1/3 建仓，确认后才加；MUST NOT 摊低成本。与动量策略同票/高相关时 MUST 在组合层合并集中度/风险。

#### Scenario: 同日多信号

- **WHEN** 同日出现 3 个超跌信号
- **THEN** 合计风险不得超过 1.5%，并视为一个风险单元

#### Scenario: 与动量同票

- **WHEN** 两个策略同时持有同一股票
- **THEN** 账户集中度按合计市值计算

### Requirement: 评估与上线门槛

策略 SHALL 用扣费后净收益评估，报告 DSR/PBO、最大回撤、与动量策略的相关性、成本 2 倍压力与 MFE/MAE。在无真实券商自动下单的参考/模拟运行（`paper`）模式下，允许直接投入每日运行并持久化记录供复盘迭代；真实券商自动实盘（`live`）在组合回撤或样本未达标时 MUST NOT 启用。

#### Scenario: 组合回撤超限

- **WHEN** 真实券商自动实盘评估中与动量策略组合最大回撤超过阈值
- **THEN** 不得启用真实券商自动实盘，需调整权重/相关性约束

#### Scenario: 样本不足

- **WHEN** 回测样本少于配置阈值
- **THEN** 标注不显著，禁止启用真实券商自动实盘
