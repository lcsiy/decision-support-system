import pandas as pd

from dss.data_layer.warehouse import Warehouse


def test_upsert_is_idempotent(tmp_path):
    wh = Warehouse(tmp_path / "market.db")
    df = pd.DataFrame([
        {"trade_date": "20260105", "ts_code": "000001.SZ", "close": 10.0},
        {"trade_date": "20260105", "ts_code": "000002.SZ", "close": 20.0},
    ])
    assert wh.upsert_df("daily", df, ("trade_date", "ts_code")) == 2
    assert wh.upsert_df("daily", df, ("trade_date", "ts_code")) == 2
    out = wh.read_df("daily", "trade_date = ?", ("20260105",))
    assert len(out) == 2
    assert wh.has("daily", "trade_date", "20260105") is True
    assert wh.has("daily", "trade_date", "20260106") is False
    assert wh.has("missing", "trade_date", "20260105") is False
    wh.close()
