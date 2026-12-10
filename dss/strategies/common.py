"""策略共享的主板 universe 过滤与横截面工具。"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

MAIN_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")
EXCLUDED_PREFIXES = ("688", "301", "300", "8", "4")


def is_main_board(code: str) -> bool:
    short = str(code).split(".")[0]
    if any(short.startswith(p) for p in EXCLUDED_PREFIXES):
        return False
    return any(short.startswith(p) for p in MAIN_PREFIXES)


def _ymd(value: Any) -> str:
    text = str(value or "").strip()
    digits = "".join(ch for ch in text[:10] if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else text


def _within_days(date_text: str, as_of: str, days: int) -> bool:
    from datetime import datetime

    try:
        a = datetime.strptime(_ymd(date_text), "%Y%m%d").date()
        b = datetime.strptime(_ymd(as_of), "%Y%m%d").date()
    except ValueError:
        return True  # 无法解析按临近窗口处理（fail-closed）
    return abs((a - b).days) <= days


def common_eligible(
    code: str,
    f: Dict[str, Any],
    *,
    as_of: str = "",
    min_list_days: int = 180,
    min_amount_ma20: float = 1e8,
) -> Tuple[bool, str]:
    if not is_main_board(code):
        return False, "board_excluded"
    if f.get("stale"):
        return False, "stale_data"
    if f.get("is_st"):
        return False, "st"
    if f.get("suspended"):
        return False, "suspended"
    if f.get("is_limit_up") or f.get("is_one_word"):
        return False, "limit_up"
    listed_days = f.get("listed_days")
    if listed_days is not None and int(listed_days) < min_list_days:
        return False, "listed_too_short"
    amount_ma20 = f.get("amount_ma20")
    if amount_ma20 is not None and float(amount_ma20) < min_amount_ma20:
        return False, "illiquid"
    if f.get("in_earnings_window") or f.get("in_unlock_window"):
        return False, "event_window"
    if f.get("data_gap"):
        # 未来披露/解禁日历不可用时，只能按实际公告日 ±1 日；不得声称 ±3 日
        ann = str(f.get("earnings_ann_date") or "")
        unlock = str(f.get("unlock_date") or "")
        if not ann and not unlock:
            return False, "data_gap_no_ann_date"
        if (ann and _within_days(ann, as_of, 1)) or (unlock and _within_days(unlock, as_of, 1)):
            return False, "event_window_fallback"
        return True, "data_gap_fallback"
    return True, ""


def apply_mcap_floor(
    features: Dict[str, Dict[str, Any]],
    codes: Iterable[str],
    bottom_pct: float = 0.30,
) -> List[str]:
    codes = list(codes)
    values = sorted(
        (float(features[c].get("total_mv") or 0), c) for c in codes
        if float(features[c].get("total_mv") or 0) > 0
    )
    if not values:
        return codes
    cutoff_index = int(len(values) * bottom_pct)
    cutoff = values[cutoff_index][0] if cutoff_index < len(values) else values[-1][0]
    return [c for c in codes if float(features[c].get("total_mv") or 0) >= cutoff]


def top_fraction(codes: List[str], fraction: float = 0.10) -> List[str]:
    if not codes:
        return []
    n = max(1, int(len(codes) * fraction + 0.999))
    return codes[:n]
