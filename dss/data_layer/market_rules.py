"""A 股板块规则：涨跌停、停牌/无量可交易性。"""

from __future__ import annotations

from typing import Optional, Tuple


def board_limit_pct(ts_code: str, name: str = "") -> float:
    """返回板块涨跌停比例：ST 5%、创业板/科创板 20%、北交所 30%、主板 10%。"""
    code = str(ts_code).split(".")[0]
    if "ST" in str(name).upper():
        return 0.05
    if code.startswith(("300", "301", "688")):
        return 0.20
    if code.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def price_limits(pre_close: float, ts_code: str, name: str = "") -> Tuple[float, float]:
    pct = board_limit_pct(ts_code, name)
    up = round(pre_close * (1 + pct), 2)
    down = round(pre_close * (1 - pct), 2)
    return up, down


def limit_status(
    price: float,
    pre_close: float,
    ts_code: str,
    name: str = "",
    tolerance: float = 0.005,
) -> Optional[str]:
    """返回 'limit_up' / 'limit_down' / None（tolerance 为相对容差）。"""
    if price <= 0 or pre_close <= 0:
        return None
    up, down = price_limits(pre_close, ts_code, name)
    if price >= up * (1 - tolerance):
        return "limit_up"
    if price <= down * (1 + tolerance):
        return "limit_down"
    return None


def can_buy(
    price: float,
    pre_close: float,
    ts_code: str,
    name: str = "",
    volume: float = 1.0,
    suspended: bool = False,
) -> Tuple[bool, str]:
    if suspended:
        return False, "停牌"
    if volume <= 0:
        return False, "无量"
    if limit_status(price, pre_close, ts_code, name) == "limit_up":
        return False, "涨停无法买入"
    return True, ""


def can_sell(
    price: float,
    pre_close: float,
    ts_code: str,
    name: str = "",
    volume: float = 1.0,
    suspended: bool = False,
) -> Tuple[bool, str]:
    if suspended:
        return False, "停牌"
    if volume <= 0:
        return False, "无量"
    if limit_status(price, pre_close, ts_code, name) == "limit_down":
        return False, "跌停无法卖出"
    return True, ""
