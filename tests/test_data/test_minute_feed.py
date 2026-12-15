from datetime import datetime
from unittest.mock import Mock

import pandas as pd
import pytest

from dss.data_layer.minute_feed import INDICES, collect, collect_minute, normalize
from dss.data_layer.minute_store import MinuteStore, session_health
from scripts.migrate_minutes import migrate

DAY = "20261211"
NOW = datetime(2026, 12, 11, 14, 30, 10)
LATER = datetime(2099, 1, 1)


def tick(symbol):
    return dict(code=symbol[2:], date="2026-12-11", time="14:30:08",
                price=11 if symbol == "sh000001" else 10, pre_close=9, volume=10,
                open=9, high=12, low=8, amount=100)


def test_batch_retry_and_asof(tmp_path):
    store = MinuteStore(tmp_path)
    calls = []

    def fetch(symbols):
        calls.append(symbols)
        return pd.DataFrame([tick(s) for s in (symbols[1:] if len(calls) == 1 else symbols)])

    codes = [f"{i:06d}.SZ" for i in range(1, 502)]
    result = collect(store, Mock(get_realtime_quotes=fetch), codes, DAY, "14:30", "stock_basic",
                     clock=lambda: NOW)
    assert [len(x) for x in calls] == [500, 1, len(INDICES), 1]
    assert calls[-1] == ["sz000001"]
    assert result["states"] == {"ok": 501 + len(INDICES)}
    with pytest.raises(ValueError):
        store.cross_section(DAY, "14:30", as_of=datetime(2020, 1, 1))
    prices = store.cross_section(DAY, "14:30", as_of=LATER).set_index("code").price
    assert prices["000001.SH"] == 11 and prices["000001.SZ"] == 10
    assert not session_health(store, DAY, "afternoon")["incomplete"]


@pytest.mark.parametrize("changes,state", [({"time": "14:29:00"}, "stale"),
    ({"date": "2026-12-10"}, "wrong_date"), ({"volume": 0}, "no_volume"),
    ({"price": 0}, "no_price"), ({"amount": float("nan")}, "invalid")])
def test_bad_quotes(changes, state):
    assert normalize(dict(tick("sz000001"), **changes), DAY, NOW)[1] == state


def test_snapshot_only_batch_and_duplicate(tmp_path):
    store = MinuteStore(tmp_path)
    codes = [f"{i:06}.SZ" for i in range(3193)]
    def fetch(symbols):
        return pd.DataFrame([tick(s) for s in symbols])
    client = Mock(spec=["get_realtime_quotes"])
    client.get_realtime_quotes.side_effect = fetch
    for saved in (True, False):
        result = collect_minute(store, client, codes, DAY, "14:30", "stock_basic", probe=True)
        assert result["saved"] == saved and "bars" not in result
        assert result["received"] == 3200 and result["requests"] == 8
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM minute_bar_batches").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM stock_bars").fetchone()[0] == 0
        assert tuple(db.execute("SELECT requests,bar_error FROM minute_runtime").fetchone()) == (8, None)
    health = session_health(store, DAY, "afternoon")
    assert health["incomplete"] == [] and len(health["missing"]) == 120


def test_legacy_bars_readable_without_affecting_snapshot_health(tmp_path):
    store = MinuteStore(tmp_path)
    row = (DAY, "14:30", "000001.SZ", 10, 11, 9, 10, 100, 1000)
    assert store.publish_bars([row]) == 1
    assert store.publish_bars([(*row[:6], 11, *row[7:])]) == 0
    assert list(store.bars(DAY, as_of=LATER, code=row[2]).close) == [10]
    with store.connect(write=True) as db:
        db.execute("INSERT INTO minute_runtime VALUES(?,?,?,?,?)", (DAY, "14:30", 3, 12, "Exception"))
    assert not session_health(store, DAY, "afternoon")["incomplete"]


def test_legacy_migration_and_backup(tmp_path):
    path = tmp_path / "20261211_000001_SZ.csv"
    path.write_text("timestamp,price\n2026-12-11 14:30:01,10\n")
    assert migrate(tmp_path) == (1, 1)
    assert migrate(tmp_path) == (0, 0)
    dest = MinuteStore(tmp_path / "backup")
    dest.path.parent.mkdir()
    MinuteStore(tmp_path).backup(dest.path)
    assert len(dest.series(DAY, "000001.SZ")) == 1
    assert dest.series(DAY, "000001.SZ", as_of=LATER).empty
    path.write_text("timestamp,price\n")
    with pytest.raises(ValueError):
        migrate(tmp_path)


