"""A 股交易费用模型：佣金、印花税、过户费、滑点。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict


def fees_by_strategy(conn) -> dict:
    """按 strategy/sleeve 汇总费用与滑点；总费用必须等于账户总费用。"""
    rows = conn.execute(
        """
        SELECT strategy_id, sleeve_id,
               COALESCE(SUM(fees), 0) AS fees,
               COALESCE(SUM(slippage), 0) AS slippage
          FROM fills
         GROUP BY strategy_id, sleeve_id
         ORDER BY strategy_id, sleeve_id
        """
    ).fetchall()
    by_strategy = {}
    for row in rows:
        sid = row["strategy_id"] or "swing-legacy"
        by_strategy.setdefault(sid, {"fees": 0.0, "slippage": 0.0, "sleeves": {}})
        by_strategy[sid]["fees"] += float(row["fees"])
        by_strategy[sid]["slippage"] += float(row["slippage"])
        by_strategy[sid]["sleeves"][row["sleeve_id"] or "swing-legacy"] = {
            "fees": float(row["fees"]), "slippage": float(row["slippage"]),
        }
    total = {
        "fees": round(sum(v["fees"] for v in by_strategy.values()), 6),
        "slippage": round(sum(v["slippage"] for v in by_strategy.values()), 6),
    }
    return {"by_strategy": by_strategy, "total": total}


@dataclass(frozen=True)
class FeeModel:
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005   # 仅卖出
    transfer_fee_rate: float = 0.00001
    slippage_bps: float = 5.0         # 单边 5bp

    def calculate(self, price: float, qty: int, side: str) -> Dict[str, float]:
        side = side.lower()
        if side not in ("buy", "sell"):
            raise ValueError("side 必须是 buy/sell")
        qty = int(qty)
        if price <= 0 or qty <= 0:
            raise ValueError("price/qty 必须>0")

        amount = float(price) * qty
        commission = max(amount * self.commission_rate, self.min_commission)
        stamp_duty = amount * self.stamp_duty_rate if side == "sell" else 0.0
        transfer_fee = amount * self.transfer_fee_rate
        slippage = amount * self.slippage_bps / 10_000.0
        total = commission + stamp_duty + transfer_fee + slippage
        return {
            "amount": round(amount, 2),
            "commission": round(commission, 2),
            "stamp_duty": round(stamp_duty, 2),
            "transfer_fee": round(transfer_fee, 2),
            "slippage": round(slippage, 2),
            "total_fees": round(total, 2),
        }

    def round_trip_pct(self, price: float, qty: int) -> float:
        """按同价往返估算成本占成交额的百分比，含双边最低佣金和滑点。"""
        costs = sum(self.calculate(price, qty, side)["total_fees"] for side in ("buy", "sell"))
        return 100 * round(costs, 2) / (price * qty)

    def net_pnl(self, buy_price: float, sell_price: float, qty: int) -> Dict[str, float]:
        buy = self.calculate(buy_price, qty, "buy")
        sell = self.calculate(sell_price, qty, "sell")
        gross = (sell_price - buy_price) * qty
        net = gross - buy["total_fees"] - sell["total_fees"]
        cost_basis = buy_price * qty + buy["total_fees"]
        return {
            "gross_pnl": round(gross, 2),
            "total_fees": round(buy["total_fees"] + sell["total_fees"], 2),
            "net_pnl": round(net, 2),
            "net_pct": round(net / cost_basis * 100, 3) if cost_basis > 0 else 0.0,
            "buy_fees": buy,
            "sell_fees": sell,
        }
