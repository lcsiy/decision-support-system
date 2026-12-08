#!/usr/bin/env python3
"""
短线交易 CLI 入口。

使用方式:
  python -m dss.swing_cli run                  # 每日运行
  python -m dss.swing_cli run --dry-run        # 试运行（不修改池）
  python -m dss.swing_cli pool                 # 查看追踪池
  python -m dss.swing_cli pool --detail        # 详细池信息
  python -m dss.swing_cli history              # 交易历史
  python -m dss.swing_cli sell CODE --price X  # 手动标记卖出
  python -m dss.swing_cli buy CODE --price X   # 手动标记买入
"""

import sys
import os
import argparse
from datetime import datetime

# 确保项目根在 sys.path 中
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from dss.config import Config
from dss.controls.trading_guard import TradingGuard
from dss.data_layer.tushare_client import TushareClient
from dss.analysis_engine.swing_trend import SwingTrendAnalyzer
from dss.analysis_engine.swing_momentum import SwingMomentumAnalyzer
from dss.analysis_engine.swing_volume import SwingVolumeAnalyzer
from dss.analysis_engine.swing_risk import SwingRiskAnalyzer
from dss.analysis_engine.swing_composite import SwingCompositeScorer
from dss.decision_core.swing_screener import SwingScreener
from dss.decision_core.swing_pool import SwingPool, SwingSellSignal
from dss.optimization_engine.swing_recorder import SwingRecorder
from dss.interface_layer.swing_orchestrator import SwingOrchestrator
from dss.interface_layer.swing_report import SwingReportFormatter


def build_orchestrator(config: Config) -> SwingOrchestrator:
    """构造编排器，注入所有依赖"""
    tushare = TushareClient(config)
    return SwingOrchestrator(
        config=config,
        tushare=tushare,
        screener=SwingScreener(config, tushare),
        trend_analyzer=SwingTrendAnalyzer(),
        momentum_analyzer=SwingMomentumAnalyzer(),
        volume_analyzer=SwingVolumeAnalyzer(),
        risk_analyzer=SwingRiskAnalyzer(),
        composite_scorer=SwingCompositeScorer(config),
        pool=SwingPool(config),
        sell_signal=SwingSellSignal(config),
        recorder=SwingRecorder(config),
        formatter=SwingReportFormatter(),
    )


def cmd_run(args, orch: SwingOrchestrator):
    """执行每日运行"""
    trade_date = args.date if hasattr(args, 'date') and args.date else None
    dry_run = args.dry_run if hasattr(args, 'dry_run') else False

    results = orch.run_daily(trade_date=trade_date, dry_run=dry_run)

    if hasattr(args, 'json') and args.json:
        print(SwingReportFormatter.to_json(results))


def cmd_pool(args, orch: SwingOrchestrator):
    """查看追踪池状态"""
    pool = orch.pool
    entries = pool.get_active_pool()
    stats = pool.get_summary_stats()

    print(SwingReportFormatter.format_pool_status(entries, stats))

    if hasattr(args, 'detail') and args.detail and entries:
        print("\n--- 每日日志 ---")
        for entry in entries:
            print(f"\n[{entry.ts_code} {entry.name}]")
            for log in entry.daily_log:
                sig = log.get('signal', '')
                print(f"  {log['date']}  close={log['close']:.2f}  "
                      f"chg={log.get('pct_chg', 0):+.2f}%  [{sig}]")


def cmd_history(args, orch: SwingOrchestrator):
    """查看交易历史"""
    history = orch.pool.get_trade_history()
    print(SwingReportFormatter.format_history(history))


def cmd_sell(args, orch: SwingOrchestrator):
    """手动标记卖出"""
    guard = TradingGuard()
    if not guard.allow_manual_risk_reduction():
        print("❌ kill switch 已启用，禁止下单；如需紧急减仓请先关闭 kill switch 并记录原因")
        return

    price = args.price
    reason = args.reason if hasattr(args, 'reason') and args.reason else 'MANUAL'
    trade_date = datetime.now().strftime('%Y%m%d')

    orch.pool.execute_sell(
        ts_code=args.code.upper(),
        exit_price=price,
        reason=reason,
        trade_date=trade_date,
        confidence=100.0,
    )
    print(f"✅ 已手动卖出 {args.code.upper()} @ {price}")


def cmd_buy(args, orch: SwingOrchestrator):
    """手动标记买入"""
    guard = TradingGuard()
    if not guard.allow_new_positions():
        print(
            f"❌ 当前模式={guard.mode}，不允许新开仓"
            f"（kill_switch={guard.kill_switch_active()}）；只允许减仓"
        )
        return

    price = args.price
    trade_date = datetime.now().strftime('%Y%m%d')

    orch.pool.add_to_pool(
        ts_code=args.code.upper(),
        name=args.code.upper(),
        buy_date=trade_date,
        buy_price=price,
    )
    print(f"✅ 已手动买入 {args.code.upper()} @ {price}")


def use_legacy_swing(args=None) -> bool:
    """默认走多策略平台入口；显式传 --legacy 或设 DSS_LEGACY_SWING=1 时回滚旧路径。"""
    if args is not None and getattr(args, "legacy", False):
        return True
    return os.getenv("DSS_LEGACY_SWING", "0").strip().lower() in ("1", "true", "yes")


