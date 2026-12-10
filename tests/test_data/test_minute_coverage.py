import pandas as pd

from dss.interface_layer.minute_collector import build_minute_record, load_required_symbols
from scripts.minute_coverage_report import build_coverage


def test_build_minute_record_uses_quote_time():
    row = {"time": "14:30:03", "price": 10.1, "open": 10.0, "pre_close": 9.9, "high": 10.2, "low": 9.8, "volume": 1000, "amount": 10100}
    record = build_minute_record(row, "000001.SZ", "20261127")
    assert record["timestamp"] == "2026-11-27 14:30:03"
    assert record["quote_date"] == "20261127"
    assert record["time_source"] == "quote"


def test_build_minute_record_falls_back_to_system_time():
    row = {"time": "", "price": 10.1, "volume": 1000}
    record = build_minute_record(row, "000001.SZ", "20261127")
    assert record["time_source"] == "system"
    assert record["timestamp"].startswith("2026-11-27 ")


def test_load_required_symbols_merges_pool_and_picks(tmp_path):
    pool = tmp_path / "swing_pool.json"
    pool.write_text('{"pool": [{"ts_code": "000001.SZ", "name": "平安银行"}]}', encoding="utf-8")
    daily_dir = tmp_path / "daily"
    daily_dir.mkdir()
    (daily_dir / "20261127_swing.json").write_text(
        '{"new_picks": [{"ts_code": "600519.SH", "name": "贵州茅台"}]}', encoding="utf-8"
    )
    symbols = load_required_symbols(pool, daily_dir, "20261127")
    codes = {s["ts_code"] for s in symbols}
    assert codes == {"000001.SZ", "600519.SH"}


def test_coverage_reports_key_windows(tmp_path):
    minute_dir = tmp_path / "minutes"
    minute_dir.mkdir()
    rows = [
        {"timestamp": "2026-11-27 09:25:03", "time": "09:25:03"},
        {"timestamp": "2026-11-27 14:30:03", "time": "14:30:03"},
        {"timestamp": "2026-11-27 15:00:03", "time": "15:00:03"},
    ]
    pd.DataFrame(rows).to_csv(minute_dir / "20261127_000001_SZ.csv", index=False)

    required = [
        {"ts_code": "000001.SZ", "name": "平安银行"},
        {"ts_code": "600519.SH", "name": "贵州茅台"},
    ]
    result = build_coverage("20261127", required, minute_dir)
    summary = result["summary"]
    assert summary["required"] == 2
    assert summary["present"] == 1
    assert summary["coverage_rate"] == 50.0
    assert summary["key_windows"]["auction"]["covered"] == 1
    assert summary["key_windows"]["decision_1430"]["covered"] == 1
    assert summary["key_windows"]["close"]["covered"] == 1
    assert summary["missing"] == ["600519.SH"]