def test_failed_backup_can_be_retried(tmp_path):
    import sqlite3
    store = MinuteStore(tmp_path)
    target = tmp_path/"copy.db"
    with pytest.raises(sqlite3.OperationalError):
        store.backup(target)
    assert not target.exists()
    with store.connect(write=True):
        pass
    store.backup(target)
    with pytest.raises(FileExistsError):
        store.backup(target)


def test_research_reads_legacy_and_decision_rows(tmp_path):
    from dss.data_layer.minute_data_repo import MinuteDataRepository

    path = tmp_path / "20261211_000001_SZ.csv"
    path.write_text("timestamp,price\n2026-12-11 09:31:01,10\n")
    repo = MinuteDataRepository(tmp_path)
    repo.append_snapshot(DAY, "000001.SZ", {"timestamp": "2026-12-11 14:30:06", "price": 11})
    assert list(repo.read(DAY, "000001.SZ").price) == [10, 11]
    assert repo.store.series(DAY, "000001.SZ", as_of=LATER).empty
    repo.store.path.write_bytes(b"invalid database")
    assert list(repo.read(DAY, "000001.SZ").price) == [10]
    assert repo.read(DAY, "000001.SZ").attrs["degraded"] == "sqlite_error"


def test_pending_bars_hidden_until_confirmed_and_retry_preserves_price(tmp_path):
    store = MinuteStore(tmp_path)
    row = (DAY, "14:30", "000001.SZ", 10, 11, 9, 10, 100, 1000)
    with store.connect(write=True) as db:
        db.execute("INSERT INTO stock_bars VALUES(?,?,?,?,?,?,?,?,?,'~pending')", row)
    assert store.bars(DAY, as_of=LATER, slot="14:30").empty
    assert store.publish_bars([(*row[:6], 11, *row[7:])]) == 0
    assert list(store.bars(DAY, as_of=LATER, slot="14:30").close) == [10]


def test_intervals_do_not_cross_gaps_or_publish_early(tmp_path):
    from dss.data_layer.minute_store import quote_tuple
    store = MinuteStore(tmp_path)
    code = "000001.SZ"
    for slot, vol in [("11:30", 50), ("13:00", 60), ("13:01", 70), ("13:03", 99), ("13:04", 91)]:
        point = dict(timestamp=f"2026-12-11 {slot}:03", price=10., volume=vol, amount=vol*10)
        store.publish(DAY, slot, [quote_tuple(DAY, slot, code, point)], "stock_basic", 1, .1, {})
    assert store.intervals(DAY, code, as_of=datetime(2020, 1, 1)).empty
    frame = store.intervals(DAY, code, as_of=LATER)
    assert list(frame.slot) == ["13:01"] and list(frame.volume_delta) == [10]
    assert not {"open","high","low","close"} & set(frame)
    assert store.bars(DAY, as_of=LATER, code=code).empty


def test_stale_index_is_retried_as_a_batch(tmp_path):
    client = Mock()
    def fetch(symbols):
        if client.get_realtime_quotes.call_count == 2:
            return pd.DataFrame([dict(tick(s), time="14:28:00") for s in symbols])
        return pd.DataFrame([tick(s) for s in symbols])
    client.get_realtime_quotes.side_effect = fetch
    result = collect(MinuteStore(tmp_path), client, ["000001.SZ"], DAY, "14:30", "stock_basic",
                     clock=lambda: NOW)
    assert result["indices"] == 7 and result["requests"] == 3
    assert len(client.get_realtime_quotes.call_args.args[0]) == 7


