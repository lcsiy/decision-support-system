"""应用用例：日循环、信号、组合、复核、执行、报告、回测骨架。

依赖只通过构造注入的 ports/registry；策略只能产出 Signal/StrategyReview。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from dss.application.data_audit import DataAudit
from dss.domain.models import (
    MarketSnapshot,
    OrderIntent,
    Position,
    Signal,
    SignalAction,
    Sleeve,
    StrategyReview,
)
from dss.domain.portfolio import rank_signals
from dss.kernel.events import Event, EventBus
from dss.kernel.registry import StrategyRegistry
from dss.ports.broker import BrokerPort
from dss.ports.ledger import LedgerPort
from dss.ports.market_data import MarketDataPort
from dss.ports.notifier import NotifierPort
from dss.risk_management.sizing import PositionSizer, SizeRequest, SizingConfig


@dataclass(frozen=True)
class SignalBatch:
    trade_date: str
    snapshot: MarketSnapshot
    signals: List[Signal] = field(default_factory=list)
    failures: List[Dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class Rejection:
    signal: Signal
    reason: str


@dataclass(frozen=True)
class AllocationResult:
    intents: List[OrderIntent] = field(default_factory=list)
    rejections: List[Rejection] = field(default_factory=list)


@dataclass(frozen=True)
class ExecutionRecord:
    intent: OrderIntent
    order_id: str


@dataclass(frozen=True)
class ExecutionResult:
    executions: List[ExecutionRecord] = field(default_factory=list)
    failures: List[Dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class CycleResult:
    trade_date: str
    snapshot: MarketSnapshot
    signals: List[Signal]
    reviews: List[StrategyReview]
    intents: List[OrderIntent]
    executions: List[ExecutionRecord]
    failures: List[Dict[str, str]]
    blocked_by_data: bool = False
    report: str = ""


class GenerateSignals:
    def __init__(self, registry: StrategyRegistry, event_bus: Optional[EventBus] = None):
        self.registry = registry
        self.event_bus = event_bus or EventBus()

    def run(self, snapshot: MarketSnapshot, portfolio: Dict[str, Any]) -> SignalBatch:
        signals: List[Signal] = []
        failures: List[Dict[str, str]] = []
        # 策略只拿到只读组合视图，不能改共享状态/直接访问外部
        from types import MappingProxyType

        safe_portfolio = MappingProxyType({
            **portfolio,
            "positions": tuple(portfolio.get("positions", []) or []),
            "prices": MappingProxyType(dict(portfolio.get("prices", {}) or {})),
            "sectors": MappingProxyType(dict(portfolio.get("sectors", {}) or {})),
        })
        for strategy in self.registry.enabled():
            sid = strategy.metadata.strategy_id
            try:
                strategy.build_universe(snapshot, safe_portfolio)
                produced = strategy.generate_signals(snapshot, safe_portfolio)
                signals.extend(produced)
                self.event_bus.publish(Event("SignalsGenerated", {
                    "strategy_id": sid, "count": len(produced),
                }))
            except Exception as exc:  # noqa: BLE001
                failures.append({"stage": "signals", "strategy_id": sid, "error": str(exc)})
                self.event_bus.publish(Event("StrategyFailed", {
                    "strategy_id": sid, "stage": "signals", "error": str(exc),
                }))
        return SignalBatch(
            trade_date=snapshot.trade_date,
            snapshot=snapshot,
            signals=signals,
            failures=failures,
        )


class ReviewPositions:
    def __init__(self, registry: StrategyRegistry):
        self.registry = registry

    def run(self, positions: Iterable[Position], snapshot: MarketSnapshot) -> List[StrategyReview]:
        reviews: List[StrategyReview] = []
        self.failures = []
        for position in positions:
            try:
                strategy = self.registry.get(position.strategy_id)
                reviews.append(strategy.review_position(position, snapshot))
            except Exception as exc:
                self.failures.append({"stage": "review", "strategy_id": position.strategy_id,
                                      "ts_code": position.ts_code, "error": str(exc)})
        return reviews


class AllocateCapital:
    """把 BUY Signal 转成 OrderIntent：固定分数定仓 + 100 股整手 + 组合约束。"""

    def __init__(
        self,
        registry: StrategyRegistry,
        sizer: Optional[PositionSizer] = None,
        lot_size: int = 100,
        max_positions_per_strategy: int = 3,
        cash_buffer_pct: float = 0.10,
        max_sector_positions: int = 2,
        max_correlated_positions: int = 2,
        correlation_threshold: float = 0.80,
        max_portfolio_heat_pct: float = 0.025,
        sleeves: Optional[Dict[str, Sleeve]] = None,
    ):
        if lot_size < 1:
            raise ValueError("lot_size 必须 >=1")
        self.registry = registry
        self.sizer = sizer or PositionSizer()
        self.lot_size = int(lot_size)
        self.max_positions_per_strategy = int(max_positions_per_strategy)
        self.cash_buffer_pct = float(cash_buffer_pct)
        self.max_sector_positions = int(max_sector_positions)
        self.max_correlated_positions = int(max_correlated_positions)
        self.correlation_threshold = float(correlation_threshold)
        self.max_portfolio_heat_pct = float(max_portfolio_heat_pct)
        self.sleeves = dict(sleeves or {})
        self.max_positions = 6
        self.max_gross_exposure = 0.80

    def _lot(self, qty: int) -> int:
        return (int(qty) // self.lot_size) * self.lot_size

    def run(
        self,
        batch: SignalBatch,
        portfolio: Dict[str, Any],
        allow_new_risk: bool = True,
        block_reason: str = "blocked_by_data",
        size_multiplier: float = 1.0,
        exposure_cap: Optional[float] = None,
    ) -> AllocationResult:
        intents: List[OrderIntent] = []
        rejections: List[Rejection] = []
        equity = float(portfolio.get("equity", 0) or 0)
        cash = float(portfolio.get("cash", equity) or 0)
        prices = portfolio.get("prices", {}) or {}
        sectors = portfolio.get("sectors", {}) or {}
        correlations = portfolio.get("correlations", {}) or {}
        positions: List[Position] = list(portfolio.get("positions", []) or [])

        def pair_corr(a: str, b: str) -> float:
            return float(
                correlations.get(f"{a}|{b}",
                                correlations.get(f"{b}|{a}", 0.0))
            )

        counts: Dict[str, int] = {}
        held_codes = set()
        gross = 0.0
        sleeve_used = {}
        regime_by_strategy = portfolio.get("strategy_decisions", {})
        cost = portfolio.get("buy_cost", lambda px, qty: 0.0)
        sector_exposure: Dict[str, float] = {}
        sector_counts: Dict[str, int] = {}
        heat = 0.0
        for position in positions:
            held_codes.add(position.ts_code)
            counts[position.strategy_id] = counts.get(position.strategy_id, 0) + 1
            mark = prices.get(position.ts_code) or position.entry_price
            adjustment = portfolio.get("position_adjustments", {}).get(position.position_id, 0)
            notional = float(position.qty) * float(mark) + adjustment
            sleeve_used[position.sleeve_id] = sleeve_used.get(position.sleeve_id, 0) + notional
            gross += notional
            sector = sectors.get(position.ts_code, "unknown")
            sector_exposure[sector] = sector_exposure.get(sector, 0.0) + notional
            sector_counts[sector] = sector_counts.get(sector, 0) + 1
            stop = float(position.stop_price or position.entry_price * 0.95)
            equivalent_qty = position.qty + adjustment / float(mark) if float(mark) > 0 else position.qty
            heat += max(0.0, float(mark) - stop) * equivalent_qty

        sleeve_cash: Dict[str, float] = {
            sid: float(s.cash) for sid, s in self.sleeves.items()
        }
        buy_signals = [s for s in batch.signals if s.action == SignalAction.BUY]
        buy_signals = rank_signals(buy_signals, self.registry)

        for signal in buy_signals:
            if not allow_new_risk:
                rejections.append(Rejection(signal, block_reason))
                continue
            if signal.ts_code in held_codes:
                rejections.append(Rejection(signal, "already_held"))
                continue
            try:
                strategy = self.registry.get(signal.strategy_id)
                metadata = strategy.metadata
            except KeyError:
                rejections.append(Rejection(signal, "strategy_not_registered"))
                continue
            policy = regime_by_strategy.get(signal.strategy_id)
            if policy and not policy.allow_new:
                rejections.append(Rejection(signal, "blocked_by_regime:" + policy.label))
                continue
            if len(held_codes) >= self.max_positions:
                rejections.append(Rejection(signal, "max_positions"))
                continue
            limit = metadata.risk_profile.get("max_positions", self.max_positions_per_strategy)
            if counts.get(signal.strategy_id, 0) >= min(limit, self.max_positions_per_strategy):
                rejections.append(Rejection(signal, "strategy_position_limit"))
                continue

            quote = (batch.snapshot.features or {}).get(signal.ts_code, {})
            if (quote.get("suspended") or quote.get("is_limit_up") or quote.get("is_one_word")
                    or quote.get("stale") or quote.get("vol") == 0):
                rejections.append(Rejection(signal, "not_tradable"))
                continue
            entry = quote.get("close") or signal.entry_price or prices.get(signal.ts_code)
            if entry is None or float(entry) <= 0:
                rejections.append(Rejection(signal, "missing_entry_price"))
                continue
            if signal.stop_price is None or float(signal.stop_price) <= 0:
                rejections.append(Rejection(signal, "missing_stop_price"))
                continue

            sleeve_id = signal.sleeve_id or signal.strategy_id
            sleeve = self.sleeves.get(sleeve_id)
            if sleeve is None and signal.strategy_id in self.sleeves:
                # 独立研究按策略 ID 寻址，成交仍保留原始 sleeve_id。
                sleeve = self.sleeves[signal.strategy_id]
                sleeve_cash.setdefault(sleeve_id, sleeve.cash)
            if self.sleeves and (not sleeve or sleeve.strategy_id != signal.strategy_id):
                rejections.append(Rejection(signal, "invalid_sleeve"))
                continue
            if sleeve and counts.get(signal.strategy_id, 0) >= sleeve.max_positions:
                rejections.append(Rejection(signal, "strategy_position_limit"))
                continue
            # 账户承担单笔风险，策略预算只约束累计市值。旧策略可按原口径复现。
            account_sizing = metadata.risk_profile.get("account_sizing", False)
            sleeve_nav = float(sleeve.nav) if sleeve else equity
            sizing_equity = equity if account_sizing else sleeve_nav
            sizing_cash = sleeve_cash.get(sleeve_id, cash) if sleeve is not None else cash
            sizing_floor = 0 if account_sizing else sizing_equity * self.cash_buffer_pct
            cap = min(self.max_gross_exposure, exposure_cap if exposure_cap is not None else 1.0)
            sleeve_cap = policy.exposure_cap if policy else 1.0
            if not sleeve:
                cap = min(cap, sleeve_cap)
            multiplier = size_multiplier * (policy.size_multiplier if policy else 1.0)
            risk_pct = (
                float(sleeve.risk_budget_pct) if sleeve is not None
                else float(metadata.risk_profile.get("risk_per_trade_pct", 0.005))
            )
            sector = sectors.get(signal.ts_code, "unknown")
            if sector_counts.get(sector, 0) >= self.max_sector_positions:
                rejections.append(Rejection(signal, "max_sector_positions"))
                continue
            correlated = sum(
                1 for code in held_codes
                if pair_corr(signal.ts_code, code) >= self.correlation_threshold
            )
            if correlated >= self.max_correlated_positions:
                rejections.append(Rejection(signal, "max_correlated_positions"))
                continue
            result = self.sizer.size(
                SizeRequest(
                    equity=sizing_equity,
                    entry_price=float(entry),
                    stop_price=float(signal.stop_price),
                    sector_exposure=sector_exposure.get(sector, 0.0) if not sleeve else 0.0,
                    total_exposure=gross if not sleeve else 0.0,
                ),
                SizingConfig(
                    risk_per_trade_pct=risk_pct * portfolio.get("risk_multiplier", 1.0),
                    max_position_pct=float(metadata.risk_profile.get("max_position_pct", 0.20)),
                    max_gross_exposure=1.0 if sleeve else cap,
                ),
            )
            gap_risk_pct = float(signal.evidence.get("overnight_gap_risk_pct", 0) or 0)
            gap_factor = 1.0 / (1.0 + max(0.0, gap_risk_pct) / 100.0)
            qty = self._lot(result.shares * float(multiplier) * gap_factor)
            if sleeve:
                remaining = min(equity * cap - gross,
                                equity * 0.30 - sector_exposure.get(sector, 0.0),
                                sleeve_nav * sleeve_cap - sleeve_used.get(sleeve_id, 0))
                qty = min(qty, self._lot(max(0, remaining) / entry))
            else:
                qty = min(qty, self._lot(max(0, equity * cap - gross) / entry))
            if account_sizing:
                # 整手向下取整，买入成本也必须在剩余预算内。
                available = min(sizing_cash, cash - equity * self.cash_buffer_pct)
                qty = min(qty, self._lot(max(0, available) / entry))
                if qty and qty * entry + cost(entry, qty) > available:
                    qty -= self.lot_size
            if not result.approved or qty <= 0:
                rejections.append(Rejection(signal, "; ".join(result.reasons) if result.reasons else f"size_binding={result.binding}"))
                continue
            ceiling = metadata.risk_profile.get("max_round_trip_pct")
            if ceiling is not None:
                quote_cost = portfolio.get("round_trip_pct")
                if quote_cost is None:
                    rejections.append(Rejection(signal, "missing_fee_model"))
                    continue
                rate = quote_cost(entry, qty)
                if not 0 <= rate <= ceiling:
                    rejections.append(Rejection(signal, f"round_trip_cost:{rate:.4f}%>{ceiling:.4f}%"))
                    continue
            notional = qty * float(entry)
            debit = notional + cost(entry, qty)
            if sizing_cash - debit < sizing_floor or cash - debit < equity * self.cash_buffer_pct:
                rejections.append(Rejection(signal, "cash_exhausted"))
                continue
            new_heat = heat + max(0.0, float(entry) - float(signal.stop_price)) * qty
            if equity > 0 and new_heat / equity > self.max_portfolio_heat_pct:
                rejections.append(Rejection(signal, "max_portfolio_heat"))
                continue

            intent = OrderIntent(
                intent_id=f"{batch.trade_date}-{signal.strategy_id}-{signal.ts_code}-buy",
                strategy_id=signal.strategy_id,
                sleeve_id=sleeve_id,
                ts_code=signal.ts_code,
                side="buy",
                qty=qty,
                price=float(entry),
                as_of=signal.as_of,
                reason=signal.reason or "signal",
                idempotency_key=f"{batch.trade_date}:{signal.strategy_id}:{signal.ts_code}:buy",
            )
            intents.append(intent)
            held_codes.add(signal.ts_code)
            counts[signal.strategy_id] = counts.get(signal.strategy_id, 0) + 1
            cash -= debit
            sleeve_cash[sleeve_id] = sizing_cash - debit
            sleeve_used[sleeve_id] = sleeve_used.get(sleeve_id, 0) + notional
            gross += notional
            heat = new_heat
            sector_exposure[sector] = sector_exposure.get(sector, 0.0) + notional
            sector_counts[sector] = sector_counts.get(sector, 0) + 1

        return AllocationResult(intents=intents, rejections=rejections)


class ExecuteOrders:
    def __init__(self, broker: BrokerPort):
        self.broker = broker

    def run(self, intents: Iterable[OrderIntent]) -> ExecutionResult:
        executions: List[ExecutionRecord] = []
        failures: List[Dict[str, str]] = []
        for intent in intents:
            try:
                order_id = self.broker.submit(intent)
                executions.append(ExecutionRecord(intent=intent, order_id=order_id))
            except Exception as exc:  # noqa: BLE001
                failures.append({
                    "stage": "execution", "intent_id": intent.intent_id,
                    "ts_code": intent.ts_code, "error": str(exc),
                })
        return ExecutionResult(executions=executions, failures=failures)


class ProduceReports:
    def __init__(self, notifier: Optional[NotifierPort] = None):
        self.notifier = notifier

    def run(self, result: CycleResult) -> str:
        text = render_cycle_report(result)
        if self.notifier is not None:
            try:
                self.notifier.send(text)
            except Exception:  # noqa: BLE001
                pass
        return text


def render_cycle_report(result: CycleResult) -> str:
    lines = [f"# 交易循环 {result.trade_date}", ""]
    if result.blocked_by_data:
        lines.append("- 状态: BLOCKED_BY_DATA（禁止新开仓）")
    lines.append(f"- 信号: {len(result.signals)}")
    lines.append(f"- 订单意向: {len(result.intents)}")
    lines.append(f"- 已提交: {len(result.executions)}")
    if result.failures:
        lines.append("- 失败:")
        for failure in result.failures:
            lines.append(f"  - {failure}")
    return "\n".join(lines) + "\n"


class RunDailyCycle:
    def __init__(
        self,
        market_data: MarketDataPort,
        registry: StrategyRegistry,
        broker: BrokerPort,
        ledger: LedgerPort,
        clock,
        notifier: Optional[NotifierPort] = None,
        event_bus: Optional[EventBus] = None,
        report: bool = True,
        execution_enabled: bool = True,
    ):
        self.market_data = market_data
        self.registry = registry
        self.broker = broker
        self.ledger = ledger
        self.clock = clock
        self.event_bus = event_bus or EventBus()
        self.report_enabled = report
        self.execution_enabled = execution_enabled
        self.generate = GenerateSignals(registry, self.event_bus)
        self.review = ReviewPositions(registry)
        self.allocate = AllocateCapital(registry)
        self.execute = ExecuteOrders(broker)
        self.report = ProduceReports(notifier)

    def run(
        self,
        trade_date: Optional[str] = None,
        audit: Optional[DataAudit] = None,
        regime_decision: Optional[Any] = None,
    ) -> CycleResult:
        date = trade_date or self.clock.today()
        snapshot = self.market_data.snapshot(date, self.clock.now_iso())
        equity = self.ledger.equity()
        cash_attr = getattr(self.ledger, "cash", None)
        cash = float(cash_attr()) if callable(cash_attr) else (
            float(cash_attr) if cash_attr is not None else equity
        )
        portfolio = {
            "equity": equity,
            "cash": cash,
            "positions": self.ledger.positions(),
        }
        batch = self.generate.run(snapshot, portfolio)
        reviews = self.review.run(portfolio["positions"], snapshot)
        blocked = bool(audit and audit.blocked_by_data)
        regime_blocked = bool(regime_decision is not None and not regime_decision.allow_new)
        multiplier = float(getattr(regime_decision, "size_multiplier", 1.0)) if regime_decision else 1.0
        cap = getattr(regime_decision, "exposure_cap", None) if regime_decision else None
        allocation = self.allocate.run(
            batch, portfolio,
            allow_new_risk=not blocked and not regime_blocked,
            block_reason="blocked_by_data" if blocked else "blocked_by_regime",
            size_multiplier=multiplier,
            exposure_cap=cap,
        )
        if self.execution_enabled:
            execution = self.execute.run(allocation.intents)
        else:
            execution = ExecutionResult()
        failures = list(batch.failures) + list(execution.failures)
        for rejection in allocation.rejections:
            failures.append({
                "stage": "allocation", "ts_code": rejection.signal.ts_code,
                "strategy_id": rejection.signal.strategy_id,
                "error": rejection.reason,
            })
        result = CycleResult(
            trade_date=date,
            snapshot=snapshot,
            signals=batch.signals,
            reviews=reviews,
            intents=allocation.intents,
            executions=execution.executions,
            failures=failures,
            blocked_by_data=blocked,
        )
        if self.report_enabled:
            text = self.report.run(result)
            result = CycleResult(
                trade_date=result.trade_date,
                snapshot=result.snapshot,
                signals=result.signals,
                reviews=result.reviews,
                intents=result.intents,
                executions=result.executions,
                failures=result.failures,
                blocked_by_data=result.blocked_by_data,
                report=text,
            )
        self.event_bus.publish(Event("CycleCompleted", {
            "trade_date": date,
            "signals": len(result.signals),
            "intents": len(result.intents),
            "executions": len(result.executions),
            "blocked_by_data": blocked,
        }))
        return result


class RunBacktest:
    """组合回测骨架：逐日调用同一 RunDailyCycle，执行由 backtest adapter 接管。"""

    def __init__(self, cycle: RunDailyCycle):
        self.cycle = cycle

    def run(self, dates: Sequence[str]) -> List[CycleResult]:
        return [self.cycle.run(trade_date=date) for date in dates]
