"""旧 swing 结果到平台对象的纯转换（无 I/O）。"""

from __future__ import annotations

from typing import Any, Dict, List

from dss.domain.models import Horizon, Signal, SignalAction, StrategyReview

LEGACY_STRATEGY_ID = "momentum-swing-legacy"
LEGACY_SLEEVE_ID = "swing-legacy"


def _pick_price(pick: Dict[str, Any]) -> float:
    return float(pick.get("entry_price") or pick.get("buy_price") or 0)


def signals_from_legacy(
    result: Dict[str, Any],
    *,
    as_of: str = "",
    strategy_id: str = LEGACY_STRATEGY_ID,
    sleeve_id: str = LEGACY_SLEEVE_ID,
) -> List[Signal]:
    signals: List[Signal] = []
    for pick in result.get("new_picks", []) or []:
        entry = _pick_price(pick)
        if entry <= 0 or not pick.get("ts_code"):
            continue
        stop = float(pick.get("stop_loss") or pick.get("stop_loss_price") or entry * 0.95)
        target = float(pick.get("take_profit") or pick.get("take_profit_price") or entry * 1.10)
        score = float(pick.get("buy_composite_score") or pick.get("composite_score") or 0)
        signals.append(Signal(
            strategy_id=strategy_id,
            ts_code=str(pick["ts_code"]),
            action=SignalAction.BUY,
            as_of=as_of or str(result.get("date") or ""),
            confidence=max(0.0, min(1.0, score / 100.0 or 0.5)),
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            horizon=Horizon.SHORT_1_10D,
            sleeve_id=sleeve_id,
            reason="legacy-swing-pick",
            evidence={
                "legacy_rank": pick.get("rank"),
                "legacy_position_pct": pick.get("position_pct"),
                "legacy_score": score,
            },
        ))
    return signals


def reviews_from_legacy(
    result: Dict[str, Any],
    *,
    as_of: str = "",
    strategy_id: str = LEGACY_STRATEGY_ID,
) -> List[StrategyReview]:
    reviews: List[StrategyReview] = []
    for sell in (result.get("pool_review") or {}).get("sell_decisions", []) or []:
        code = str(sell.get("ts_code") or "")
        if not code:
            continue
        reason = str(sell.get("reason") or "LEGACY_SELL")
        reviews.append(StrategyReview(
            strategy_id=strategy_id,
            ts_code=code,
            as_of=as_of or str(result.get("date") or ""),
            action=SignalAction.SELL,
            reason=reason,
            exit_price=sell.get("exit_price"),
            urgency="high" if reason.startswith("RULE_") else "normal",
            evidence={
                "legacy_confidence": sell.get("confidence"),
                "legacy_pnl_pct": sell.get("pnl_pct"),
            },
        ))
    for item in (result.get("pool_review") or {}).get("hold_checks", []) or []:
        code = str(item.get("ts_code") or "")
        if not code:
            continue
        reviews.append(StrategyReview(
            strategy_id=strategy_id,
            ts_code=code,
            as_of=as_of or str(result.get("date") or ""),
            action=SignalAction.HOLD,
            reason=str(item.get("reason") or "LEGACY_HOLD"),
        ))
    return reviews