def test_late_index_retry_is_visible_only_after_its_own_publication(tmp_path, monkeypatch):
    from dss.data_layer import minute_store
    from datetime import timedelta

    start = datetime(2026, 12, 11, 14, 58, 8)

    class Clock(datetime):
        now_value = start

        @classmethod
        def now(cls, tz=None):
            return cls.now_value

    def wait(seconds):
        Clock.now_value += timedelta(seconds=seconds)

    monkeypatch.setattr(minute_store, "datetime", Clock)
    delayed = {"sz399001": "14:58:36", "sz399006": "14:58:51"}
    calls = []

    def fetch(symbols):
        calls.append((Clock.now(), symbols))
        if len(calls) == 3:
            assert set(symbols) == set(delayed)
            # 原始快照已经发布，此时不应被延迟重试阻塞。
            assert len(store.series(DAY, "000001.SZ", as_of=start)) == 1
            return pd.DataFrame([dict(tick(s), time=delayed[s]) for s in symbols])
        return pd.DataFrame([dict(tick(s), time="14:57:03" if s in delayed else "14:58:05")
                             for s in symbols])

    store = MinuteStore(tmp_path)
    r = collect_minute(store, Mock(get_realtime_quotes=fetch), ["000001.SZ"], DAY, "14:58",
                       "stock_basic", clock=Clock.now, sleep=wait)
    assert len(calls) == 3 and calls[-1][0].second == 53
    assert r["indices"] == 7 and r["recovered_indices"] == 2 and r["requests"] == 3
    early = start.replace(second=52)
    assert store.series(DAY, "399001.SZ", as_of=early).empty
    with pytest.raises(ValueError):
        store.cross_section(DAY, "14:58", as_of=early)
    assert len(store.cross_section(DAY, "14:58", as_of=early, min_coverage=.75)) == 6
    assert len(store.cross_section(DAY, "14:58", as_of=Clock.now())) == 8
    assert list(store.series(DAY, "399001.SZ", as_of=Clock.now()).time) == ["14:58:36"]
    health = session_health(store, DAY, "afternoon")
    assert not health["index_issues"] and health["fresh"] == 8
    assert health["recovered_indices"] == 2
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM minute_quotes WHERE state='stale'").fetchone()[0] == 2


@pytest.mark.parametrize("new_time", ["14:57:03", "14:59:00", "14:58:56"])
def test_index_retry_cannot_relabel_stale_or_future_ticks(tmp_path, new_time):
    from datetime import timedelta
    now = [datetime(2026, 12, 11, 14, 58, 8)]
    def wait(seconds):
        now[0] += timedelta(seconds=seconds)
    def fetch(symbols):
        stamp = "14:57:03" if now[0].second == 8 else new_time
        return pd.DataFrame([dict(tick(s), time=stamp) for s in symbols])
    store = MinuteStore(tmp_path)
    result = collect_minute(store, Mock(get_realtime_quotes=fetch), [], DAY, "14:58", "stock_basic",
                            clock=lambda: now[0], sleep=wait)
    assert result["indices"] == 0
    assert session_health(store, DAY, "afternoon")["index_issues"] == ["14:58"]


@pytest.mark.parametrize("phase", ["wait", "write"])
def test_late_retry_failure_preserves_original_snapshot_and_runtime(tmp_path, phase):
    import sqlite3
    from datetime import timedelta
    clock = [datetime(2026, 12, 11, 14, 58, 8)]

    def wait(seconds):
        if phase == "wait":
            raise OSError("interrupted")
        clock[0] += timedelta(seconds=seconds)

    def fetch(symbols):
        stamp = "14:57:03" if clock[0].second == 8 else "14:58:27"
        return pd.DataFrame([dict(tick(s), time=stamp if s=="sz399001" else "14:58:06") for s in symbols])

    store = MinuteStore(tmp_path)
    store.publish_indices = Mock(side_effect=sqlite3.OperationalError("locked"))
    client = Mock(get_realtime_quotes=Mock(side_effect=fetch))
    result = collect_minute(store, client, ["000001.SZ"], DAY, "14:58", "stock_basic",
                            clock=lambda: clock[0], sleep=wait)
    assert result["saved"] and result["indices"] == 6 and result["recovered_indices"] == 0
    assert result["retry_error"] == ("OSError" if phase == "wait" else "OperationalError")
    assert result["requests"] == client.get_realtime_quotes.call_count == (2 if phase == "wait" else 3)
    with store.connect() as db:
        row = db.execute("SELECT total_seconds,requests FROM minute_runtime").fetchone()
        assert tuple(row) == (result["total_seconds"], result["requests"])
    assert len(store.series(DAY, "000001.SZ", as_of=LATER)) == 1
    assert session_health(store, DAY, "afternoon")["index_issues"] == ["14:58"]
