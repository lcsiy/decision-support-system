from datetime import datetime
from unittest.mock import Mock

import pandas as pd
import pytest

from dss.data_layer.minute_feed import INDICES, collect, collect_minute, fetch_stock_bars, normalize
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
    assert session_health(store, DAY, "afternoon")["thin_bars"] == ["14:30"]


@pytest.mark.parametrize("changes,state", [({"time": "14:29:00"}, "stale"),
    ({"date": "2026-12-10"}, "wrong_date"), ({"volume": 0}, "no_volume"),
    ({"price": 0}, "no_price"), ({"amount": float("nan")}, "invalid")])
def test_bad_quotes(changes, state):
    assert normalize(dict(tick("sz000001"), **changes), DAY, NOW)[1] == state


def test_bars_one_call_and_first_visible_version(tmp_path):
    store = MinuteStore(tmp_path)
    codes = ["000001.SZ", "000002.SZ"]
    pro = Mock()
    pro.rt_min.return_value = pd.DataFrame([
        dict(ts_code=c, time=f"2026-12-11 {t}:00", open=10, high=10, low=9, close=10, vol=0, amount=0)
        for c in codes for t in ("14:27", "14:30", "14:31")])
    assert fetch_stock_bars(store, pro, codes, DAY, "13:00")["requests"] == 0
    assert fetch_stock_bars(store, pro, codes, DAY, "14:30")["written"] == 2
    pro.rt_min.assert_called_once_with(ts_code=",".join(codes), freq="1MIN")
    pro.rt_min.return_value["close"] = 9
    assert fetch_stock_bars(store, pro, codes, DAY, "14:30")["written"] == 0
    assert store.bars(DAY, as_of=datetime(2020, 1, 1), slot="14:30").empty
    assert list(store.bars(DAY, as_of=LATER, code=codes[0]).close) == [10]


def test_api_failure_preserves_quotes_and_alerts(tmp_path):
    store = MinuteStore(tmp_path)
    client, pro = Mock(), Mock()
    client.get_realtime_quotes.side_effect = lambda symbols: pd.DataFrame([tick(s) for s in symbols])
    pro.rt_min.side_effect = TimeoutError
    for saved in (True, False):
        result = collect_minute(store, client, pro, ["000001.SZ"], DAY, "14:30", "stock_basic", probe=True)
        assert result["saved"] == saved
    assert pro.rt_min.call_count == 1
    assert len(store.cross_section(DAY, "14:30", as_of=LATER)) == 8
    health = session_health(store, DAY, "afternoon")
    assert health["incomplete"] == health["thin_bars"] == ["14:30"]
    assert len(health["missing"]) == 120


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
