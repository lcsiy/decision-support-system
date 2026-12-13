#!/usr/bin/env python3
"""多策略交易平台 CLI 入口（默认 paper：决策参考 + 模拟成交落 SQLite v3 账本）。

使用方式:
  python -m dss.platform_cli run                     # 每日运行（参考信号 + 模拟落账本）
  python -m dss.platform_cli run --dry-run           # 试运行（只报告不写账本）
  python -m dss.platform_cli run --date 20261207     # 指定交易日运行
  python -m dss.platform_cli pool                    # 查看当前多策略持仓
  python -m dss.platform_cli history                 # 查看平仓记录与分策略绩效
  python -m dss.platform_cli status                  # 查看运行模式/策略清单/账本摘要
  python -m dss.platform_cli export-legacy           # 只读导出旧 swing_pool.json
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
from datetime import datetime
from dataclasses import asdict, replace
from pathlib import Path
from uuid import uuid4
from typing import Any, Dict, List, Optional, Sequence, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dss.adapters.platform_market_data import PlatformMarketDataAdapter
from dss.adapters.sim_broker import SimBroker
from dss.application.order_service import OrderService
from dss.adapters.sqlite_ledger import SqliteLedgerAdapter
from dss.application.use_cases import ReviewPositions
from dss.application.session import capital_sleeves, marked_portfolio, review_snapshot
from dss.application.regime_service import strategy_decisions
from dss.bootstrap import build_platform
from dss.config import Config
from dss.controls.trading_guard import TradingGuard
from dss.data_layer.batch_client import TushareBatchClient
from dss.data_layer.data_status import DataUnavailable
from dss.data_layer.trading_calendar import TradeCalendar, normalize_date
from dss.data_layer.warehouse import Warehouse
from dss.decision_core.swing_pool import SwingPool
from dss.domain.models import MarketSnapshot, OrderIntent, Signal, SignalAction, Trade
from dss.governance.monitoring import Alert, write_alerts
from dss.kernel.config import ConfigSnapshot, StrategyManifest, load_manifests
from dss.kernel.registry import StrategyRegistry
from dss.ledger.fees import FeeModel
from dss.performance.metrics import PerformanceEngine, balances_match, adjustment_value
from dss.performance.identity import identity
from dss.performance.observations import record_observation

DEFAULT_MANIFEST_PATH = _PROJECT_ROOT / "config" / "strategies.json"


class _StaticSnapshotAdapter:
    """将已构建好的 MarketSnapshot 交给 TradingKernel，避免重复读仓。"""

    def __init__(self, snap: MarketSnapshot):
        self._snap = snap

    def snapshot(self, trade_date: str, as_of: str, codes: Optional[Sequence[str]] = None) -> MarketSnapshot:
        return self._snap

    def realtime_quotes(self, codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        return {}

    def realtime_breadth(self, trade_date: str, codes: Optional[Sequence[str]] = None, min_coverage: int = 1000):
        raise DataUnavailable("realtime_breadth", "static snapshot adapter")

    def daily_history(self, ts_code: str, start_date: str, end_date: str):
        return []


def _instantiate_strategy(class_path: str) -> Any:
    if ":" in class_path:
        module_name, cls_name = class_path.split(":", 1)
    else:
        module_name, cls_name = class_path.rsplit(".", 1)
    module = importlib.import_module(module_name)
    cls = getattr(module, cls_name)
    return cls()


def load_strategy_registry(
    manifest_path: Optional[str | Path] = None,
) -> Tuple[StrategyRegistry, List[StrategyManifest], str]:
    path = Path(manifest_path or DEFAULT_MANIFEST_PATH)
    manifests = load_manifests(path)
    registry = StrategyRegistry()
    for manifest in manifests:
        strategy = _instantiate_strategy(manifest.class_path)
        profile = dict(strategy.metadata.risk_profile)
        if "risk_per_trade_pct" in manifest.config:
            profile["risk_per_trade_pct"] = float(manifest.config["risk_per_trade_pct"])
        if "max_round_trip_pct" in manifest.config:
            ceiling = float(manifest.config["max_round_trip_pct"])
            if not 0 < ceiling <= 1:
                raise ValueError("往返成本上限应为百分数 (0, 1]")
            profile.update(account_sizing=True, max_round_trip_pct=ceiling)
        if "allocation" in manifest.config:
            profile["allocation"] = str(manifest.config["allocation"])
            if profile["allocation"] == "active-short" and not profile.get("max_round_trip_pct"):
                raise ValueError("主动短线必须设置往返成本上限")
        if "max_positions" in manifest.config:
            slots = manifest.config["max_positions"]
            if profile.get("allocation") != "active-short" or type(slots) is not int or not 1 <= slots <= 5:
                raise ValueError("主动短线策略持仓数须为 1 到 5 的整数")
            profile["max_positions"] = slots
        weight = float(manifest.config.get("capital_weight", strategy.metadata.capital_weight))
        if "capital_weight" in manifest.config and not 0 < weight <= 1:
            raise ValueError("资金权重须在 (0, 1]")
        strategy.metadata = replace(strategy.metadata, risk_profile=profile, capital_weight=weight)
        budget = getattr(strategy, "budget", None)
        if budget:
            budget.max_per_day = int(manifest.config.get("max_per_day", budget.max_per_day))
            budget.cooldown_days = int(manifest.config.get("cooldown_days", budget.cooldown_days))
            if budget.cooldown_days < 0 or budget.max_per_day < 1:
                raise ValueError(f"{manifest.strategy_id} 信号预算非法")
        registry.register_from_manifest(strategy, manifest)
    registry.validate_manifests(manifests)
    snapshot = ConfigSnapshot({"strategies": [m.to_dict() for m in manifests]})
    return registry, manifests, snapshot.digest


def _sessions(adapter, ledger, date):
    if hasattr(adapter, "sessions"):
        days = adapter.sessions(date)
    else:
        days = [r[0] for r in ledger.conn.execute(
            "SELECT snapshot_date FROM equity_snapshots WHERE snapshot_date<=?", (date,))]
    return sorted({day for day in days if day <= date} | {date})


def _render_daily_markdown(payload: Dict[str, Any]) -> str:
    trade_date = payload["trade_date"]
    mode = payload["mode"]
    persisted = payload["persisted"]
    regime = payload.get("regime", {})
    lines = [
        f"# 多策略平台每日决策参考 — {trade_date}",
        "",
        f"- 运行模式: `{mode}` | 落账本: `{'是' if persisted else '否 (dry-run/只读)'}` | 数据源: `{payload.get('data_source', 'unknown')}`",
        f"- 配置哈希: `{payload.get('config_hash', '')[:16]}` | 启用策略: {', '.join(payload.get('enabled_strategies', [])) or '无'}",
        f"- 运行版本: `{payload.get('run_id', '')[:16]}`",
        f"- 市场状态: regime=`{regime.get('regime', 'unknown')}` | 战略分=`{regime.get('strategic_score', 0)}` | 宽度=`{regime.get('breadth_today', 0)}` | data_complete=`{regime.get('data_complete', False)}`",
    ]
    if payload.get("performance_error"):
        lines.append(f"- 绩效观察未完成，交易指令不变。{payload['performance_error']}")
    if payload.get("run_kind") == "backfill":
        lines.append("- 历史补跑，单独标记，不作为当时的实时成交证据。")
    if payload.get("risk_multiplier", 1) < 1:
        lines.append("- 风控恢复期，新开仓风险预算减半。")
    if "daily_fills" in payload:
        lines.append(f"- 当日累计成交 {len(payload['daily_fills'])} 笔，以下买卖仅为本次新增指令。")
    if payload.get("risk_pause"):
        action = "回测诊断组记录触发原因，继续交易" if payload.get("risk_observation_only") else "风控暂停新增仓位，仍复核卖出"
        lines.append(f"- {action}。{payload['risk_pause']}")
    if payload.get("blocked_by_data"):
        lines.append(f"- ⚠️ 数据阻断: `{payload.get('data_error', 'DataUnavailable')}`（禁止新开仓）")

    sells = payload.get("sells", [])
    lines.extend(["", "## 1. 卖出 / 退出决策", ""])
    if sells:
        lines.append("| 策略 | 代码 | 名称 | 数量 | 买入价 | 卖出价 | 预估盈亏% | 原因 | 状态 |")
        lines.append("|---|---|---|---:|---:|---:|---:|---|---|")
        for s in sells:
            lines.append(
                f"| {s['strategy_id']} | {s['ts_code']} | {s.get('name', '')} | {s['qty']} "
                f"| {s['entry_price']:.2f} | {s['exit_price']:.2f} | {s['pnl_pct']:+.2f}% "
                f"| {s['reason']} | {s['status']} |"
            )
    else:
        lines.append("- 无卖出信号")

    buys = payload.get("buys", [])
    lines.extend(["", "## 2. 新开仓参考建议（买入）", ""])
    if buys:
        lines.append("| 策略 | Sleeve | 代码 | 名称 | 建议股数 | 参考价 | 预计往返成本 | 止损价 | 目标价 | 理由 |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|---|")
        for b in buys:
            stop = f"{b['stop_price']:.2f}" if b.get("stop_price") else "-"
            target = f"{b['target_price']:.2f}" if b.get("target_price") else "-"
            lines.append(
                f"| {b['strategy_id']} | {b['sleeve_id']} | {b['ts_code']} | {b.get('name', '')} "
                f"| {b['qty']} | {b['price']:.2f} | {b['round_trip_pct']:.3f}% | {stop} | {target} | {b.get('reason', '')} |"
            )
    else:
        lines.append("- 无新开仓建议")

    positions = payload.get("open_positions", [])
    lines.extend(["", "## 3. 当前模拟持仓（账本 v3）", ""])
    if positions:
        lines.append("| 策略 | Sleeve | 代码 | 买入日 | 股数 | 成本价 | 现价 | 浮盈% | 止损价 |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|")
        for p in positions:
            stop = f"{p['stop_price']:.2f}" if p.get("stop_price") else "-"
            lines.append(
                f"| {p['strategy_id']} | {p['sleeve_id']} | {p['ts_code']} | {p['entry_date']} "
                f"| {p['qty']} | {p['entry_price']:.2f} | {p['mark_price']:.2f} "
                f"| {p['unrealized_pct']:+.2f}% | {stop} |"
            )
    else:
        lines.append("- 当前空仓")

    acct = payload.get("account", {})
    lines.extend([
        "",
        "## 4. 账户与绩效摘要",
        "",
        f"- 权益: `{acct.get('equity', 0):,.2f}` | 现金: `{acct.get('cash', 0):,.2f}` | 持仓市值: `{acct.get('gross_exposure', 0):,.2f}`",
        f"- 已实现净盈亏: `{acct.get('realized_pnl', 0):+,.2f}` | 未实现浮盈: `{acct.get('unrealized_pnl', 0):+,.2f}`",
    ])
    perf = payload.get("performance", {})
    lines.append(f"- 账户累计收益 {perf.get('return_pct', 0):+.3f}% | 最大回撤 {perf.get('max_drawdown_pct', 0):.2f}%")
    by_strategy = payload.get("by_strategy_metrics", {})
    if by_strategy:
        lines.append("")
        for sid, m in sorted(by_strategy.items()):
            lines.append(
                f"- `{sid}`: 净盈亏 {m.get('net_pnl', 0):+,.2f} 元 | 笔数 {m.get('count', 0)} | 胜率 {m.get('win_rate', 0):.2f}% | "
                f"单笔期望 {m.get('avg_pnl_pct', 0):+.2f}% | 最大回撤 {m.get('max_drawdown_pct', 0):.2f}%"
            )

    failures = payload.get("failures", [])
    if failures:
        lines.extend(["", "## 5. 风控拦截 / 过滤摘要", ""])
        for f in failures[:15]:
            lines.append(f"- `{f.get('stage', 'unknown')}` {f.get('strategy_id', '')} {f.get('ts_code', '')}: {f.get('error', '')}")
        if len(failures) > 15:
            lines.append(f"- ... 共 {len(failures)} 条拦截记录")

    lines.append("")
    lines.append("> 注：当前未接入真实券商自动下单，本报告用于人工交易参考；`paper` 模式下已将模拟成交与持仓持久化至 `data/decisions.db` 供每日复盘迭代。")
    return "\n".join(lines) + "\n"


def run_platform_daily(
    *,
    trade_date: Optional[str] = None,
    dry_run: bool = False,
    mode: Optional[str] = None,
    sync: bool = True,
    manifest_path: Optional[str | Path] = None,
    db_path: Optional[str | Path] = None,
    warehouse_path: Optional[str | Path] = None,
    report_dir: Optional[str | Path] = None,
    market_data: Optional[Any] = None,
    initial_equity: Optional[float] = None,
    fee_model: Optional[FeeModel] = None,
    replay=None,
) -> Dict[str, Any]:
    """执行一次多策略平台日度循环，产出参考报告并按模式持久化模拟成交到账本 v3。"""
    registry, manifests, cfg_digest = load_strategy_registry(manifest_path)
    if replay is not None:
        if (not db_path or not report_dir or market_data is None
                or Path(db_path).resolve() == Path(Config.DB_PATH).resolve()
                or Path(report_dir).resolve() == Path(Config.REPORT_DIR).resolve()):
            raise ValueError("回放必须使用独立账本、报告目录和行情源")
        if replay.registry:
            registry = replay.registry
    effective_mode = (mode if mode is not None else Config.TRADING_MODE or "paper").strip().lower()
    guard = TradingGuard(mode=effective_mode)
    kill_active = guard.kill_switch_active() if replay is None else False
    persist = (effective_mode == "paper") and (not dry_run) and (not kill_active)

    fees = fee_model or FeeModel()
    ledger = None
    wh_owned: Optional[Warehouse] = None
    adapter = market_data

    try:
        if adapter is None:
            wh_owned = Warehouse(warehouse_path or (Config.DATA_DIR / "warehouse" / "market.db"))
            batch_client = TushareBatchClient(warehouse=wh_owned) if sync else None
            adapter = PlatformMarketDataAdapter(wh_owned, batch_client=batch_client, sync_missing=sync)

        resolved_date = normalize_date(trade_date) if trade_date else datetime.now().strftime("%Y%m%d")
        if trade_date is None and wh_owned is not None and not sync:
            latest = adapter.latest_warehouse_date()
            if latest:
                resolved_date = latest

        audit_dir = Path(report_dir) if replay is not None else Config.AUDIT_DIR
        if replay is None and resolved_date != datetime.now().strftime("%Y%m%d"):
            # 包括 --no-sync 自动取到上一交易日的情况，避免补跑污染日常账户。
            backfill = Config.DATA_DIR / "replays" / resolved_date
            if db_path is None or Path(db_path).resolve() == Path(Config.DB_PATH).resolve():
                db_path = backfill / "ledger.db"
            report_dir = report_dir or backfill
            audit_dir = Path(report_dir)
        ledger = SqliteLedgerAdapter(
            db_path=str(db_path or Config.DB_PATH),
            initial_equity=initial_equity if initial_equity is not None else Config.ACCOUNT_EQUITY,
        )

        blocked_by_data = False
        data_error = ""
        snapshot: Optional[MarketSnapshot] = None
        try:
            as_of = None if isinstance(adapter, PlatformMarketDataAdapter) else datetime.now().isoformat(timespec="seconds")
            snapshot = adapter.snapshot(resolved_date, as_of)
        except DataUnavailable as exc:
            blocked_by_data = True
            data_error = str(exc)
            snapshot = MarketSnapshot(
                as_of=datetime.now().isoformat(timespec="seconds"),
                trade_date=resolved_date,
                source="unavailable",
                adjustment="none",
                is_intraday=False,
                index_state={"regime": "crisis", "strategic_score": 0.0, "data_complete": False},
            )
            write_alerts(
                [Alert("warning", "DATA_UNAVAILABLE", f"关键行情不可用，禁止新开仓: {data_error}")],
                audit_dir / "alerts.jsonl",
            )

        sessions = _sessions(adapter, ledger, resolved_date)
        if snapshot.trade_date != resolved_date or snapshot.index_state.get("data_complete") is False:
            blocked_by_data = True
            data_error = data_error or snapshot.index_state.get("error", "行情日期或完整性异常")
            if snapshot.trade_date != resolved_date:
                snapshot = replace(snapshot, trade_date=resolved_date, features={})
        run_id, definition = identity(manifests, registry, fees, ledger.initial_equity, replay)
        if persist:
            ledger.begin_cycle()
            ledger.bind_version(resolved_date, run_id, definition)
        if persist and ledger.conn.execute(
                "SELECT 1 FROM equity_snapshots WHERE snapshot_date>?", (resolved_date,)).fetchone():
            raise ValueError("不能向已有后续净值的账户回填交易，请使用独立回放账本")
        names = adapter.name_map() if hasattr(adapter, "name_map") else {}
        sectors = adapter.sector_map() if hasattr(adapter, "sector_map") else {}
        features = snapshot.features or {}

        # 1. 先审查现有持仓（卖出优先于新开仓，释放现金）
        open_before = ledger.positions()
        broker = SimBroker()
        sell_service = OrderService(broker)
        cash_before = ledger.cash()
        snapshot = review_snapshot(snapshot, open_before, sessions)
        marks, stale = {}, []
        for pos in open_before:
            quote = features.get(pos.ts_code, {})
            try:
                px = float(quote.get("close"))
            except (ValueError, TypeError, OverflowError):
                px = None
            if quote.get("stale") or px is None or not math.isfinite(px) or px <= 0:
                stale.append(pos.ts_code)
                px = ledger.latest_mark(pos)
            marks[pos.ts_code] = px
        if stale:
            features = dict(features)
            for code in stale:
                features[code] = {**features.get(code, {}), "close": None, "stale": True}
            snapshot = replace(snapshot, features=features)
            blocked_by_data = True
            data_error = data_error or "持仓缺少报价，沿用上次估值 " + ",".join(stale)
        ledger.restore_budgets(registry, resolved_date, sessions)
        ratios = ledger.adjustment_ratios(open_before, features, resolved_date, persist)
        # 风控用衔接后的成本价，成交及原始持仓仍按交易报价与实际买入股数。
        adjusted = {}
        for p in open_before:
            ratio = ratios[p.position_id]
            adjusted[p.position_id] = replace(p, entry_price=p.entry_price / ratio,
                stop_price=p.stop_price / ratio if p.stop_price else None,
                highest_price=p.highest_price / ratio if p.highest_price else None)
        review_runner = ReviewPositions(registry)
        reviews = review_runner.run([p for p in adjusted.values() if p.strategy_id != "manual"], snapshot)
        review_by_pos = {(r.strategy_id, r.ts_code): r for r in reviews}

        sells: List[Dict[str, Any]] = []
        sell_failures = list(review_runner.failures)
        if sell_failures:
            blocked_by_data = True
            data_error = "部分持仓复核失败，请人工核对"
        for pos in open_before:
            feat = features.get(pos.ts_code, {})
            close_px = float(marks[pos.ts_code])
            hold_days = snapshot.index_state["trading_days_map"][pos.position_id]
            if persist:
                # 账本最高价与原始买入价同尺度，复核时统一除以累计衔接比。
                ledger.update_open_position(pos.position_id, close_px * ratios[pos.position_id], hold_days)
            if pos.ts_code in stale:
                continue
            rev = review_by_pos.get((pos.strategy_id, pos.ts_code))
            if rev is not None and rev.action in (SignalAction.SELL, SignalAction.REDUCE):
                if pos.entry_date >= resolved_date:
                    sell_failures.append({
                        "stage": "sell_t_plus_1",
                        "strategy_id": pos.strategy_id,
                        "ts_code": pos.ts_code,
                        "error": "T+1 限制，当日买入不可卖出",
                    })
                    continue
                if (feat.get("suspended") or feat.get("vol") == 0
                        or float(feat.get("pct_chg") or 0) <= (-4.8 if feat.get("is_st") else -9.8)):
                    sell_failures.append({
                        "stage": "sell_tradability",
                        "strategy_id": pos.strategy_id,
                        "ts_code": pos.ts_code,
                        "error": "停牌或跌停无法成交，顺延",
                    })
                    continue
                exit_px = close_px
                fee_info = fees.calculate(exit_px, pos.qty, "sell")
                basis = pos.qty * pos.entry_price + ledger.buy_cost(pos.position_id)
                adjustment = adjustment_value(ratios[pos.position_id], pos.qty, exit_px)
                proceeds = round(exit_px * pos.qty - fee_info["total_fees"] + adjustment, 2)
                pnl_pct = round((proceeds - basis) / basis * 100, 4)
                status_label = "filled_paper" if persist else "advisory_only"
                if persist:
                    submission = sell_service.submit(OrderIntent(
                        f"{resolved_date}-{pos.position_id}-sell", pos.strategy_id, pos.sleeve_id,
                        pos.ts_code, "sell", pos.qty, exit_px, snapshot.as_of, rev.reason,
                    ))
                    if not submission.order_id or submission.error:
                        sell_failures.append({"stage": "execution", "ts_code": pos.ts_code,
                                              "error": submission.error or "卖单未接收"})
                        blocked_by_data = True
                        data_error = "卖单异常，禁止新开仓"
                        continue
                    trade = broker.fill_at_quote(
                        submission.order_id, position_id=pos.position_id, costs=fee_info,
                        trade_id=f"fill-{resolved_date}-{pos.position_id}-sell", date=resolved_date,
                    )
                    ledger.record_fill(
                        trade,
                        reason=rev.reason or "STRATEGY_EXIT",
                        hold_days_trading=hold_days,
                    )
                    ledger.record_decision(
                        decision_id=f"dec-{resolved_date}-{pos.position_id}-sell",
                        trade_date=resolved_date,
                        ts_code=pos.ts_code,
                        strategy_id=pos.strategy_id,
                        sleeve_id=pos.sleeve_id,
                        action="SELL",
                        data_as_of=snapshot.as_of,
                        outputs={"exit_price": exit_px, "reason": rev.reason, "pnl_pct": pnl_pct},
                    )
                sells.append({
                    "position_id": pos.position_id,
                    "strategy_id": pos.strategy_id,
                    "sleeve_id": pos.sleeve_id,
                    "ts_code": pos.ts_code,
                    "name": names.get(pos.ts_code, pos.ts_code),
                    "qty": pos.qty,
                    "entry_price": pos.entry_price,
                    "exit_price": exit_px,
                    "entry_date": pos.entry_date,
                    "net_pnl": round(proceeds - basis, 2),
                    "proceeds": proceeds,
                    "adjustment_pnl": adjustment,
                    "pnl_pct": pnl_pct,
                    "reason": rev.reason or "STRATEGY_EXIT",
                    "status": status_label,
                })

        portfolio = marked_portfolio(list(adjusted.values()), cash_before, marks, sells)
        adjustments = {p.position_id: adjustment_value(ratios[p.position_id], p.qty, marks[p.ts_code])
                       for p in portfolio["positions"]}
        portfolio["equity"] = round(portfolio["equity"] + sum(adjustments.values()), 2)
        portfolio["position_adjustments"] = adjustments
        portfolio["strategy_decisions"] = strategy_decisions(registry, snapshot.index_state)
        portfolio["buy_cost"] = lambda px, qty: fees.calculate(px, qty, "buy")["total_fees"]
        portfolio["round_trip_pct"] = fees.round_trip_pct
        pause = ledger.risk_pause(resolved_date, portfolio["equity"], persist,
                                  [] if persist else [s["net_pnl"] for s in sells],
                                  sessions=sessions,
                                  automatic=(effective_mode == "paper" and not kill_active and
                                             (not replay or not (replay.observe_pause or replay.sticky_pause))),
                                  ready=not blocked_by_data and any(
                                      d.allow_new for d in portfolio["strategy_decisions"].values()))
        portfolio["risk_multiplier"] = ledger.risk_multiplier
        if kill_active:
            pause = "全局停机"
        kernel_mode = effective_mode if persist else "shadow"
        if effective_mode == "live":
            raise NotImplementedError("尚未接入真实券商")
        calendar = TradeCalendar({d: True for d in sessions})
        platform = build_platform(
            kernel_mode,
            registry,
            calendar,
            market_data=_StaticSnapshotAdapter(snapshot),
            broker=broker,
            ledger=ledger,
        )
        sleeve_ids = {m.strategy_id: m.sleeve_id for m in manifests}
        alloc = platform.kernel.allocator
        if replay is not None and replay.registry:
            sleeve_ids = {s.metadata.strategy_id: sleeve_ids.get(s.metadata.strategy_id, s.metadata.strategy_id)
                          for s in registry.enabled()}
            alloc.max_positions_per_strategy = replay.max_positions
        alloc.sleeves = capital_sleeves(registry, sleeve_ids, portfolio,
                                        alloc.cash_buffer_pct, alloc.max_positions_per_strategy)
        run_res = platform.kernel.run_once(
            resolved_date,
            blocked_by_data=blocked_by_data,
            sectors=sectors,
            portfolio_state=portfolio,
            correlation_provider=getattr(adapter, "correlations", None),
            pause_reason="" if replay is not None and replay.observe_pause else pause,
        )

        signal_by_key: Dict[Tuple[str, str], Signal] = {
            (s.strategy_id, s.ts_code): s for s in run_res["signals"]
        }
        buys: List[Dict[str, Any]] = []
        submitted = {item.intent.intent_id: item.order_id for item in run_res["executions"]
                     if item.order_id and not item.duplicate}
        accepted = [i for i in run_res["intents"] if i.intent_id in submitted]
        for intent in (accepted if persist else run_res["intents"]):
            sig = signal_by_key.get((intent.strategy_id, intent.ts_code))
            stop_px = sig.stop_price if sig is not None else round(intent.price * 0.95, 2)
            target_px = sig.target_price if sig is not None else None
            status_label = "filled_paper" if persist else "advisory_only"
            if persist:
                fee_info = fees.calculate(intent.price, intent.qty, "buy")
                pos_id = f"pos-{resolved_date}-{intent.strategy_id}-{intent.ts_code}"
                trade = broker.fill_at_quote(
                    submitted[intent.intent_id], position_id=pos_id, costs=fee_info,
                    trade_id=f"fill-{resolved_date}-{intent.strategy_id}-{intent.ts_code}-buy",
                    date=resolved_date,
                )
                ledger.record_fill(
                    trade,
                    stop_price=stop_px,
                    target_price=target_px,
                    reason=intent.reason,
                )
                ledger.record_decision(
                    decision_id=f"dec-{resolved_date}-{intent.strategy_id}-{intent.ts_code}-buy",
                    trade_date=resolved_date,
                    ts_code=intent.ts_code,
                    strategy_id=intent.strategy_id,
                    sleeve_id=intent.sleeve_id,
                    action="BUY",
                    data_as_of=snapshot.as_of,
                    outputs={
                        "price": intent.price,
                        "qty": intent.qty,
                        "stop_price": stop_px,
                        "target_price": target_px,
                        "reason": intent.reason,
                        "evidence": sig.evidence if sig else {},
                    },
                )
            buys.append({
                "strategy_id": intent.strategy_id,
                "sleeve_id": intent.sleeve_id,
                "ts_code": intent.ts_code,
                "name": names.get(intent.ts_code, intent.ts_code),
                "sector": sectors.get(intent.ts_code, "unknown"),
                "qty": intent.qty,
                "price": intent.price,
                "round_trip_pct": round(fees.round_trip_pct(intent.price, intent.qty), 4),
                "stop_price": stop_px,
                "target_price": target_px,
                "reason": intent.reason,
                "status": status_label,
                "evidence": sig.evidence if sig else {},
            })

        # 3. 盘后市值重估与净值快照持久化
        open_after = ledger.positions()
        cash_after = ledger.cash()
        gross_exposure = 0.0
        unrealized_pnl = 0.0
        open_rows: List[Dict[str, Any]] = []
        for pos in open_after:
            feat = features.get(pos.ts_code, {})
            mark_px = float(marks.get(pos.ts_code) or feat.get("close") or pos.entry_price)
            ratio = ratios.get(pos.position_id, 1.)
            adjustment = adjustment_value(ratio, pos.qty, mark_px)
            mv = mark_px * pos.qty + adjustment
            gross_exposure += mv
            basis = pos.entry_price * pos.qty + ledger.buy_cost(pos.position_id)
            u_pnl = mv - basis
            unrealized_pnl += u_pnl
            u_pct = round(u_pnl / basis * 100, 2)
            open_rows.append({
                "position_id": pos.position_id,
                "strategy_id": pos.strategy_id,
                "sleeve_id": pos.sleeve_id,
                "ts_code": pos.ts_code,
                "name": names.get(pos.ts_code, pos.ts_code),
                "entry_date": pos.entry_date,
                "qty": pos.qty,
                "entry_price": pos.entry_price,
                "mark_price": mark_px,
                "stale": pos.ts_code in stale,
                "net_pnl": round(u_pnl, 2),
                "held_sessions": snapshot.index_state["trading_days_map"].get(pos.position_id, 0),
                "stop_price": pos.stop_price / ratio if pos.stop_price else None,
                "adjustment_pnl": adjustment, "equivalent_qty": pos.qty * ratio,
                "unrealized_pct": u_pct,
            })

        realized_pnl = ledger.realized_pnl(include_legacy=False)
        equity_after = round(cash_after + gross_exposure, 2)
        if persist:
            expected = ledger.initial_equity + realized_pnl + unrealized_pnl
            if not balances_match(expected, equity_after):
                raise ValueError("成交现金流与账户盈亏不一致，检查初始本金和账本")
            ledger.record_daily_state(resolved_date, run_res["signals"] if not blocked_by_data else [], open_rows, {
                sl.strategy_id: ledger.initial_equity * (1 - alloc.cash_buffer_pct) * sl.capital_weight
                for sl in alloc.sleeves.values()
            })
            ledger.record_equity_snapshot(
                resolved_date,
                equity=equity_after,
                cash=cash_after,
                gross_exposure=gross_exposure,
                realized_pnl=realized_pnl,
                unrealized_pnl=unrealized_pnl,
                benchmark_close=snapshot.index_state.get("benchmark_close"),
            )

        perf = PerformanceEngine().from_ledger_by_strategy(ledger.conn, initial_equity=ledger.initial_equity)
        if persist:
            attributed = sum(v.metrics.get("net_pnl", 0) for v in perf.by_strategy.values())
            if not balances_match(attributed + ledger.initial_equity, equity_after):
                raise ValueError("分策略净盈亏与账户权益不一致")
        by_strategy_metrics = {
            sid: rep.metrics for sid, rep in perf.by_strategy.items()
        }

        regime_summary = {
            k: v for k, v in (snapshot.index_state or {}).items()
            if k not in ("snapshot", "trading_days_map")
        }
        payload: Dict[str, Any] = {
            "trade_date": resolved_date,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "mode": effective_mode,
            "persisted": persist,
            "kill_switch_active": kill_active,
            "risk_pause": pause,
            "risk_multiplier": ledger.risk_multiplier,
            "risk_observation_only": bool(replay and replay.observe_pause),
            "data_as_of": snapshot.as_of,
            "run_kind": ("replay" if replay else "backfill" if resolved_date != datetime.now().strftime("%Y%m%d")
                         else "intraday" if snapshot.is_intraday else "close"),
            "quote_time": snapshot.breadth.get("quote_time"),
            "quote_coverage": snapshot.breadth.get("coverage"),
            "quote_coverage_pct": snapshot.breadth.get("coverage_pct"),
            "signals": [asdict(sig) for sig in run_res["signals"]],
            "initial_equity": ledger.initial_equity,
            "sleeve_budgets": {k: round(v.nav, 2) for k, v in alloc.sleeves.items()},
            "correlation_pairs": len(run_res["portfolio"].get("correlations", {})),
            "performance": perf.combined.metrics,
            "config_hash": cfg_digest,
            "run_id": run_id,
            "strategy_versions": definition["enabled"],
            "enabled_strategies": [s.metadata.strategy_id for s in registry.enabled()],
            "data_source": snapshot.source,
            "blocked_by_data": blocked_by_data,
            "data_error": data_error,
            "regime": regime_summary,
            "signals_count": len(run_res["signals"]),
            "sells": sells,
            "buys": buys,
            "open_positions": open_rows,
            "failures": sell_failures + list(run_res["failures"]),
            "account": {
                "equity": equity_after,
                "cash": cash_after,
                "gross_exposure": round(gross_exposure, 2),
                "realized_pnl": realized_pnl,
                "unrealized_pnl": round(unrealized_pnl, 2),
            },
            "by_strategy_metrics": by_strategy_metrics,
        }

        out_dir = Path(report_dir or Config.REPORT_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        if persist and replay is None:
            payload["daily_fills"] = [dict(r) for r in ledger.conn.execute(
                """SELECT ts_code, strategy_id, side, fill_price, fill_qty FROM fills
                WHERE replace(substr(fill_time,1,10),'-','')=? ORDER BY rowid""", (resolved_date,))]
        if persist:
            try:
                record_observation(ledger.conn, payload, sessions)
            except (ValueError, TypeError, ArithmeticError) as exc:
                # 观察失败不能撤销合规的模拟成交。交易和净值的强制对账已在上方完成。
                payload["performance_error"] = str(exc)
            audit = dict(payload, features=snapshot.features if replay is None else {},
                         policy={sid: d.to_audit() if hasattr(d.snapshot, "input_hash_payload")
                                 else d.label for sid, d in portfolio["strategy_decisions"].items()})
            if replay is None:
                audit.update(bars=[asdict(bar) for bar in snapshot.bars], breadth=snapshot.breadth)
            ledger.save_snapshot(snapshot, audit)
            ledger.finish_cycle()
            if replay is None and (pause or blocked_by_data):
                alerts = [Alert("critical", "RISK_PAUSE" if pause else "DATA_BLOCKED",
                                pause or data_error, {"trade_date": resolved_date})]
                write_alerts(alerts, audit_dir / "alerts.jsonl")
        md_text = _render_daily_markdown(payload)
        md_path = out_dir / f"platform_daily_{resolved_date}.md"
        json_path = out_dir / f"platform_daily_{resolved_date}.json"
        if json_path.exists() and json.loads(json_path.read_text(encoding="utf-8")).get("persisted"):
            suffix = datetime.now().strftime("%H%M%S%f") + "_" + uuid4().hex[:8]
            md_path = out_dir / f"attempt_{resolved_date}_{suffix}.md"
            json_path = md_path.with_suffix(".json")
        md_path.write_text(md_text, encoding="utf-8")
        content = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
        json_path.write_text(content, encoding="utf-8")
        if persist and replay is None:
            latest = out_dir / f"platform_latest_{resolved_date}.json"
            temporary = latest.with_suffix(f".{uuid4().hex}.tmp")
            try:
                temporary.write_text(content, encoding="utf-8")
                temporary.replace(latest)
            finally:
                temporary.unlink(missing_ok=True)
        payload["report_md"] = str(md_path)
        payload["report_json"] = str(json_path)
        payload["markdown"] = md_text
        return payload
    finally:
        if ledger is not None:
            ledger.close()
        if wh_owned is not None:
            wh_owned.close()


def cmd_run(args: argparse.Namespace) -> int:
    payload = run_platform_daily(
        trade_date=getattr(args, "date", None),
        dry_run=bool(getattr(args, "dry_run", False)),
        mode=getattr(args, "mode", None),
        sync=not bool(getattr(args, "no_sync", False)),
        manifest_path=getattr(args, "manifest", None),
        db_path=getattr(args, "db", None),
        warehouse_path=getattr(args, "warehouse", None),
    )
    if getattr(args, "json", False):
        out = {k: v for k, v in payload.items() if k != "markdown"}
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    else:
        print(payload["markdown"])
        print(f"Report MD:   {payload['report_md']}")
        print(f"Report JSON: {payload['report_json']}")
    return 0


def cmd_pool(args: argparse.Namespace) -> int:
    ledger = SqliteLedgerAdapter(
        db_path=str(getattr(args, "db", None) or Config.DB_PATH),
        initial_equity=Config.ACCOUNT_EQUITY,
    )
    try:
        positions = ledger.positions()
        print(f"=== 多策略平台当前持仓（共 {len(positions)} 只） ===")
        print(f"权益: {ledger.equity():,.2f} | 现金: {ledger.cash():,.2f}")
        if not positions:
            print("（空仓）")
            return 0
        for p in positions:
            stop = f"{p.stop_price:.2f}" if p.stop_price else "-"
            print(
                f"  [{p.strategy_id}/{p.sleeve_id}] {p.ts_code}  "
                f"买入日={p.entry_date}  股数={p.qty}  成本={p.entry_price:.2f}  止损={stop}"
            )
        return 0
    finally:
        ledger.close()


def cmd_history(args: argparse.Namespace) -> int:
    ledger = SqliteLedgerAdapter(
        db_path=str(getattr(args, "db", None) or Config.DB_PATH),
        initial_equity=Config.ACCOUNT_EQUITY,
    )
    try:
        include_legacy = bool(getattr(args, "include_legacy", False))
        rows = ledger.closed_positions(limit=int(getattr(args, "limit", 50) or 50), include_legacy=include_legacy)
        perf = PerformanceEngine().from_ledger_by_strategy(ledger.conn, initial_equity=ledger.initial_equity)
        print(f"=== 多策略平台交易历史（显示最近 {len(rows)} 笔） ===")
        for sid, rep in sorted(perf.by_strategy.items()):
            m = rep.metrics
            print(
                f"  策略 {sid}: 笔数={m['count']} 胜率={m['win_rate']:.2f}% "
                f"期望={m['avg_pnl_pct']:+.2f}% 最大回撤={m['max_drawdown_pct']:.2f}%"
            )
        print("---")
        for r in rows:
            label = "归档 " if r.get("archived") else ""
            print(
                f"  {label}[{r['strategy_id']}] {r['ts_code']} {r['entry_date']}→{r['exit_date']} "
                f"{r['entry_price']:.2f}→{r['exit_price']:.2f} ({r['pnl_pct']:+.2f}%)"
            )
        return 0
    finally:
        ledger.close()


def cmd_status(args: argparse.Namespace) -> int:
    registry, manifests, digest = load_strategy_registry(getattr(args, "manifest", None))
    guard = TradingGuard()
    ledger = SqliteLedgerAdapter(
        db_path=str(getattr(args, "db", None) or Config.DB_PATH),
        initial_equity=Config.ACCOUNT_EQUITY,
    )
    try:
        status = {
            "mode": guard.mode,
            "risk_pause": ledger.risk_pause(datetime.now().strftime("%Y%m%d"), ledger.equity()),
            "kill_switch": guard.kill_switch_status(),
            "config_hash": digest,
            "enabled_strategies": [m.strategy_id for m in manifests if m.enabled],
            "disabled_strategies": [m.strategy_id for m in manifests if not m.enabled],
            "open_positions": len(ledger.positions()),
            "equity": ledger.equity(),
            "cash": ledger.cash(),
        }
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0
    finally:
        ledger.close()


def cmd_export_legacy(_args: argparse.Namespace) -> int:
    pool = SwingPool(Config(), read_only=True)
    exported = pool.export_readonly()
    print(json.dumps(exported, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_buy(args: argparse.Namespace) -> int:
    guard = TradingGuard()
    if not guard.allow_new_positions():
        print(
            f"❌ 当前模式={guard.mode}，不允许新开仓"
            f"（kill_switch={guard.kill_switch_active()}）；如需手动记账请设 TRADING_MODE=paper"
        )
        return 1

    code = str(args.code).strip().upper()
    price = float(args.price)
    qty = int(getattr(args, "qty", 100) or 100)
    strategy_id = str(getattr(args, "strategy", None) or "manual").strip().lower()
    sleeve_id = strategy_id
    trade_date = normalize_date(getattr(args, "date", None) or datetime.now().strftime("%Y%m%d"))
    stop_price = round(price * 0.95, 2)

    fees = FeeModel().calculate(price, qty, "buy")
    ledger = SqliteLedgerAdapter(
        db_path=str(getattr(args, "db", None) or Config.DB_PATH),
        initial_equity=Config.ACCOUNT_EQUITY,
    )
    try:
        if ledger.risk_pause(trade_date, ledger.equity(), persist=True):
            print("账户已暂停新增仓位")
            return 1
        pos_id = f"pos-{trade_date}-{strategy_id}-{code}"
        trade = Trade(
            trade_id=f"fill-{trade_date}-{strategy_id}-{code}-buy",
            position_id=pos_id,
            strategy_id=strategy_id,
            sleeve_id=sleeve_id,
            ts_code=code,
            side="buy",
            price=price,
            qty=qty,
            trade_date=trade_date,
            fees=round(fees["total_fees"] - fees["slippage"], 2),
            slippage=fees["slippage"],
        )
        ledger.record_fill(trade, stop_price=stop_price, reason="MANUAL_BUY")
        ledger.record_decision(
            decision_id=f"dec-{trade_date}-{strategy_id}-{code}-buy",
            trade_date=trade_date,
            ts_code=code,
            strategy_id=strategy_id,
            sleeve_id=sleeve_id,
            action="BUY",
            data_as_of=trade_date,
            outputs={"price": price, "qty": qty, "stop_price": stop_price, "source": "manual"},
        )
        print(f"✅ 已在平台账本记录买入 [{strategy_id}] {code} × {qty} @ {price:.2f}（止损参考 {stop_price:.2f}）")
        return 0
    finally:
        ledger.close()


def cmd_sell(args: argparse.Namespace) -> int:
    guard = TradingGuard()
    if not guard.allow_manual_risk_reduction():
        print("❌ kill switch 已启用，禁止下单；如需紧急减仓请先关闭 kill switch 并记录原因")
        return 1

    code = str(args.code).strip().upper()
    price = float(args.price)
    reason = str(getattr(args, "reason", None) or "MANUAL_SELL").strip()
    strategy_filter = getattr(args, "strategy", None)
    trade_date = normalize_date(getattr(args, "date", None) or datetime.now().strftime("%Y%m%d"))

    ledger = SqliteLedgerAdapter(
        db_path=str(getattr(args, "db", None) or Config.DB_PATH),
        initial_equity=Config.ACCOUNT_EQUITY,
    )
    try:
        matches = [
            p for p in ledger.positions()
            if p.ts_code.upper() == code
            and (not strategy_filter or p.strategy_id == strategy_filter)
        ]
        if not matches:
            print(f"⚠️ 平台账本当前无 {code} 的未平仓记录")
            return 1
        for pos in matches:
            fee_info = FeeModel().calculate(price, pos.qty, "sell")
            if pos.entry_date >= trade_date:
                raise ValueError("T+1 当日买入不可卖出")
            basis = pos.entry_price * pos.qty + ledger.buy_cost(pos.position_id)
            pnl_pct = round((price * pos.qty - fee_info["total_fees"] - basis) / basis * 100, 4)
            trade = Trade(
                trade_id=f"fill-{trade_date}-{pos.position_id}-sell",
                position_id=pos.position_id,
                strategy_id=pos.strategy_id,
                sleeve_id=pos.sleeve_id,
                ts_code=pos.ts_code,
                side="sell",
                price=price,
                qty=pos.qty,
                trade_date=trade_date,
                fees=round(fee_info["total_fees"] - fee_info["slippage"], 2),
                slippage=fee_info["slippage"],
            )
            ledger.record_fill(trade, reason=reason)
            ledger.record_decision(
                decision_id=f"dec-{trade_date}-{pos.position_id}-sell",
                trade_date=trade_date,
                ts_code=pos.ts_code,
                strategy_id=pos.strategy_id,
                sleeve_id=pos.sleeve_id,
                action="SELL",
                data_as_of=trade_date,
                outputs={"exit_price": price, "reason": reason, "pnl_pct": pnl_pct, "source": "manual"},
            )
            print(
                f"✅ 已在平台账本记录卖出 [{pos.strategy_id}] {pos.ts_code} × {pos.qty} "
                f"{pos.entry_price:.2f} → {price:.2f} ({pnl_pct:+.2f}%) [{reason}]"
            )
        return 0
    finally:
        ledger.close()


def cmd_reset_risk(args):
    ledger = SqliteLedgerAdapter(args.db or Config.DB_PATH, Config.ACCOUNT_EQUITY)
    try:
        day = ledger.conn.execute("SELECT MAX(snapshot_date) FROM equity_snapshots").fetchone()[0]
        ledger.risk_event("RESET", args.reason, day or "", ledger.equity())
        return 0
    finally:
        ledger.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="platform_cli",
        description="DSS 多策略交易平台 CLI（参考信号 + SQLite v3 模拟账本持久化）",
    )
    sub = parser.add_subparsers(dest="command", help="子命令")

    reset = sub.add_parser("reset-risk", help="人工复核后恢复账户新增仓位")
    reset.add_argument("--db")
    reset.add_argument("--reason", required=True)
    reset.set_defaults(func=cmd_reset_risk)

    p_run = sub.add_parser("run", help="每日运行多策略决策并按模式落账本")
    p_run.add_argument("--date", type=str, help="交易日期 YYYYMMDD（默认今天）")
    p_run.add_argument("--dry-run", action="store_true", help="试运行（只输出报告，不写账本）")
    p_run.add_argument("--mode", choices=("off", "shadow", "paper"), help="覆盖 TRADING_MODE")
    p_run.add_argument("--no-sync", action="store_true", help="跳过 Tushare 增量同步，仅读本地仓")
    p_run.add_argument("--manifest", type=str, help="策略 manifest JSON 路径")
    p_run.add_argument("--db", type=str, help="SQLite 账本路径")
    p_run.add_argument("--warehouse", type=str, help="本地行情仓路径")
    p_run.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p_run.set_defaults(func=cmd_run)

    for alias in ("pool", "positions"):
        p_pool = sub.add_parser(alias, help="查看当前多策略持仓")
        p_pool.add_argument("--db", type=str, help="SQLite 账本路径")
        p_pool.set_defaults(func=cmd_pool)

    p_hist = sub.add_parser("history", help="查看平仓历史与分策略绩效")
    p_hist.add_argument("--limit", type=int, default=50, help="最多显示条数")
    p_hist.add_argument("--include-legacy", action="store_true", help="同时列出历史平仓记录")
    p_hist.add_argument("--no-legacy", action="store_true", help="排除 swing-legacy 历史记录")
    p_hist.add_argument("--db", type=str, help="SQLite 账本路径")
    p_hist.set_defaults(func=cmd_history)

    p_status = sub.add_parser("status", help="查看平台状态、策略清单与账本摘要")
    p_status.add_argument("--manifest", type=str, help="策略 manifest JSON 路径")
    p_status.add_argument("--db", type=str, help="SQLite 账本路径")
    p_status.set_defaults(func=cmd_status)

    p_exp = sub.add_parser("export-legacy", help="只读导出已退役的旧 swing_pool.json")
    p_exp.set_defaults(func=cmd_export_legacy)

    p_buy = sub.add_parser("buy", help="手动在平台账本 v3 记录一笔买入")
    p_buy.add_argument("code", type=str, help="股票代码（如 000002.SZ）")
    p_buy.add_argument("--price", type=float, required=True, help="买入价格")
    p_buy.add_argument("--qty", type=int, default=100, help="股数（默认 100）")
    p_buy.add_argument("--strategy", type=str, default="manual", help="策略标识（默认 manual）")
    p_buy.add_argument("--date", type=str, help="交易日期 YYYYMMDD（默认今天）")
    p_buy.add_argument("--db", type=str, help="SQLite 账本路径")
    p_buy.set_defaults(func=cmd_buy)

    p_sell = sub.add_parser("sell", help="手动在平台账本 v3 记录卖出平仓")
    p_sell.add_argument("code", type=str, help="股票代码（如 000001.SZ）")
    p_sell.add_argument("--price", type=float, required=True, help="卖出价格")
    p_sell.add_argument("--reason", type=str, default="MANUAL_SELL", help="卖出原因")
    p_sell.add_argument("--strategy", type=str, help="限定平仓策略 ID")
    p_sell.add_argument("--date", type=str, help="交易日期 YYYYMMDD（默认今天）")
    p_sell.add_argument("--db", type=str, help="SQLite 账本路径")
    p_sell.set_defaults(func=cmd_sell)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
