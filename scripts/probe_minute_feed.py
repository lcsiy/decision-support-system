"""真实行情端到端测速，只写隔离的临时 SQLite。非盘中不判定交易时段新鲜度。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import tushare as ts
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dss.config import Config
from dss.data_layer.minute_store import MinuteStore
from dss.data_layer.minute_feed import collect_minute, universe, INDICES
from dss.data_layer.tushare_client import TushareClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 6))
    parser.add_argument("--slot", default="15:00", help="标准线期望结束时点 HH:MM")
    parser.add_argument("--date", help="期望的行情日期，默认本地最新已收盘日期")
    args = parser.parse_args()
    with closing(sqlite3.connect((Config.DATA_DIR / "warehouse/market.db").as_uri()+"?mode=ro", uri=True)) as db:
        day = args.date or db.execute("SELECT MAX(trade_date) FROM breadth").fetchone()[0]
        traded = {r[0] for r in db.execute("SELECT ts_code FROM daily WHERE trade_date=?", (day,))}
    start = time.monotonic()
    codes, source = universe(Config, day, probe=True)
    client = TushareClient(Config)
    pro = ts.pro_api(Config.TUSHARE_TOKEN, timeout=6)
    stats = dict(date=day, stocks=len(codes), indices=INDICES, source=source,
                 setup_seconds=round(time.monotonic()-start, 4), rounds=[], check_freshness=False)
    print(stats, flush=True)
    with tempfile.TemporaryDirectory() as folder:
        for n in range(args.rounds):
            store = MinuteStore(Path(folder)/str(n))
            slot = args.slot
            result = collect_minute(store, client, pro, codes, day, slot, source, probe=True)
            t = time.monotonic()
            with store.connect() as db:
                rows = db.execute("SELECT code,state FROM minute_quotes WHERE day=? AND slot=?", (day, slot)).fetchall()
            valid = {c for c,s in rows if s=="ok"}
            result.update(read_seconds=round(time.monotonic()-t,4),
                          valid_traded=len(valid & traded & set(codes)), unmatched_traded=sorted((traded & set(codes))-valid),
                          exceptions=[(c,s) for c,s in rows if s!="ok"][:30])
            print(result, flush=True)
            stats["rounds"].append(result)
            if n+1 < args.rounds:
                time.sleep(2)
    path = Path(Config.REPORT_DIR) / f"minute_probe_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(stats, indent=2, ensure_ascii=False))
    print(path)
    return int(any(r["total_seconds"] >= 60 or r["received"] != r["expected"]
                   or (args.slot not in ("09:30", "13:00") and r.get("bars", {}).get("current") != len(codes)) or r["indices"] != len(INDICES) or r["unmatched_traded"]
                   or set(r["states"]) - {"ok", "no_price", "no_volume"} for r in stats["rounds"]))


if __name__ == "__main__":
    raise SystemExit(main())
