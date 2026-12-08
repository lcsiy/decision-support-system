# strategy-momentum-swing Specification

## Purpose

定义 A 股短线动量策略族的行为契约。证据显示日频动量只持续约 1–2 天、周/月频转为反转，且 14:30 买入受 T+1 负隔夜影响；因此策略族拆为两个可独立启用的实例：`momentum-daily-v1`（1–2 天）与 `trend-pullback-v1`（3–10 天），并把“退出端先修”作为硬要求。

## Requirements

### Requirement: 策略族与两个实例

策略族 `momentum-swing` SHALL 注册两个独立实例：`momentum-daily-v1`（horizon 1–2 个交易日）与 `trend-pullback-v1`（horizon 3–10 个交易日）。每个实例 MUST 有自己的 `strategy_id`、元数据、风险预算与 sleeve 权重，可独立启用/停用；MUST NOT 在一个实例内混用两种 horizon。

#### Scenario: 只启用日动量

- **WHEN** 只启用 `momentum-daily-v1`
- **THEN** 趋势回踩引擎不得产生信号，账户只按日动量 sleeve 分配资金/风险

#### Scenario: horizon 混用

- **WHEN** 同一实例同时声明 1–2 天与 3–10 天持有
- **THEN** 注册必须被拒绝

### Requirement: 股票池

两个实例 SHALL 使用主板股票池：剔除 ST/*ST、上市不足 6 个月、20 日日均成交额低于 1 亿元、市值处于全市场最低 30%、停牌/复牌不足 5 日、信号日涨停/一字板；财报公告与解禁前后 3 个交易日 MUST NOT 新开仓。若披露日历/解禁数据不可用，策略 MUST 记录 `data_gap`，并至少按实际公告日（ann_date）前后 1 个交易日禁止新开仓；不得声称已执行 ±3 日规则。v2 MUST NOT 纳入 688/301/ETF；这些标的留给独立策略。候选 MUST 经全市场横截面排序后截断，并记录漏斗。

#### Scenario: 涨停/一字板

- **WHEN** 候选信号日涨停或一字板
- **THEN** 不得买入，记录“无法成交/不追涨停”

#### Scenario: 财报/解禁窗口

- **WHEN** 候选处于财报公告或解禁前后 3 个交易日
- **THEN** 不得新开仓

#### Scenario: 披露数据缺口

- **WHEN** 未来披露日历或解禁数据不可用
- **THEN** 必须记录 `data_gap`，至少按实际公告日前后 1 个交易日禁止新开仓，并在报告中标注未执行 ±3 日规则

### Requirement: 战略 regime 与宽度 thrust

策略族 SHALL 使用共享 regime 特征计算 0–100 战略分：指数 >MA60（30）、MA20>MA60（20）、市场宽度 >45%（20）、20 日波动率分位 <80%（15）、涨停家数 >1.5×跌停家数（15）。战略分 <40 MUST NOT 新开仓；40–60 只允许半仓；>60 才允许全仓。策略 MUST 区分“单日宽度”与“breadth thrust”：thrust 定义为 10 日 EMA 宽度从 <0.40 升到 >0.615；单日 96% 宽度 MUST NOT 被当作 thrust 或满仓许可。数据缺失/过期 MUST fail-closed。

#### Scenario: 单日 96% 宽度但无 thrust

- **WHEN** 当日宽度 96%，但 10 日 EMA 宽度未从 <0.40 升到 >0.615
- **THEN** 不得按 thrust 放行满仓；最多按战略分/rebound 规则小仓参与

#### Scenario: 战略分不足

- **WHEN** 战略分 <40
- **THEN** 两个实例均不得新开仓

### Requirement: 日动量引擎（1–2 天）

`momentum-daily-v1` SHALL 只在以下条件入场：候选当日收益位于池内前 10%、成交量 >1.5×20 日均量、收盘位于当日振幅上 30%、非涨停/一字板。入场价 MUST 是 14:30 或次日开盘的可成交价。持仓 MUST 在下一交易日收盘前退出；止损默认 -2% 或 1 ATR（取更近者），目标默认 +2%–3% 或 1.5–2 ATR。由于 T+1，买入当日无法止损，仓位 MUST 按隔夜跳空风险打折，并记录首夜缺口。

#### Scenario: 14:30 买入

- **WHEN** 14:30 产生日动量信号
- **THEN** 允许买入，但当日不得卖出；次日按止损/目标/收盘退出

#### Scenario: 次日跳空

- **WHEN** 次日开盘跳空低于止损
- **THEN** 按开盘可成交价处理并记录滑点，不得假设按止损价成交

### Requirement: 趋势回踩引擎（3–10 天）

`trend-pullback-v1` SHALL 只在 MA20>MA60、价格回踩 MA5/MA10、RSI(6) 处于 30–45 且出现止跌阳线/缩量企稳时入场。止损默认 1.5 ATR 或跌破 swing low（取更近者）；目标为前高或 2R；浮盈达到 +1R 后止损移到保本；之后可用 MA10 跟踪；10 个交易日硬时间止损。MUST NOT 在下跌趋势中买“回踩”，也不得把日动量信号当回踩信号。

#### Scenario: 回踩确认

- **WHEN** MA20>MA60、回踩 MA5/MA10、RSI(6) 30–45、出现止跌阳线
- **THEN** 允许入场，止损放在 swing low/1.5 ATR 下方

#### Scenario: 时间止损

- **WHEN** 持仓 10 个交易日仍未达到 +1R
- **THEN** 必须退出

### Requirement: 仓位与组合约束

策略 SHALL 按固定分数定仓：单笔风险默认 0.5% 账户权益，股数=风险金额÷止损距离；单实例最多 3–5 只，组合 heat 默认 ≤2.5%，单行业 ≤2 只；MUST NOT 使用全凯利、MUST NOT 加仓摊薄亏损。任何订单 MUST 同时满足实例、sleeve、账户级风险上限。

#### Scenario: 组合 heat 超限

- **WHEN** 新仓使组合潜在止损风险超过 2.5%
- **THEN** 必须缩减或拒绝

#### Scenario: 加仓摊薄

- **WHEN** 持仓亏损且产生加仓信号
- **THEN** 必须拒绝

### Requirement: 评估与上线门槛

策略 SHALL 用扣费后净收益评估，并报告 DSR/PBO、t 统计、最大回撤、胜率/盈亏比、MFE/MAE、成本 2 倍压力与基准（中证 1000/沪深 300）。在无真实券商自动下单的参考/模拟运行（`paper`）模式下，允许直接投入每日运行并持久化交易记录按日复盘迭代；真实券商自动实盘（`live`）保持禁用并受样本与成本压力门槛约束。

#### Scenario: 样本不足

- **WHEN** 某实例回测样本少于配置阈值
- **THEN** 报告必须标注“不显著”，禁止启用真实券商自动实盘

#### Scenario: 成本压力

- **WHEN** 往返成本翻倍后策略期望转负
- **THEN** 报告必须标示风险，禁止启用真实券商自动实盘
