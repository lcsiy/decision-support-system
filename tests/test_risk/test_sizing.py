from dss.risk_management import PositionSizer, SizeRequest, SizingConfig


def test_risk_budget_is_binding():
    result = PositionSizer().size(SizeRequest(
        equity=1_000_000, entry_price=10.0, stop_price=9.5,
    ))
    assert result.approved is True
    assert result.shares == 10000
    assert result.binding in {"risk", "position"}
    assert result.risk_pct <= 0.5 + 1e-9


def test_wider_stop_reduces_size():
    result = PositionSizer().size(SizeRequest(
        equity=1_000_000, entry_price=10.0, stop_price=9.0,
    ))
    assert result.approved is True
    assert result.shares == 5000
    assert result.binding == "risk"


def test_position_cap_binding():
    result = PositionSizer(SizingConfig(max_position_pct=0.05)).size(SizeRequest(
        equity=1_000_000, entry_price=10.0, stop_price=9.5,
    ))
    assert result.shares == 5000
    assert result.binding == "position"


def test_sector_cap_binding():
    result = PositionSizer().size(SizeRequest(
        equity=1_000_000, entry_price=10.0, stop_price=9.5,
        sector_exposure=295_000,
    ))
    assert result.shares == 500
    assert result.binding == "sector"


def test_correlation_cap_rejects():
    result = PositionSizer().size(SizeRequest(
        equity=1_000_000, entry_price=10.0, stop_price=9.5,
        existing_correlations=(0.95,),
    ))
    assert result.approved is False
    assert result.shares == 0
    assert "相关性" in " ".join(result.reasons)


def test_invalid_stop_rejected():
    result = PositionSizer().size(SizeRequest(
        equity=1_000_000, entry_price=10.0, stop_price=10.0,
    ))
    assert result.approved is False
    assert result.reasons
