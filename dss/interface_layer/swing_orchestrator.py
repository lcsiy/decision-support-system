"""
短线交易主编排器 v10 — 依赖注入 → 市场评估 → 池审查 → 选股 → LLM尽调 → 记录 → 报告

v10 增强:
- Top10 候选股经量化打分后，由 LLM 进行二次尽调
- 卖出信号触发后，由 LLM 进行二次确认（可否决）
- 记录 LLM 分析过程数据

核心入口: SwingOrchestrator.run_daily()
"""

import sys
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Any, Optional
from typing import List, Dict, Any, Optional
import pandas as pd

from dss.config import Config
from dss.controls.trading_guard import TradingGuard
from dss.data_layer.tushare_client import TushareClient
from dss.analysis_engine.swing_trend import SwingTrendAnalyzer
from dss.analysis_engine.swing_momentum import SwingMomentumAnalyzer
from dss.analysis_engine.swing_volume import SwingVolumeAnalyzer
from dss.analysis_engine.swing_risk import SwingRiskAnalyzer
from dss.analysis_engine.swing_composite import SwingCompositeScorer
from dss.analysis_engine.swing_types import CompositeResult
from dss.analysis_engine.cross_section import (
    normalize_scores,
    rank_candidates,
    select_buy_candidates,
)
from dss.analysis_engine.market_regime import (
    MarketRegimeClassifier,
    RegimeInputs,
    breadth_from_quotes,
    new_position_gate,
)
from dss.data_layer.trading_calendar import load_calendar
from dss.data_layer.session_guard import is_trading_session
from dss.risk_management import (
    PositionSizer,
    PositionSnapshot,
    RiskStateMachine,
    SizeRequest,
    SizingConfig,
    finalize_sell_decision,
)
from dss.decision_core.swing_screener import SwingScreener
from dss.decision_core.swing_pool import SwingPool, SwingSellSignal, PoolEntry, SellDecision
from dss.optimization_engine.swing_recorder import SwingRecorder
from dss.interface_layer.swing_report import SwingReportFormatter
from dss.llm_analyst.buy_side import analyze_batch_buy
from dss.llm_analyst.sell_side import review_sell_signal as review_sell_multi_agent
from dss.data_layer.tushare_vendor import get_tushare_news, _to_ts_code


