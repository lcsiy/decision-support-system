from dss.interface_layer.swing_report import SwingReportFormatter


def test_daily_report_includes_breadth_regime_and_excluded_boards():
    results = {
        "date": "20261127",
        "market_env": {
            "sh_close": 3606.49,
            "sentiment": "neutral",
            "market_score": 69.3,
            "breadth_up_ratio": 0.9652,
            "breadth_date": "20261127",
            "breadth_source": "realtime",
            "breadth_coverage": 5576,
            "sh_ma20": 3605.01,
            "sh_ma60": 3755.86,
            "ma20_slope_pct": -0.87,
            "regime": "downtrend",
            "allow_new_positions": False,
            "excluded_boards": ["688", "300", "301", "8"],
            "gate_reasons": ["regime=downtrend 禁止新开仓"],
        },
        "pool_review": {"existing": 0, "sell_decisions": [], "hold_checks": []},
        "new_picks": [],
        "pool_after": [],
        "stats": {},
    }
    text = SwingReportFormatter.format_daily_report(results)
    assert "96.5% 上涨" in text
    assert "realtime" in text
    assert "downtrend" in text
    assert "688" in text
    assert "闸门原因" in text


def test_daily_report_includes_strategy_and_sleeve():
    results = {
        "date": "20260105",
        "market_env": {"sentiment": "neutral", "market_score": 60},
        "pool_review": {"existing": 0, "sell_decisions": [], "hold_checks": []},
        "new_picks": [{
            "ts_code": "000001.SZ", "name": "平安银行", "entry_price": 10.0,
            "strategy_id": "momentum-daily-v1", "sleeve_id": "momentum",
            "position_pct": 5.0, "position_size": {"shares": 1000},
        }],
        "pool_after": [],
        "stats": {},
    }
    text = SwingReportFormatter.format_daily_report(results)
    assert "momentum-daily-v1 / momentum" in text
