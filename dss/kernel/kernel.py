from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from dss.domain.models import Signal
from dss.kernel.events import Event, EventBus
from dss.kernel.registry import StrategyRegistry
from dss.ports.broker import BrokerPort
from dss.ports.calendar import CalendarPort
from dss.ports.clock import ClockPort
from dss.ports.ledger import LedgerPort
from dss.ports.market_data import MarketDataPort


@dataclass
class TradingKernel:
    market_data: MarketDataPort
    broker: BrokerPort
    ledger: LedgerPort
    clock: ClockPort
    calendar: CalendarPort
    registry: StrategyRegistry
    event_bus: EventBus
    allocator: Optional[Any] = None
    risk: Optional[Any] = None
    order_service: Optional[Any] = None
    kill_switch: Optional[Any] = None

    @staticmethod
    def _cash(ledger: LedgerPort, equity: float) -> float:
        cash = getattr(ledger, "cash", None)
        if callable(cash):
            return float(cash())
        if cash is not None:
            return float(cash)
        return float(equity)

    def run_once(
        self,
        trade_date: Optional[str] = None,
        blocked_by_data: bool = False,
        regime_decision: Optional[Any] = None,
        sectors: Optional[Dict[str, str]] = None,
        portfolio_state: Optional[dict] = None,
        correlation_provider=None,
        pause_reason: str = "",
    ) -> Dict[str, Any]:
        """一次日频运行：快照 → 信号 → 组合/风控 → 订单服务。"""
        date = trade_date or self.clock.today()
        snapshot = self.market_data.snapshot(date, self.clock.now_iso())
        self.event_bus.publish(Event("MarketSnapshotReady", {
            "trade_date": date,
            "as_of": snapshot.as_of,
            "source": snapshot.source,
        }))

        equity = self.ledger.equity()
        portfolio = {
            "positions": self.ledger.positions(),
            "equity": equity,
            "cash": self._cash(self.ledger, equity),
            "sectors": dict(sectors or {}),
        }
        portfolio.update(portfolio_state or {})
        signals: List[Signal] = []
        failures: List[Dict[str, str]] = []
        for strategy in self.registry.enabled():
            sid = strategy.metadata.strategy_id
            try:
                strategy.build_universe(snapshot, portfolio)
                signals.extend(strategy.generate_signals(snapshot, portfolio))
            except Exception as exc:  # noqa: BLE001
                failures.append({"strategy_id": sid, "error": str(exc)})
                self.event_bus.publish(Event("StrategyFailed", {"strategy_id": sid, "error": str(exc)}))

        intents: List[Any] = []
        executions: List[Any] = []
        if self.allocator is not None:
            from dss.application.use_cases import SignalBatch

            if correlation_provider:
                codes = {p.ts_code for p in portfolio["positions"]} | {s.ts_code for s in signals}
                portfolio["correlations"] = correlation_provider(date, sorted(codes))
            batch = SignalBatch(
                trade_date=date, snapshot=snapshot, signals=signals, failures=failures,
            )
            regime_blocked = bool(regime_decision is not None and not regime_decision.allow_new)
            allocation = self.allocator.run(
                batch, portfolio,
                allow_new_risk=not blocked_by_data and not regime_blocked and not pause_reason,
                block_reason=pause_reason or ("blocked_by_data" if blocked_by_data else "blocked_by_regime"),
                size_multiplier=float(getattr(regime_decision, "size_multiplier", 1.0)) if regime_decision else 1.0,
                exposure_cap=getattr(regime_decision, "exposure_cap", None) if regime_decision else None,
            )
            for rejection in allocation.rejections:
                failures.append({
                    "stage": "allocation",
                    "strategy_id": rejection.signal.strategy_id,
                    "ts_code": rejection.signal.ts_code,
                    "error": rejection.reason,
                })
            for intent in allocation.intents:
                if self.kill_switch is not None:
                    allowed, reason = self.kill_switch.allows(intent)
                    if not allowed:
                        failures.append({
                            "stage": "kill_switch", "ts_code": intent.ts_code,
                            "error": reason,
                        })
                        continue
                if self.risk is not None:
                    decision = self.risk.evaluate(
                        intent, portfolio["equity"], portfolio["cash"], portfolio["positions"],
                    )
                    if not decision.allowed:
                        failures.append({
                            "stage": "risk", "ts_code": intent.ts_code,
                            "error": ";".join(decision.reasons),
                        })
                        continue
                intents.append(intent)
            if self.order_service is not None:
                for submitted in self.order_service.submit_all(intents):
                    if submitted.error:
                        failures.append({
                            "stage": "execution", "ts_code": submitted.intent.ts_code,
                            "error": submitted.error,
                        })
                    else:
                        executions.append(submitted)
            self.event_bus.publish(Event("OrdersPrepared", {
                "trade_date": date, "intents": len(intents), "executions": len(executions),
            }))

        return {
            "trade_date": date,
            "snapshot": snapshot,
            "signals": signals,
            "intents": intents,
            "executions": executions,
            "failures": failures,
            "portfolio": portfolio,
            "blocked_by_data": blocked_by_data,
        }
