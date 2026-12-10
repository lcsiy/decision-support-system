"""持仓风险状态机：硬止损、盈利转亏损、移动止盈、时间止损。

优先级：STOP_LOSS > PROFIT_TO_LOSS > TRAILING_STOP > TIME_STOP > HOLD。
所有量化卖出都是规则动作，LLM 只能记录意见，不能改变方向。
"""

from __future__ import annotations

from typing import Optional

from dss.risk_management.types import (
    ORDER_ACTION_HOLD,
    ORDER_ACTION_SELL,
    OrderIntent,
    PositionSnapshot,
    RiskConfig,
)


class RiskStateMachine:
    def __init__(self, config: Optional[RiskConfig] = None):
        self.config = config or RiskConfig()

    def evaluate(self, position: PositionSnapshot, calendar=None) -> OrderIntent:
        cfg = self.config
        entry = float(position.entry_price)
        current = float(position.current_price)
        stop = position.stop(cfg)
        highest = position.highest()

        pnl_pct = (current - entry) / entry * 100 if entry > 0 else 0.0
        max_profit_pct = (highest - entry) / entry * 100 if entry > 0 else 0.0
        giveback_ratio = (
            max(0.0, (max_profit_pct - pnl_pct) / max_profit_pct)
            if max_profit_pct > 0 else 0.0
        )
        hold_days = 0
        if calendar is not None:
            try:
                hold_days = calendar.trading_days_held(position.entry_date, position.trade_date)
            except Exception:
                hold_days = 0

        metrics = {
            "pnl_pct": round(pnl_pct, 3),
            "max_profit_pct": round(max_profit_pct, 3),
            "giveback_ratio": round(giveback_ratio, 3),
            "hold_days_trading": hold_days,
            "stop_price": round(stop, 3),
            "stop_distance_pct": round((current - stop) / current * 100, 3) if current > 0 else None,
        }

        # 可成交性：停牌/跌停无法卖出
        executable = True
        deferred = False
        notes = ""
        if position.suspended:
            executable = False
            deferred = True
            notes = "停牌，无法成交；恢复交易后优先处理"
        elif position.limit_down_price is not None and current <= float(position.limit_down_price):
            executable = False
            deferred = True
            notes = "跌停，无法成交；下一可交易日优先处理"

        if current <= stop:
            return OrderIntent(
                action=ORDER_ACTION_SELL,
                reason="STOP_LOSS",
                executable=executable,
                deferred=deferred,
                llm_overrideable=False,
                notes=notes or f"现价 {current:.2f} <= 止损 {stop:.2f}",
                metrics=metrics,
            )

        if max_profit_pct >= cfg.profit_to_loss_activate_pct and pnl_pct < 0:
            return OrderIntent(
                action=ORDER_ACTION_SELL,
                reason="PROFIT_TO_LOSS",
                executable=executable,
                deferred=deferred,
                llm_overrideable=False,
                notes=notes or f"曾浮盈 {max_profit_pct:.2f}% 现浮亏 {pnl_pct:.2f}%",
                metrics=metrics,
            )

        if max_profit_pct >= cfg.trailing_activate_pct and giveback_ratio >= cfg.trailing_giveback_ratio:
            return OrderIntent(
                action=ORDER_ACTION_SELL,
                reason="TRAILING_STOP",
                executable=executable,
                deferred=deferred,
                llm_overrideable=False,
                notes=notes or f"从峰值回吐 {giveback_ratio * 100:.1f}% 浮盈",
                metrics=metrics,
            )

        if hold_days >= cfg.max_hold_days and pnl_pct < cfg.min_profit_pct:
            return OrderIntent(
                action=ORDER_ACTION_SELL,
                reason="TIME_STOP",
                executable=executable,
                deferred=deferred,
                llm_overrideable=False,
                notes=notes or f"持仓 {hold_days} 个交易日，浮盈 {pnl_pct:.2f}% < {cfg.min_profit_pct}%",
                metrics=metrics,
            )

        return OrderIntent(
            action=ORDER_ACTION_HOLD,
            reason="HOLD",
            executable=True,
            deferred=False,
            llm_overrideable=True,
            notes=notes,
            metrics=metrics,
        )
