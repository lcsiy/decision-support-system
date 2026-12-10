import pytest

from dss.application.data_audit import (
    build_data_audit,
    explain_no_trade,
    audit_from_warehouse,
)
from dss.data_layer.data_status import (
    DataStatus,
    DataUnavailable,
    StaleDataError,
    require_critical,
)


def test_critical_status_rejects_fallback():
    with pytest.raises(ValueError):
        DataStatus(
            dataset="realtime_breadth",
            as_of="20260105",
            source="realtime",
            coverage=100,
            fallback_allowed=True,
        )


def test_require_critical_rejects_stale():
    status = DataStatus(
        dataset="realtime_price",
        as_of="20260104",
        source="realtime",
        is_stale=True,
        coverage=1,
    )
    with pytest.raises(StaleDataError):
        require_critical(status, "realtime_price")


def test_require_critical_rejects_missing():
    with pytest.raises(DataUnavailable):
        require_critical(None, "realtime_breadth")


def _status(dataset, **kwargs):
    base = dict(dataset=dataset, as_of="20260105", source="realtime", coverage=5000)
    base.update(kwargs)
    return DataStatus(**base)


def test_audit_blocks_on_stale_and_explains():
    audit = build_data_audit(
        "20260105",
        [
            _status("realtime_price"),
            _status("realtime_breadth", is_stale=True),
            _status("trade_calendar", source="calendar", coverage=None),
            _status("trading_status", source="status", coverage=None),
            _status("position", source="ledger", coverage=None),
        ],
    )
    assert audit.blocked_by_data is True
    assert "realtime_breadth: 过期" in "；".join(audit.reasons)
    assert "禁止新开仓" in explain_no_trade(audit)


def test_audit_blocks_on_missing_required():
    audit = build_data_audit("20260105", [_status("realtime_price")])
    assert audit.blocked_by_data is True
    assert any("missing" not in r and "缺失" in r for r in audit.reasons)


def test_audit_noncritical_gap_does_not_block():
    required = ("realtime_price",)
    audit = build_data_audit(
        "20260105",
        [
            _status("realtime_price"),
            _status("disclosure_date", source="tushare", coverage=None, data_gap="future calendar empty"),
        ],
        required=required,
    )
    assert audit.blocked_by_data is False
    assert any("disclosure_date" in g for g in audit.gaps)


def test_audit_from_warehouse_roundtrip(tmp_path):
    from dss.data_layer.warehouse import Warehouse

    wh = Warehouse(tmp_path / "market.db")
    for dataset in ("realtime_price", "realtime_breadth", "trade_calendar", "trading_status", "position"):
        wh.write_data_status(_status(dataset))
    audit = audit_from_warehouse(wh, "20260105")
    assert audit is not None
    assert audit.blocked_by_data is False

    wh.write_data_status(_status("realtime_breadth", is_stale=True, checked_at="2026-01-05T14:31:00"))
    audit = audit_from_warehouse(wh, "20260105")
    assert audit is not None
    assert audit.blocked_by_data is True