def _dispatch_to_platform(args) -> int:
    from dss import platform_cli

    cmd = getattr(args, "command", "")
    if cmd == "run":
        return platform_cli.cmd_run(args)
    if cmd in ("pool", "positions"):
        return platform_cli.cmd_pool(args)
    if cmd == "history":
        return platform_cli.cmd_history(args)
    if cmd == "status":
        return platform_cli.cmd_status(args)
    if cmd == "export-legacy":
        return platform_cli.cmd_export_legacy(args)
    if cmd == "buy":
        return platform_cli.cmd_buy(args)
    if cmd == "sell":
        return platform_cli.cmd_sell(args)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='swing_cli',
        description='DSS 短线交易入口（默认路由至多策略平台；--legacy 或 DSS_LEGACY_SWING=1 回滚旧路径）',
    )
    parser.add_argument(
        '--legacy',
        action='store_true',
        help='回滚使用旧版 SwingOrchestrator 路径（也可设环境变量 DSS_LEGACY_SWING=1）',
    )
    sub = parser.add_subparsers(dest='command', help='子命令')

    # run
    p_run = sub.add_parser('run', help='每日运行（默认多策略平台；--legacy 走旧编排器）')
    p_run.add_argument('--date', type=str, help='日期 YYYYMMDD（默认今天）')
    p_run.add_argument('--dry-run', action='store_true', help='试运行，不修改账本/池')
    p_run.add_argument('--mode', choices=('off', 'shadow', 'paper'), help='覆盖 TRADING_MODE（平台模式）')
    p_run.add_argument('--no-sync', action='store_true', help='跳过 Tushare 增量同步（平台模式）')
    p_run.add_argument('--manifest', type=str, help='策略 manifest 路径（平台模式）')
    p_run.add_argument('--db', type=str, help='SQLite 账本路径（平台模式）')
    p_run.add_argument('--warehouse', type=str, help='本地行情仓路径（平台模式）')
    p_run.add_argument('--json', action='store_true', help='JSON 格式输出')
    p_run.add_argument('--legacy', action='store_true', help='回滚旧版 SwingOrchestrator')
    p_run.set_defaults(func=cmd_run)

    # pool
    p_pool = sub.add_parser('pool', help='查看当前持仓（默认平台账本 v3）')
    p_pool.add_argument('--detail', action='store_true', help='显示每日日志（旧路径）')
    p_pool.add_argument('--db', type=str, help='SQLite 账本路径（平台模式）')
    p_pool.add_argument('--legacy', action='store_true', help='查看旧追踪池')
    p_pool.set_defaults(func=cmd_pool)

    # history
    p_hist = sub.add_parser('history', help='查看交易历史与分策略绩效')
    p_hist.add_argument('--limit', type=int, default=50, help='最多显示条数（平台模式）')
    p_hist.add_argument('--no-legacy', action='store_true', help='排除 swing-legacy 历史（平台模式）')
    p_hist.add_argument('--db', type=str, help='SQLite 账本路径（平台模式）')
    p_hist.add_argument('--legacy', action='store_true', help='查看旧追踪池历史')
    p_hist.set_defaults(func=cmd_history)

    # status
    p_status = sub.add_parser('status', help='查看多策略平台运行状态与策略清单')
    p_status.add_argument('--manifest', type=str, help='策略 manifest 路径')
    p_status.add_argument('--db', type=str, help='SQLite 账本路径')

    # export-legacy
    sub.add_parser('export-legacy', help='只读导出已退役的旧 swing_pool.json')

    # sell
    p_sell = sub.add_parser('sell', help='手动标记卖出（默认写平台账本 v3；--legacy 写旧池）')
    p_sell.add_argument('code', type=str, help='股票代码（如 000001.SZ）')
    p_sell.add_argument('--price', type=float, required=True, help='卖出价格')
    p_sell.add_argument('--reason', type=str, help='卖出原因')
    p_sell.add_argument('--strategy', type=str, help='限定平仓策略 ID（平台模式）')
    p_sell.add_argument('--date', type=str, help='交易日期 YYYYMMDD（平台模式）')
    p_sell.add_argument('--db', type=str, help='SQLite 账本路径（平台模式）')
    p_sell.add_argument('--legacy', action='store_true', help='回滚写入旧追踪池')
    p_sell.set_defaults(func=cmd_sell)

    # buy
    p_buy = sub.add_parser('buy', help='手动标记买入（默认写平台账本 v3；--legacy 写旧池）')
    p_buy.add_argument('code', type=str, help='股票代码（如 000002.SZ）')
    p_buy.add_argument('--price', type=float, required=True, help='买入价格')
    p_buy.add_argument('--qty', type=int, default=100, help='股数（默认 100，平台模式）')
    p_buy.add_argument('--strategy', type=str, default='manual', help='策略标识（默认 manual，平台模式）')
    p_buy.add_argument('--date', type=str, help='交易日期 YYYYMMDD（平台模式）')
    p_buy.add_argument('--db', type=str, help='SQLite 账本路径（平台模式）')
    p_buy.add_argument('--legacy', action='store_true', help='回滚写入旧追踪池')
    p_buy.set_defaults(func=cmd_buy)

    args = parser.parse_args(argv)

    if not getattr(args, 'command', None):
        parser.print_help()
        return 0

    if args.command in ('run', 'pool', 'history', 'status', 'export-legacy', 'buy', 'sell') and not use_legacy_swing(args):
        return _dispatch_to_platform(args)

    if use_legacy_swing(args):
        print("↩️ [ROLLBACK] 已切换到旧版 SwingOrchestrator 路径（DSS_LEGACY_SWING/--legacy）")

    config = Config()
    errors = config.validate()
    if errors:
        print(f"⚠️ 配置错误: {errors}")
        return 1

    orch = build_orchestrator(config)
    args.func(args, orch)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
