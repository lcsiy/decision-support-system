"""
短线交易报告格式化 — 控制台输出 + JSON导出。
"""

import json
from typing import List, Dict, Any
from datetime import datetime
from dss.decision_core.swing_pool import SellDecision


class SwingReportFormatter:
    """
    短线报告格式化器。

    提供：
    - 每日运行报告（控制台人类可读）
    - JSON 格式导出（供程序处理）
    """

    @staticmethod
    def format_daily_report(results: Dict[str, Any]) -> str:
        """
        格式化每日运行报告。

        Args:
            results: SwingOrchestrator.run_daily() 的返回值

        Returns:
            格式化的多行文本
        """
        lines = []
        date = results.get('date', datetime.now().strftime('%Y%m%d'))

        lines.append("=" * 60)
        lines.append(f"  短线交易决策报告 — {date}")
        lines.append("=" * 60)

        # 市场环境
        market = results.get('market_env', {})
        lines.append(f"\n📊 市场环境")
        lines.append(f"  上证收盘: {market.get('sh_close', 'N/A')}")
        lines.append(f"  市场情绪: {market.get('sentiment', 'N/A')}")
        lines.append(f"  市场评分: {market.get('market_score', 'N/A')}")
        breadth = market.get('breadth_up_ratio')
        if breadth is not None:
            lines.append(
                f"  市场宽度: {float(breadth) * 100:.1f}% 上涨"
                f"（{market.get('breadth_date')}, {market.get('breadth_source')}, "
                f"覆盖 {market.get('breadth_coverage')} 只）"
            )
        else:
            lines.append(
                f"  市场宽度: 缺失（{market.get('breadth_source')}: "
                f"{market.get('breadth_error')}）"
            )
        lines.append(
            f"  MA20/MA60: {market.get('sh_ma20')} / {market.get('sh_ma60')}"
            f" | MA20斜率: {market.get('ma20_slope_pct')}%"
            f" | regime: {market.get('regime')}"
        )
        lines.append(
            f"  允许新开仓: {market.get('allow_new_positions')}"
            f" | 股票池排除: {market.get('excluded_boards')}"
        )
        if market.get('gate_reasons'):
            lines.append(f"  闸门原因: {'; '.join(market.get('gate_reasons'))}")

        # 池审查
        review = results.get('pool_review', {})
        lines.append(f"\n🔍 追踪池审查 (现有 {review.get('existing', 0)} 只)")

        sell_decisions = review.get('sell_decisions', [])
        if sell_decisions:
            for sd in sell_decisions:
                lines.append(f"  ❌ 卖出: {sd['ts_code']} {sd.get('name', '')} — {sd['detail']}")
        else:
            lines.append("  ✅ 无需卖出")

        hold_checks = review.get('hold_checks', [])
        if hold_checks:
            for hc in hold_checks:
                metrics = hc.get('rule_metrics') or {}
                lines.append(
                    f"  ➖ {hc['ts_code']}: 继续持有（规则 {hc.get('rule_reason', 'HOLD')}）"
                    f" | 浮亏 {hc.get('pnl_pct', 0):+.2f}%"
                    f" | 持有 {metrics.get('hold_days_trading', hc.get('hold_days_trading', 'N/A'))} 个交易日"
                    f" | 距止损 {metrics.get('stop_distance_pct', 'N/A')}%"
                    f" | 风险 {hc.get('risk_level', 'N/A')}"
                )
            critical = [
                h for h in hold_checks
                if str(h.get('risk_level', '')).upper() in ('CRITICAL', 'HIGH')
            ]
            if critical:
                lines.append(
                    "  ⚠️ 高风险持仓未被卖出: "
                    + ", ".join(h['ts_code'] for h in critical)
                    + "（规则未触发，需人工复核）"
                )

        # 新股推荐
        new_picks = results.get('new_picks', [])
        if new_picks:
            lines.append(f"\n🆕 选股推荐 ({len(new_picks)} 只)")
            for i, pick in enumerate(new_picks):
                lines.append(f"  {pick.get('rank', i + 1)}. {pick['ts_code']} {pick.get('name', '')}")
                lines.append(f"     综合评分: {pick.get('composite_score', 0):.1f}")
                lines.append(f"     趋势:{pick.get('trend', 0):.0f} 动量:{pick.get('momentum', 0):.0f} "
                             f"量能:{pick.get('volume', 0):.0f} 风险:{pick.get('risk', 0):.0f}")
                lines.append(f"     入场价: {pick.get('entry_price', 0):.2f}  "
                             f"止损: {pick.get('stop_loss', 0):.2f}  "
                             f"止盈: {pick.get('take_profit', 0):.2f}")
                if pick.get('strategy_id') or pick.get('sleeve_id'):
                    lines.append(
                        f"     归属: {pick.get('strategy_id', 'swing-legacy')} / "
                        f"{pick.get('sleeve_id', 'swing-legacy')}"
                    )
                size = pick.get('position_size') or {}
                if size:
                    lines.append(
                        f"     建议仓位: {pick.get('position_pct', 0):.2f}% "
                        f"({size.get('shares', 0)} 股, 风险 {size.get('risk_pct', 0):.2f}%, "
                        f"约束 {size.get('binding', 'N/A')})"
                    )
                lines.append(f"     理由: {pick.get('rationale', '')}")
        else:
            lines.append(f"\n🆕 选股推荐: 无需补仓（池已满或无可选股）")

        # 池状态
        pool_after = results.get('pool_after', [])
        lines.append(f"\n📋 当前追踪池 ({len(pool_after)}/3)")
        for code in pool_after:
            lines.append(f"  • {code}")

        # 统计（账户口径；不再展示逐笔相加的“累计盈亏”）
        stats = results.get('stats', {})
        if stats.get('total_trades', 0) > 0:
            lines.append(f"\n📈 历史统计（账户口径）")
            lines.append(
                f"  总交易: {stats['total_trades']}  |  "
                f"胜率: {stats.get('win_rate', 0)}%  |  "
                f"单笔期望: {stats.get('avg_pnl_pct', 0):+.2f}%  |  "
                f"盈亏比: {stats.get('payoff_ratio', 'N/A')}"
            )
            lines.append(
                f"  1/3 等权账户: {stats.get('equal_weight_simple_pct', 0):+.2f}%  |  "
                f"最大回撤: {stats.get('max_drawdown_pct', 0):.2f}%  |  "
                f"t 统计: {stats.get('t_stat', 0)}"
            )
            if stats.get('small_sample'):
                lines.append("  ⚠️ 样本 < 30，统计不显著；不要据此加大仓位")

        lines.append("")
        lines.append("=" * 60)
        return "\n".join(lines)

    @staticmethod
    def format_pool_status(pool_entries: List, stats: Dict[str, Any]) -> str:
        """格式化追踪池状态"""
        lines = []
        lines.append("=" * 50)
        lines.append(f"  追踪池状态 ({len(pool_entries)}/3)")
        lines.append("=" * 50)

        if not pool_entries:
            lines.append("\n  追踪池为空")
        else:
            for i, entry in enumerate(pool_entries):
                lines.append(f"\n  [{i + 1}] {entry.ts_code} {entry.name}")
                lines.append(f"      买入日: {entry.buy_date}  买入价: {entry.buy_price:.2f}")
                lines.append(f"      止损: {entry.stop_loss_price:.2f}  止盈: {entry.take_profit_price:.2f}")
                lines.append(f"      持仓: {entry.hold_days}天  最高: {entry.highest_since_buy:.2f}")

        if stats.get('total_trades', 0) > 0:
            lines.append(
                f"\n历史统计: {stats['total_trades']} 笔, 胜率 {stats.get('win_rate', 0)}%, "
                f"单笔期望 {stats.get('avg_pnl_pct', 0):+.2f}%, "
                f"1/3 账户 {stats.get('equal_weight_simple_pct', 0):+.2f}%, "
                f"最大回撤 {stats.get('max_drawdown_pct', 0):.2f}%"
            )
        else:
            lines.append("\n历史统计: 暂无平仓交易")
        lines.append("=" * 50)
        return "\n".join(lines)

    @staticmethod
    def format_history(history: List[dict]) -> str:
        """格式化交易历史"""
        lines = []
        lines.append("=" * 60)
        lines.append(f"  交易历史 ({len(history)} 笔)")
        lines.append("=" * 60)

        if not history:
            lines.append("\n  暂无交易记录")
        else:
            for i, t in enumerate(history):
                pnl_str = f"+{t['pnl_pct']}%" if t['pnl_pct'] >= 0 else f"{t['pnl_pct']}%"
                lines.append(
                    f"  [{i + 1}] {t['ts_code']} {t.get('name', '')}  "
                    f"{t.get('buy_date', '')} → {t.get('sell_date', '')}  "
                    f"{t.get('buy_price', 0):.2f} → {t.get('sell_price', 0):.2f}  "
                    f"{pnl_str}  [{t.get('sell_reason', '')}]"
                )

        lines.append("=" * 60)
        return "\n".join(lines)

    @staticmethod
    def to_json(results: Dict[str, Any]) -> str:
        """导出为JSON"""
        return json.dumps(results, ensure_ascii=False, indent=2, default=str)