class SwingOrchestrator:
    """
    短线交易主编排器。

    通过构造函数注入所有依赖，run_daily() 执行完整的日度工作流。
    """

    def __init__(
        self,
        config: Config,
        tushare: TushareClient,
        screener: SwingScreener,
        trend_analyzer: SwingTrendAnalyzer,
        momentum_analyzer: SwingMomentumAnalyzer,
        volume_analyzer: SwingVolumeAnalyzer,
        risk_analyzer: SwingRiskAnalyzer,
        composite_scorer: SwingCompositeScorer,
        pool: SwingPool,
        sell_signal: SwingSellSignal,
        recorder: SwingRecorder,
        formatter: SwingReportFormatter,
    ):
        self.config = config
        self.tushare = tushare
        self.screener = screener
        self.trend_analyzer = trend_analyzer
        self.momentum_analyzer = momentum_analyzer
        self.volume_analyzer = volume_analyzer
        self.risk_analyzer = risk_analyzer
        self.composite_scorer = composite_scorer
        self.pool = pool
        self.sell_signal = sell_signal
        self.recorder = recorder
        self.formatter = formatter
        self.risk_state = RiskStateMachine()

    def run_daily(self, trade_date: str = None, dry_run: bool = False) -> Dict[str, Any]:
        """
        执行每日短线交易流程。

        流程:
        1. 评估市场环境
        2. 审查追踪池（卖出判定）
        3. 选股补仓（如果池 < 3）
        4. 更新池状态
        5. 记录数据
        6. 输出报告

        Args:
            trade_date: 交易日期 YYYYMMDD，默认今天
            dry_run: True 时不实际修改池状态

        Returns:
            完整结果字典
        """
        if trade_date is None:
            trade_date = datetime.now().strftime('%Y%m%d')

        # 安全闸门：默认 TRADING_MODE=off，只出报告，不写池/不下单。
        try:
            guard = TradingGuard()
        except ValueError as exc:
            print(f"⚠️ 交易模式配置错误，按 off 处理: {exc}")
            guard = TradingGuard(mode="off")
        if not dry_run and not guard.allow_orders():
            print(
                f"🔒 交易模式={guard.mode} / kill_switch={guard.kill_switch_active()} "
                f"→ 强制 dry-run（只出报告，不写池、不下单）"
            )
            dry_run = True

        # 真实/模拟模式只允许在交易时段运行；周末/盘后一律 dry-run
        if guard.mode in ("paper", "live") and trade_date == datetime.now().strftime("%Y%m%d"):
            ok, reason = is_trading_session(datetime.now())
            if not ok:
                print(f"🔒 非交易时段（{reason}）→ 强制 dry-run")
                dry_run = True

        print(f"\n{'=' * 60}")
        print(f"  短线交易决策分析 — {trade_date}")
        print(f"{'=' * 60}")

        # 1. 市场环境评估
        market_env = self._assess_market()
        src_label = market_env.get('data_source', 'daily')
        used_date = market_env.get('used_trade_date', '')
        tag = f"[实时 {used_date}]" if src_label == 'realtime' else f"[日线 {used_date}]"
        print(f"📊 市场评分: {market_env['market_score']:.0f} ({market_env['sentiment']}) {tag}")

        # 2. 审查追踪池
        pool_review = self._review_pool(trade_date, market_env, dry_run)

        # 3. 选股补仓（v10.2: 只有 LLM 判定 BUY 的才入池）
        slots = self.pool.get_available_slots()
        active_count = len(self.pool.get_active_pool())
        regime_max_positions = int(market_env.get('regime_max_positions', 3) or 3)
        slots = min(slots, max(0, regime_max_positions - active_count))
        new_picks = []
        self._last_funnel = {"skipped": "pool_full"} if slots <= 0 else {}
        if slots > 0 and not market_env.get('allow_new_positions', False):
            reasons = market_env.get('gate_reasons', [])
            print(f"🚫 市场闸门禁止新开仓: {reasons}")
            self._last_funnel = {"skipped": "market_gate", "reasons": reasons}
        elif slots > 0:
            print(f"\n🔍 需要补仓 {slots} 只...")
            new_picks = self._find_new_picks(slots, trade_date, market_env)
            if not new_picks:
                print(f"   (无 BUY 判定候选，{slots} 个空位暂不填补)")
        else:
            print("✅ 追踪池已满/达到 regime 持仓上限，跳过选股")

        # 4. 更新池状态（非 dry-run）— 只入 BUY 判定的股票
        if not dry_run:
            for pick in new_picks:
                self.pool.add_to_pool(
                    ts_code=pick['ts_code'],
                    name=pick.get('name', ''),
                    buy_date=trade_date,
                    buy_price=pick['entry_price'],
                    composite_score=pick.get('composite_score', 0),
                    factors=pick.get('factors', {}),
                )

        # 5. 记录数据 (v10: 含 LLM 分析详情)
        pool_after = [e.ts_code for e in self.pool.get_active_pool()]
        if not dry_run:
            llm_sell_reviews = [
                {"ts_code": s.get("ts_code"), "reason": s.get("reason"),
                 "llm_review": s.get("llm_review", {})}
                for s in pool_review.get('sell_decisions', []) if s.get('llm_review')
            ]
            # 记录所有 LLM 分析过的候选股判定（含非 BUY），便于后续审查
            llm_buy_analyses = [
                {"ts_code": c.get("ts_code"),
                 "llm_verdict": c.get("llm_verdict"),
                 "llm_confidence": c.get("llm_confidence"),
                 "llm_reasoning": (c.get("llm_reasoning") or "")[:200]}
                for c in getattr(self, '_last_llm_analyzed', [])
            ]
            self.recorder.record_daily_analysis(
                trade_date=trade_date,
                market_env=market_env,
                pool_review=pool_review,
                new_picks=new_picks,
                pool_after=pool_after,
                llm_sell_reviews=llm_sell_reviews or None,
                llm_buy_analyses=llm_buy_analyses or None,
                funnel=getattr(self, "_last_funnel", None),
            )

        # 6. 汇总结果
        stats = self.pool.get_summary_stats()
        results = {
            'date': trade_date,
            'market_env': market_env,
            'pool_review': pool_review,
            'new_picks': new_picks,
            'pool_after': pool_after,
            'stats': stats,
            'dry_run': dry_run,
            'trading_guard': guard.snapshot(),
        }

        # 输出报告
        report = self.formatter.format_daily_report(results)
        print(report)

        return results

    # ------------------------------------------------------------------
    # 私有方法
    # ------------------------------------------------------------------

    @staticmethod
    def _is_trading_hours() -> bool:
        """判断当前是否在 A 股交易时段 (9:30-11:30, 13:00-15:00)。"""
        from datetime import datetime
        now = datetime.now()
        if now.weekday() >= 5:  # 周末
            return False
        t = now.hour * 60 + now.minute
        return (9*60+30 <= t <= 11*60+30) or (13*60 <= t <= 15*60)

    def _assess_market(self) -> Dict[str, Any]:
        """评估市场环境 — 盘中实时指数优先，非盘时/失败回退日线。

        返回字段（下游零破坏，只增不改）:
            data_source: 'realtime' | 'daily' — 当日数据来源
            is_intraday: bool — 是否盘中
            used_trade_date: str — 实际采用的行情日期 YYYYMMDD
        """
        try:
            # 盘中 → 优先实时指数（get_realtime_quotes 同通道，已验证可用）
            if self._is_trading_hours():
                sh_price, sh_chg = self.tushare.get_intraday_index_change('sh000001')
                if sh_price is not None and sh_chg is not None:
                    res = self._score_market(
                        sh_close=sh_price,
                        sh_change=sh_chg,
                        used_date=datetime.now().strftime('%Y%m%d'),
                        data_source='realtime',
                    )
                    if res:
                        return res

            # 非盘中 / 实时失败 → 回退日线（原逻辑）
            idx_df = self.tushare.index_daily(
                ts_code='000001.SH',
                start_date=self.tushare.days_ago_str(60),
                end_date=self.tushare.today_str(),
            )
            if idx_df is not None and not idx_df.empty:
                idx_df = idx_df.sort_values('trade_date')
                used_date = str(idx_df['trade_date'].iloc[-1])
                close = idx_df['close'].values
                sh_close = float(close[-1])
                sh_change = 0.0
                if 'pct_chg' in idx_df.columns:
                    sh_change = float(idx_df['pct_chg'].iloc[-1])
                elif len(close) >= 2:
                    sh_change = (close[-1] - close[-2]) / close[-2] * 100
                res = self._score_market(
                    sh_close=sh_close,
                    sh_change=sh_change,
                    used_date=used_date,
                    data_source='daily',
                )
                if res:
                    return res
        except Exception as e:
            print(f"⚠️ 市场评估失败: {e}")

        return {'sh_close': 0, 'sh_ma20': 0, 'sh_change_pct': 0,
                'sentiment': 'unknown', 'market_score': 50.0,
                'turnaround': {'active': False},
                'data_source': 'daily', 'is_intraday': False, 'used_trade_date': ''}

    def _score_market(self, sh_close: float, sh_change: float,
                      used_date: str, data_source: str) -> Optional[Dict[str, Any]]:
        """由 (现价/涨跌幅, MA20 日线基准) 计算市场评分与情绪。

        MA20 始终用日线回看计算（基准不随盘中跳动），仅现价与涨跌幅可来自实时。
        """
        try:
            idx_df = self.tushare.index_daily(
                ts_code='000001.SH',
                start_date=self.tushare.days_ago_str(180),
                end_date=self.tushare.today_str(),
            )
            if idx_df is None or idx_df.empty:
                return None
            idx_df = idx_df.sort_values('trade_date')
            close_series = pd.to_numeric(idx_df['close'], errors='coerce')
            ma20_series = close_series.rolling(20).mean()
            ma60_series = close_series.rolling(60).mean()
            ma20_raw = float(ma20_series.iloc[-1]) if len(ma20_series) else float('nan')
            ma60_raw = float(ma60_series.iloc[-1]) if len(ma60_series) else float('nan')
            ma20 = ma20_raw if pd.notna(ma20_raw) else sh_close

            price_vs_ma = (sh_close - ma20) / ma20 * 100
            market_score = 50 + min(price_vs_ma * 5, 50)

            # regime 输入：MA20 斜率、日波动率、全市场宽度（T-1）
            slope = float('nan')
            if len(ma20_series) >= 6 and pd.notna(ma20_series.iloc[-6]) and ma20_series.iloc[-6] > 0:
                slope = (ma20_series.iloc[-1] / ma20_series.iloc[-6] - 1) * 100
            if 'pct_chg' in idx_df.columns:
                vol_series = pd.to_numeric(idx_df['pct_chg'], errors='coerce')
            else:
                vol_series = close_series.pct_change() * 100
            volatility = float(vol_series.tail(20).std()) if len(vol_series.dropna()) >= 10 else float('nan')

            # 宽度必须用当日实时全市场报价；非实时/抓取失败一律 fail-closed，不回退 T-1
            if data_source == 'realtime' and self._is_trading_hours():
                breadth_info = self._realtime_breadth(used_date)
            else:
                breadth_info = {
                    "up_ratio": None,
                    "coverage": 0,
                    "source": f"unavailable_{data_source}",
                    "error": "非实时路径不使用宽度",
                }
            breadth = breadth_info.get("up_ratio")
            breadth_date = used_date if breadth is not None else ""

            regime_result = MarketRegimeClassifier().classify(RegimeInputs(
                index_close=sh_close,
                ma20=ma20_raw,
                ma60=ma60_raw,
                ma20_slope_pct=slope,
                breadth_up_ratio=breadth,
                volatility_pct=volatility,
                index_change_pct=sh_change,
                as_of=used_date,
                data_source=data_source,
            ))

            if price_vs_ma > 3:
                base_sentiment = 'bullish'
            elif price_vs_ma > 1:
                base_sentiment = 'slightly_bullish'
            elif price_vs_ma > -1:
                base_sentiment = 'neutral'
            elif price_vs_ma > -3:
                base_sentiment = 'slightly_bearish'
            else:
                base_sentiment = 'bearish'

            # 转向信号检测（用日线收盘序列 + 当日涨跌）
            turnaround = self._detect_turnaround(
                idx_df, idx_df['close'].values, sh_change, price_vs_ma)

            sentiment = base_sentiment
            adjusted_score = market_score
            if turnaround['active']:
                if base_sentiment in ('bearish', 'slightly_bearish'):
                    sentiment = 'slightly_bearish' if base_sentiment == 'bearish' else 'neutral'
                adjusted_score = min(100, market_score + turnaround['score_boost'])

            gate_ok, gate_reasons = new_position_gate(
                regime_result, adjusted_score, self.config.MARKET_MIN_SCORE,
            )
            return {
                'sh_close': sh_close,
                'sh_ma20': round(ma20, 2),
                'sh_ma60': round(ma60_raw, 2) if pd.notna(ma60_raw) else None,
                'sh_change_pct': round(sh_change, 2),
                'sentiment': sentiment,
                'market_score': round(adjusted_score, 1),
                'base_sentiment': base_sentiment,
                'turnaround': turnaround,
                'data_source': data_source,
                'is_intraday': data_source == 'realtime',
                'used_trade_date': used_date,
                'regime': regime_result.regime,
                'regime_allow_new': regime_result.allow_new,
                'regime_max_gross_exposure': regime_result.max_gross_exposure,
                'regime_max_positions': regime_result.max_positions,
                'regime_stop_tightening': regime_result.stop_tightening,
                'regime_reasons': regime_result.reasons,
                'regime_data_complete': regime_result.data_complete,
                'breadth_up_ratio': breadth,
                'breadth_date': breadth_date,
                'breadth_source': breadth_info.get("source"),
                'breadth_coverage': breadth_info.get("coverage"),
                'breadth_error': breadth_info.get("error"),
                'excluded_boards': self.config.EXCLUDE_MARKETS,
                'volatility_pct': round(volatility, 3) if pd.notna(volatility) else None,
                'ma20_slope_pct': round(slope, 3) if pd.notna(slope) else None,
                'allow_new_positions': bool(gate_ok),
                'gate_reasons': gate_reasons,
            }
        except Exception as e:
            print(f"⚠️ 市场评分计算失败: {e}")
            return None

    def _get_realtime_quotes(self, trade_date: str) -> Dict[str, Dict]:
        """全市场实时报价（按交易日缓存，供宽度与 screener 复用）。"""
        cache = getattr(self, '_realtime_quote_cache', None)
        if cache is None:
            cache = {}
            self._realtime_quote_cache = cache
        if trade_date in cache:
            return cache[trade_date]

        def _empty() -> Dict[str, Dict]:
            cache[trade_date] = {}
            return cache[trade_date]

        try:
            basic = self.tushare.stock_basic()
            if basic is None or basic.empty:
                return _empty()
            codes = [
                str(code) for code in basic['ts_code'].tolist()
                if str(code).endswith(('.SH', '.SZ'))
            ]
            if not codes:
                return _empty()
            quotes = self.tushare.batch_fetch_realtime(codes) or {}
            cache[trade_date] = quotes
            return quotes
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ 全市场实时行情获取失败: {e}")
            return _empty()

    def _realtime_breadth(self, trade_date: str) -> Dict:
        """当日实时宽度；覆盖不足/失败返回 up_ratio=None（fail-closed）。"""
        cache = getattr(self, '_breadth_realtime_cache', None)
        if cache is None:
            cache = {}
            self._breadth_realtime_cache = cache
        if trade_date in cache:
            return cache[trade_date]

        quotes = self._get_realtime_quotes(trade_date)
        info = breadth_from_quotes(quotes, min_coverage=1000)
        cache[trade_date] = info
        print(
            f"   📈 当日实时宽度: {info.get('up_ratio')} "
            f"(覆盖 {info.get('coverage')}, source={info.get('source')})"
        )
        return info

    @staticmethod
    def _detect_turnaround(idx_df, close_values, today_change, price_vs_ma):
        """检测市场转向信号。

        多维度判断下跌趋势是否正在反转:
        1. 单日涨幅: >1.5% 强反弹, >0.8% 普通反弹
        2. 连续涨幅: 最近2-3天是否持续上涨
        3. 短期均线: 5日线是否拐头向上
        4. 成交量: 反弹是否放量
        5. 价格位置: 是否从极度超卖状态反弹
        """
        signals = []
        score_boost = 0

        n = len(close_values)

        # 1. 单日涨幅
        if today_change > 2.0:
            signals.append(f'强反弹(+{today_change:.1f}%)')
            score_boost += 15
        elif today_change > 1.0:
            signals.append(f'反弹(+{today_change:.1f}%)')
            score_boost += 8
        elif today_change > 0.5:
            signals.append(f'温和上涨(+{today_change:.1f}%)')
            score_boost += 4

        # 2. 连续上涨（最近3天中至少2天上涨）
        if n >= 4:
            recent = close_values[-4:]
            up_days = sum(1 for i in range(1, len(recent)) if recent[i] > recent[i-1])
            if up_days >= 3:
                signals.append('连续3日上涨')
                score_boost += 10
            elif up_days >= 2:
                signals.append('近3日2涨')
                score_boost += 5

        # 3. 短期趋势改善（5日均线拐头）
        if n >= 6:
            ma5_recent = sum(close_values[-5:]) / 5
            ma5_prev = sum(close_values[-6:-1]) / 5
            if ma5_recent > ma5_prev * 1.005:
                signals.append('MA5拐头向上')
                score_boost += 8

        # 4. 从极端位置反弹（超卖反弹）
        if price_vs_ma < -5:
            signals.append(f'从深度超卖反弹(偏离MA20 {price_vs_ma:.1f}%)')
            score_boost += 10

        # 5. 量能配合（如果有volume数据）
        if 'vol' in idx_df.columns and n >= 2:
            try:
                today_vol = float(idx_df['vol'].iloc[-1])
                avg_vol_5 = float(idx_df['vol'].iloc[-6:-1].mean()) if n >= 6 else today_vol
                if avg_vol_5 > 0 and today_vol > avg_vol_5 * 1.3:
                    signals.append('放量反弹')
                    score_boost += 5
            except (ValueError, TypeError, IndexError):
                pass

        active = len(signals) >= 2 or (today_change > 1.5 and len(signals) >= 1)

        return {
            'active': active,
            'signals': signals,
            'score_boost': score_boost,
        }

    def _review_pool(
        self, trade_date: str, market_env: dict, dry_run: bool
    ) -> Dict[str, Any]:
        """审查追踪池 — 每只股票进行多Agent协作分析，做出新鲜卖出/持有决策。

        不再依赖固定止损/止盈/时间规则。每次分析都是全新的 LLM 决策。
        量化风险指标只作为参考上下文注入 Agent 辩论。
        """
        active = self.pool.get_active_pool()
        sell_decisions = []
        hold_checks = []

        if not active:
            print("📋 追踪池为空，跳过审查")
            return {'existing': 0, 'sell_decisions': [], 'hold_checks': []}

        print(f"\n📋 审查追踪池 ({len(active)} 只持仓)...")
        calendar = None
        try:
            calendar = load_calendar(self.tushare.days_ago_str(40), trade_date)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ 交易日历不可用，时间止损降级: {e}")

        for entry in active:
            print(f"\n  🔍 {entry.ts_code} {entry.name} (买入价:{entry.buy_price}, 持有{entry.hold_days}天)")

            df = self.tushare.daily_with_ma(
                ts_code=entry.ts_code,
                start_date=self.tushare.days_ago_str(120),
                end_date=trade_date,
            )

            if df is None or df.empty:
                print(f"    ⚠️ 无数据，跳过")
                continue

            # 盘中 → 用实时价审查持仓（决策基于当日盘面，而非昨日收盘）
            close = float(df['close'].iloc[-1])
            price_src = "日线"
            if self._is_trading_hours():
                rt_df = self.tushare.get_realtime_quotes(
                    [entry.ts_code.replace('.SH', '').replace('.SZ', '').replace('.BJ', '')]
                )
                if rt_df is not None and not rt_df.empty:
                    rt_price = self.tushare.safe_float(rt_df.iloc[0].to_dict(),
                                                        ['price', 'current', 'close', 'last', 'trade', '最新价'])
                    if rt_price > 0:
                        close = rt_price
                        price_src = "实时"
            pnl = (close - entry.buy_price) / entry.buy_price * 100
            print(f"    当前价: {close:.2f} [{price_src}]  盈亏: {pnl:+.2f}%")

            # 规则风控优先：硬止损/时间止损/移动止盈，LLM 不得否决
            pre_close = 0.0
            if 'pre_close' in df.columns:
                try:
                    pre_close = float(df['pre_close'].iloc[-1])
                except (TypeError, ValueError):
                    pre_close = 0.0
            position = PositionSnapshot(
                ts_code=entry.ts_code,
                entry_date=entry.buy_date,
                entry_price=entry.buy_price,
                current_price=close,
                trade_date=trade_date,
                position_id=getattr(entry, 'position_id', '') or entry.ts_code,
                stop_price=entry.stop_loss_price or entry.buy_price * 0.95,
                highest_price=entry.highest_since_buy,
                limit_down_price=round(pre_close * 0.9, 2) if pre_close > 0 else None,
                suspended=False,
            )
            rule_decision = self.risk_state.evaluate(position, calendar)
            print(
                f"    规则风控: {rule_decision.action}/{rule_decision.reason} "
                f"持有{rule_decision.metrics.get('hold_days_trading')}个交易日"
            )

            if rule_decision.action == "SELL":
                sell_decisions.append({
                    'ts_code': entry.ts_code,
                    'name': entry.name,
                    'reason': f'RULE_{rule_decision.reason}',
                    'detail': f'规则风控={rule_decision.reason}; {rule_decision.notes}',
                    'exit_price': close,
                    'llm_review': {
                        'confirm_sell': True,
                        'debate_winner': 'RULE',
                        'decisive_factors': [rule_decision.reason, rule_decision.notes],
                        'adjusted_confidence': 100.0,
                        'rule_metrics': rule_decision.metrics,
                        'skipped_llm': True,
                    },
                    'rule_decision': rule_decision.to_dict(),
                    'pnl_pct': round(pnl, 2),
                    'hold_days': rule_decision.metrics.get('hold_days_trading', 0),
                    'deferred': rule_decision.deferred,
                })
                if not dry_run:
                    if rule_decision.executable:
                        self.pool.execute_sell(
                            ts_code=entry.ts_code,
                            exit_price=close,
                            reason=f'RULE_{rule_decision.reason}',
                            trade_date=trade_date,
                            confidence=100.0,
                            hold_days=rule_decision.metrics.get('hold_days_trading', 0),
                        )
                    else:
                        print(f"    ⚠️ 规则卖出未成交（{rule_decision.notes}），保留持仓待次日处理")
                print(f"    ✅ 决策: 规则卖出 ({rule_decision.reason})")
                continue

            # 风险评估（仅作参考上下文，不做决策）
            risk_ctx = self.sell_signal.assess(entry, df, market_env)
            print(f"    风险: {risk_ctx['risk_level']}  MA: {risk_ctx['ma_status']}  市场: {risk_ctx['market_risk']}")

            # 量化移动止盈/时间保护（注入辩论上下文，不做强制决策）
            highest = getattr(entry, 'highest_since_buy', 0) or 0
            max_profit_pct = (highest - entry.buy_price) / entry.buy_price * 100 if entry.buy_price > 0 else 0
            pullback = (highest - close) / highest * 100 if highest > 0 else 0
            trailing_signals = []
            # 浮盈保护: 最高浮盈 ≥ 5% 且从高点回撤 ≥ 1/3 浮盈 → 强烈卖出信号
            if max_profit_pct >= 5 and pullback >= max_profit_pct / 3:
                trailing_signals.append(
                    f"📉 移动止盈警示: 最高浮盈 {max_profit_pct:.1f}% 已回吐 {pullback:.1f}% "
                    f"(超过浮盈的1/3)，短线应落袋"
                )
            # 盈利转亏损禁忌: 曾浮盈 ≥ 3% 现回到成本线以下
            if max_profit_pct >= 3 and pnl < 0:
                trailing_signals.append(
                    f"🚨 盈利转亏损: 曾浮盈 {max_profit_pct:.1f}% 现在浮亏 {pnl:.1f}%，"
                    f"短线最大禁忌，应立即评估卖出"
                )
            # 时间成本: 超参考上限且无显著浮盈
            if entry.hold_days >= self.sell_signal.max_hold_ref and pnl < 5:
                trailing_signals.append(
                    f"⏰ 持仓 {entry.hold_days} 天超过参考上限 {self.sell_signal.max_hold_ref} 天，"
                    f"资金占用成本高且无显著收益，倾向卖出"
                )

            # 多Agent对抗辩论 — 每次都是全新的完整分析
            try:
                llm_review = review_sell_multi_agent(
                    ts_code=entry.ts_code,
                    name=entry.name,
                    buy_price=entry.buy_price,
                    current_price=close,
                    hold_days=rule_decision.metrics.get('hold_days_trading', entry.hold_days),
                    sell_reason="FRESH_ANALYSIS",  # 不再是固定的触发规则
                    sell_detail=(
                        f"盈亏: {pnl:+.2f}% | "
                        f"规则风控: {rule_decision.action}/{rule_decision.reason} | "
                        f"持仓交易日: {rule_decision.metrics.get('hold_days_trading')} | "
                        f"风险级别: {risk_ctx['risk_level']} | "
                        f"均线: {risk_ctx['ma_status']} | "
                        f"价格vs均线: {risk_ctx['price_vs_ma']} | "
                        f"最高价: {highest:.2f} (浮盈 {max_profit_pct:.1f}%, "
                        f"回撤 {pullback:.1f}%) | "
                        f"{'; '.join(risk_ctx.get('warnings', []))} | "
                        f"{'; '.join(trailing_signals)}"
                    ),
                    ohlcv_df=df,
                    news_text="",
                    market_env=market_env,
                    hold_days_ref=self.sell_signal.max_hold_ref,
                    highest_price=highest,
                )
            except Exception as e:
                llm_review = {
                    "confirm_sell": False,
                    "override_reason": f"分析异常: {e}",
                    "llm_error": str(e),
                }

            final_decision = finalize_sell_decision(
                rule_decision,
                llm_verdict="SELL" if llm_review.get("confirm_sell", False) else "HOLD",
                llm_error=llm_review.get("llm_error"),
            )

            if final_decision.action == "SELL":
                # LLM 确认卖出
                reason = llm_review.get("debate_winner", "LLM")
                sell_decisions.append({
                    'ts_code': entry.ts_code,
                    'name': entry.name,
                    'reason': f'LLM_{reason}',
                    'detail': f'辩论胜方={reason}, 因素={llm_review.get("decisive_factors", [])}',
                    'exit_price': close,
                    'llm_review': llm_review,
                    'rule_decision': rule_decision.to_dict(),
                    'source': final_decision.source,
                    'pnl_pct': round(pnl, 2),
                    'hold_days': rule_decision.metrics.get('hold_days_trading', entry.hold_days),
                })
                if not dry_run:
                    self.pool.execute_sell(
                        ts_code=entry.ts_code,
                        exit_price=close,
                        reason=f'LLM_{reason}',
                        trade_date=trade_date,
                        confidence=llm_review.get("adjusted_confidence", 80.0),
                        hold_days=rule_decision.metrics.get('hold_days_trading', entry.hold_days),
                    )
                print(f"    ✅ 决策: 卖出 ({reason})")
            else:
                # LLM 决定继续持有
                hold_checks.append({
                    'ts_code': entry.ts_code,
                    'close': close,
                    'pnl_pct': round(pnl, 2),
                    'risk_level': risk_ctx['risk_level'],
                    'rule_reason': rule_decision.reason,
                    'rule_metrics': rule_decision.metrics,
                    'llm_review': llm_review,
                })
                if not dry_run:
                    self.pool.log_daily_snapshot(
                        ts_code=entry.ts_code,
                        date=trade_date,
                        close=close,
                        pct_chg=float(df.get('pct_chg', pd.Series([0])).iloc[-1]) if 'pct_chg' in df.columns else 0,
                        hold_days=rule_decision.metrics.get('hold_days_trading'),
                        sell_check={
                            'decision': 'HOLD',
                            'risk_level': risk_ctx['risk_level'],
                            'llm_debate_winner': llm_review.get("debate_winner", ""),
                        },
                    )
                print(f"    ❌ 决策: 继续持有")

        return {
            'existing': len(active),
            'sell_decisions': sell_decisions,
            'hold_checks': hold_checks,
        }

    def _find_new_picks(self, slots: int, trade_date: str, market_env: dict = None) -> List[Dict[str, Any]]:
        """选股补仓"""
        self._last_llm_analyzed = []
        # 预筛选
        candidates = self.screener.screen(
            trade_date=trade_date,
            limit=100,
            realtime_override=self._get_realtime_quotes(trade_date),
        )
        self._last_funnel = dict(getattr(self.screener, "last_funnel", None) or {})
        if not candidates:
            self._last_funnel.setdefault(
                "empty_reason",
                "data_failure" if not self._last_funnel.get("data_ok") else "no_qualified",
            )
            return []

        # 获取指数数据（用于相对强度计算）
        try:
            idx_df = self.tushare.index_daily(
                ts_code='000001.SH',
                start_date=self.tushare.days_ago_str(60),
                end_date=trade_date,
            )
            if idx_df is not None:
                idx_df = idx_df.sort_values('trade_date')
        except Exception:
            idx_df = None

        # 分析每只候选股
        print(f"分析 {len(candidates)} 只候选股...")
        analyzed = self._analyze_candidates(candidates, idx_df, trade_date)

        # 横截面标准化：排序只依赖因子值与候选集合，不依赖接口顺序/LLM
        weights = {
            'trend': self.config.SWING_W_TREND,
            'momentum': self.config.SWING_W_MOMENTUM,
            'volume': self.config.SWING_W_VOLUME,
            'risk': self.config.SWING_W_RISK,
            'market_env': self.config.SWING_W_MARKET,
        }
        analyzed = normalize_scores(analyzed, weights)
        analyzed = rank_candidates(analyzed)
        self._last_funnel["analyzed"] = len(analyzed)
        if not analyzed:
            self._last_funnel["empty_reason"] = "analysis_empty"
            return []

        # v10.1: Top10 进行多 Agent 协作尽调；LLM 方向权限默认关闭
        llm_enabled = bool(getattr(self.config, "LLM_DIRECTION_ENABLED", False))
        top_n_for_llm = min(len(analyzed), 10) if llm_enabled else 0
        self._last_funnel["llm_enabled"] = llm_enabled
        self._last_funnel["llm_analyzed"] = top_n_for_llm
        if top_n_for_llm >= 3:
            print(f"\n🤖 多Agent协作尽调 top{top_n_for_llm} 候选股...")
            candidates_for_llm = []
            for c in analyzed[:top_n_for_llm]:
                news_text = ""
                try:
                    news_text = get_tushare_news(
                        ticker=c['ts_code'].replace('.SH', '.SS'),
                        start_date=(datetime.strptime(trade_date, '%Y%m%d') - timedelta(days=7)).strftime('%Y-%m-%d'),
                        end_date=datetime.strptime(trade_date, '%Y%m%d').strftime('%Y-%m-%d'),
                    )
                except Exception:
                    pass
                candidates_for_llm.append({
                    "ts_code": c['ts_code'],
                    "name": c.get('name', ''),
                    "ohlcv_df": c.get('ohlcv_df'),
                    "news_text": news_text,
                    "composite_score": c.get('composite_score', 0),
                    "factors": c.get('factors', {}),
                    "using_realtime": self._is_trading_hours(),
                    "market_env": {
                        "sentiment": (market_env or {}).get("sentiment", ""),
                        "market_score": (market_env or {}).get("market_score", 50),
                        "sh_change_pct": (market_env or {}).get("sh_change_pct", 0),
                    },
                })
            llm_results = analyze_batch_buy(candidates_for_llm, max_workers=3)
            # Debug: show verdict distribution
            verdicts = {}
            for r in llm_results:
                v = r.get('trader', {}).get('verdict', '?')
                verdicts[v] = verdicts.get(v, 0) + 1
            print(f"   LLM 判定分布: {verdicts}")
            self._last_funnel["llm_verdicts"] = verdicts

            # fail-fast: 任一候选 LLM 输出校验失败 → 中止本轮选股并报错。
            # 宁可运行失败，也不让"分析失败"混入 BUY 判定（静默有误）。
            failed = [r for r in llm_results if r.get('llm_failed')]
            if failed:
                fail_codes = [r['ts_code'] for r in failed]
                fail_msgs = [r.get('llm_failure', '') for r in failed]
                raise RuntimeError(
                    f"LLM 输出校验失败，中止选股: {fail_codes} | {fail_msgs[0] if fail_msgs else ''}"
                )
            # Merge LLM results back
            llm_map = {r['ts_code']: r for r in llm_results}
            for c in analyzed[:top_n_for_llm]:
                lr = llm_map.get(c['ts_code'], {})
                trader = lr.get('trader', {})
                c['llm_verdict'] = trader.get('verdict', '')
                c['llm_confidence'] = trader.get('confidence', 0)
                c['llm_reasoning'] = trader.get('reasoning', '')
                c['llm_consensus'] = trader.get('consensus', '')
                c['llm_combined_score'] = lr.get('combined_score', c.get('composite_score', 0))
                c['llm_full_result'] = lr  # 保存完整的多Agent分析结果
                # LLM 只做标注，不再改变量化分/排序（见 2.6）
                c['llm_combined_score'] = lr.get('combined_score', c.get('llm_combined_score'))

            # 保持横截面排序；LLM 不参与排名
            analyzed = rank_candidates(analyzed)

        # LLM 开启时只认 BUY；关闭时按横截面分选股（规则优先）
        buy_candidates = select_buy_candidates(
            analyzed, llm_enabled, getattr(self.config, "MIN_BUY_SCORE", 60.0),
        )
        self._last_funnel["buy_candidates"] = len(buy_candidates)
        if not buy_candidates:
            print(f"\n⚠️ 无候选股通过买入判定（llm_enabled={llm_enabled}），本轮不新增持仓")
            self._last_funnel["empty_reason"] = "no_buy_candidates"
            return []

        # 缓存所有 LLM 分析过的候选股（含非 BUY），供记录
        self._last_llm_analyzed = [
            c for c in analyzed if c.get("llm_verdict")
        ]

        top = buy_candidates[:slots]
        self._last_funnel["selected"] = len(top)
        print(f"\n   LLM 判定: {len(buy_candidates)} 只 BUY, 选取前 {len(top)} 只")

        # 生成入场计划 + 风险预算定仓
        regime_gross = float((market_env or {}).get('regime_max_gross_exposure', 0.50) or 0.50)
        sizer = PositionSizer(SizingConfig(
            risk_per_trade_pct=self.config.RISK_PER_TRADE_PCT,
            max_position_pct=self.config.MAX_POSITION_PCT / 100.0,
            max_sector_pct=self.config.MAX_SECTOR_PCT,
            max_gross_exposure=regime_gross,
        ))
        sized = []
        for i, pick in enumerate(top):
            pick['rank'] = i + 1
            pick['stop_loss'] = round(pick['entry_price'] * self.config.SWING_STOP_LOSS_PCT, 2)
            pick['take_profit'] = round(pick['entry_price'] * self.config.SWING_TAKE_PROFIT_PCT, 2)
            size = sizer.size(SizeRequest(
                equity=self.config.ACCOUNT_EQUITY,
                entry_price=pick['entry_price'],
                stop_price=pick['stop_loss'],
            ))
            pick['position_size'] = size.to_dict()
            pick['position_pct'] = (
                round(size.notional / self.config.ACCOUNT_EQUITY * 100, 2)
                if self.config.ACCOUNT_EQUITY > 0 else 0.0
            )
            if not size.approved:
                print(f"   ⚠️ {pick['ts_code']} 仓位被拒绝: {size.reasons}")
                continue
            sized.append(pick)

        self._last_funnel['size_rejected'] = len(top) - len(sized)
        self._last_funnel['selected'] = len(sized)
        return sized

    def _analyze_candidates(
        self, candidates, idx_df, trade_date: str
    ) -> List[Dict[str, Any]]:
        """并行分析候选股"""
        results = []

        # 限制数量避免API过载
        to_analyze = candidates[:60]

        with ThreadPoolExecutor(max_workers=self.config.MAX_WORKERS) as executor:
            futures = {
                executor.submit(self._analyze_single, c, idx_df, trade_date): c
                for c in to_analyze
            }

            for future in as_completed(futures):
                try:
                    result = future.result(timeout=30)
                    if result is not None:
                        results.append(result)
                except Exception as e:
                    pass

        return results

    def _analyze_single(
        self, candidate, idx_df, trade_date: str
    ) -> Optional[Dict[str, Any]]:
        """分析单只股票"""
        ts_code = candidate.ts_code

        try:
            # 获取日K线+均线
            df = self.tushare.daily_with_ma(
                ts_code=ts_code,
                start_date=self.tushare.days_ago_str(120),
                end_date=trade_date,
            )
            if df is None or df.empty or len(df) < 10:
                return None

            # 四个维度分析
            trend = self.trend_analyzer.analyze(df)
            momentum = self.momentum_analyzer.analyze(df, idx_df)
            volume = self.volume_analyzer.analyze(df)
            risk = self.risk_analyzer.analyze(df, idx_df)

            # 市场评分
            market_score = self._market_score_from_index(idx_df)

            # 综合评分
            composite = self.composite_scorer.compute(
                trend=trend, momentum=momentum, volume=volume,
                risk=risk, market_env_score=market_score,
            )

            if composite.overall_score < 55:
                return None

            return {
                'ts_code': ts_code,
                'name': candidate.name,
                'entry_price': candidate.current_price,
                'ohlcv_df': df,
                'composite_score': composite.overall_score,
                'trend': composite.trend_score,
                'momentum': composite.momentum_score,
                'volume': composite.volume_score,
                'risk': composite.risk_score,
                'market_env': composite.market_env_score,
                'rationale': composite.rationale,
                'factors': {
                    'trend': composite.trend_score,
                    'momentum': composite.momentum_score,
                    'volume': composite.volume_score,
                    'risk': composite.risk_score,
                    'market_env': composite.market_env_score,
                },
            }
        except Exception as e:
            return None

    @staticmethod
    def _market_score_from_index(idx_df) -> float:
        """从指数DataFrame计算市场评分"""
        if idx_df is None or idx_df.empty or len(idx_df) < 20:
            return 50.0

        close = idx_df['close'].values
        ma20_series = pd.Series(close).rolling(20).mean()
        if len(ma20_series) < 2 or pd.isna(ma20_series.iloc[-1]):
            return 50.0

        latest_close = close[-1]
        ma20 = ma20_series.iloc[-1]
        pct = (latest_close - ma20) / ma20 * 100
        score = 50 + min(max(pct * 3, -40), 50)
        return min(100, max(0, score))
