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


def test_minute_append_dedup_and_exact_window(tmp_path):
    from dss.data_layer.minute_data_repo import MinuteDataRepository

    repo = MinuteDataRepository(tmp_path)
    code, day = "000001.SZ", "20261211"
    row = {"time": "14:30:03", "price": 10.1, "pre_close": 10, "volume": 100}
    first = build_minute_record(row, code, day)
    assert first["changepercent"] == 1
    assert repo.append_snapshot(day, code, first)
    assert not repo.append_snapshot(day, code, build_minute_record(dict(row, time="14:30:50"), code, day))
    assert repo.append_snapshot(day, code, build_minute_record(dict(row, time="14:31:00"), code, day))
    data = build_coverage(day, [{"ts_code": code}], tmp_path)["symbols"][0]
    assert data["rows"] == data["unique_minutes"] == 2
    assert data["windows"]["exact_1430"] == 1
    assert data["windows"]["decision_1430"] == 2


def test_collector_tracks_committed_intraday_decisions(tmp_path):
    import json
    from types import SimpleNamespace
    from dss.ledger.db import init_db
    from dss.interface_layer.minute_collector import MinuteCollector

    day = "20261211"
    cfg = SimpleNamespace(DB_PATH=tmp_path / "db", MINUTE_DATA_DIR=tmp_path, TUSHARE_TOKEN="test")
    db = init_db(cfg.DB_PATH)
    try:
        db.execute("""INSERT INTO positions(position_id,ts_code,strategy_id,entry_date,status,created_at,updated_at)
                      VALUES ('p','600001.SH','size-switch-v1',?,'open',?,?)""", (day, day, day))
        db.commit()
        collector = MinuteCollector(cfg)
        collector._sync_platform(day)
        assert [s.ts_code for s in collector.stock_list] == ["600001.SH"]
        code = "000001.SZ"
        payload = dict(run_kind="intraday", signals=[dict(ts_code=code)], features={
            code: dict(close=10, pre_close=9, vol=150.2, amount=130000, quote_time="14:30:17")})
        db.execute("INSERT INTO data_snapshots(as_of,trade_date,is_intraday,payload_json,created_at) VALUES(?,?,1,?,datetime('now'))",
                   ("t", day, json.dumps(payload)))
        db.commit()
        collector._sync_platform(day)
        collector._sync_platform(day)
        assert [s.ts_code for s in collector.stock_list] == ["600001.SH", code]
        df = collector.minute_repo.read(day, code)
        assert len(df) == 1 and df.iloc[0].time == "14:30:17"
        assert df.iloc[0].volume == 15020 and df.iloc[0].amount == 130000
    finally:
        db.close()


def test_only_new_current_dated_quotes_count_as_writes(tmp_path, monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace
    from dss.interface_layer.minute_collector import MinuteCollector, HotStock
    from dss.ledger.db import init_db

    cfg = SimpleNamespace(DB_PATH=tmp_path / "db", MINUTE_DATA_DIR=tmp_path, TUSHARE_TOKEN="test")
    init_db(cfg.DB_PATH).close()
    collector = MinuteCollector(cfg)
    collector.stock_list = [HotStock("000001.SZ", "A"), HotStock("000002.SZ", "B")]
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 11, 14, 30, 59)

    monkeypatch.setattr("dss.interface_layer.minute_collector.datetime", FixedClock)
    monkeypatch.setattr("dss.data_layer.minute_feed.datetime", FixedClock)
    today = FixedClock.now().strftime("%Y-%m-%d")
    row = dict(code="000001", date=today, time="14:30:08",
               price=10, pre_close=9, volume=100, open=9.5, high=10, low=9, amount=970)
    stale = dict(row, code="000002", date="2000-01-01")
    collector.pro = SimpleNamespace(rt_min=lambda **kwargs: pd.DataFrame())
    collector.client.get_realtime_quotes = lambda codes: pd.DataFrame([row, stale] if "sz000001" in codes else [])
    assert collector._update_and_save()
    row["time"] = "14:30:59"
    assert not collector._update_and_save()
    assert collector.successful_updates == 1
    assert not list(tmp_path.glob("*.csv"))
    with collector.minute_repo.store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM minute_quotes WHERE state='ok'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM minute_quotes WHERE state='wrong_date'").fetchone()[0] == 1


def test_coverage_counts_minutes_not_ticks_and_excludes_fallback(tmp_path):
    rows = [dict(time=t, time_source="quote") for t in ("14:29:01", "14:29:49", "14:31:01")]
    rows.append(dict(time="14:30:03", time_source="system"))
    pd.DataFrame(rows).to_csv(tmp_path / "20261211_000001_SZ.csv", index=False)
    data = build_coverage("20261211", [{"ts_code": "000001.SZ"}], tmp_path)["symbols"][0]
    assert data["unique_minutes"] == 2
    assert data["windows"]["exact_1430"] == 0 and data["windows"]["decision_1430"] == 2
