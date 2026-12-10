## Why

DSS 短线系统已运行 4 个月、27 笔实盘记录（去重 26 笔）：胜率 30.8%、平均每笔 -1.99%、盈亏比 0.74，评分与收益相关 -0.08；买入后平均最高浮盈仅 +1.56%，最终平均 -2.14%，平均每笔从峰值回吐 3.71pp。继续在现有结构上迭代码，只会放大负期望。

根因不是“模型不够聪明”，而是六个结构性缺陷叠加：硬止损缺失且 LLM 可否决、盘中评分/风控使用 T-1 日线而成交用实时价、买入端 LLM 拿不到 OHLCV、选股池按接口顺序截断前 100 只、没有仓位与大盘闸门、记账/绩效口径失真。本 change 的目标是把系统从“决策建议 + JSON 记账原型”演进为**规则优先、可审计、可回测、可实盘**的交易系统；不承诺盈利，只承诺让“是否有 edge”这个问题可以被真实、干净地验证。

## What Changes

- **BREAKING** 止损、移动止盈、时间止损从“参考值 + LLM 可否决”改为代码硬执行；LLM 只能记录理由，不能改变卖不卖。LLM 异常时执行量化退出，而不是回退 HOLD。
- **BREAKING** 盘中决策统一时间戳：趋势/动量/量能/风险评分、风控、LLM 上下文、成交价必须来自同一时点。盘中合成“截至 14:30 的今日 bar”，T-1 日线显式标注，禁止再把昨日收盘写成“当日收盘”。
- **BREAKING** 买入端 LLM 必须拿到真实 OHLCV、当前价、当日涨跌幅、量比与止损价；无数据时禁止输出 BUY。LLM 从“最终决策者”降为“风险标注与解释者”，买卖方向由规则引擎决定。
- **BREAKING** 选股改为全市场横截面排序后截断：排除 301/688/8、ST、上市不足 1 年、停牌/无量；流动性检查 fail-closed；记录每一层候选漏斗（通过/排除数量与原因），不再用接口前 100 只。
- 新增市场 regime 门控：指数趋势、市场宽度、波动状态不满足时禁止新开仓；弱市只减不加，现金是合法仓位。
- 新增仓位与组合风控：单笔风险预算、单票/总仓位/行业集中度上限、相关性约束、连续亏损降档、账户级 kill switch。
- 数据层：日线复权、point-in-time 口径、交易日历校验、节假日/停牌/涨跌停/20% 板块规则、分钟数据覆盖当前持仓。
- 记录层：引入 `position_id` 与幂等键；决策价、委托价、成交价、费用、滑点分离；持仓天数按交易日历；已实现/未实现盈亏分开。
- 绩效层：以资金曲线、基准、最大回撤、扣费后期望/盈亏比/Sharpe 为唯一口径；废除“逐笔百分比相加”和“窗口内最高价”作为绩效指标。
- 验证层：回测 + 纸面交易 + 分阶段上线门槛；没有样本外正期望证据，不投真钱。
- 旧“热榜尾盘”链路与未校准的高开概率隔离为独立研究模块，不得再进入实盘买入门槛。

## Capabilities

### New Capabilities

- `market-regime`: 市场环境评估、regime 分类（趋势/震荡/弱势/危机）、现金与总仓位闸门。
- `stock-selection`: 全市场股票池、过滤规则、因子评分、横截面排序、候选漏斗记录。
- `risk-management`: 硬止损、移动止盈、时间止损、仓位预算、单票/总仓位/行业/相关性限制、kill switch。
- `trade-execution`: 决策与成交分离、T+1、涨跌停/停牌、费用/滑点、订单与成交记录、可成交性校验。
- `data-quality`: 复权、point-in-time、交易日历、数据源新鲜度、缺失/异常/fail-closed、分钟数据覆盖。
- `performance-measurement`: 资金曲线、基准对比、最大回撤、归因、已实现/未实现、成本核算。
- `decision-governance`: 规则引擎与 LLM 的职责边界、结构化证据契约、fail-safe 方向、审计链。
- `backtest-validation`: 回测/纸面交易框架、样本外验证、上线与下线门槛、参数冻结。

### Modified Capabilities

- 无（当前 OpenSpec 根下尚无既有 specs；本 change 建立第一批能力规范）。

## Impact

- **代码**：`dss/interface_layer/swing_orchestrator.py`、`dss/decision_core/swing_screener.py`、`swing_pool.py`、`swing_plan.py`、`dss/analysis_engine/swing_*.py`、`dss/data_layer/*`、`dss/llm_analyst/*`、`dss/optimization_engine/*`、`dss/interface_layer/swing_report.py`、`dss/config.py`、`dss/swing_cli.py`、`tests/`。
- **数据**：`data/swing/swing_pool.json` 需要迁移到带 `position_id`/成交记录的新 schema；`data/swing/daily/*.json` 增加价格时点与候选漏斗字段；旧 `data/feedback/*` 标记为隔离/弃用。
- **接口**：Tushare 日线/实时/分钟接口的复权与时点参数；LLM 调用从决策路径改为可选标注路径；14:30 cron payload 需要配合新入口。
- **系统**：分钟采集器、日报、异常告警、监控与回滚流程。
- **非目标**：不承诺收益；不改变兆易等长线仓的独立决策；不做日内高频/杠杆；不在本 change 中直接动实盘资金。
