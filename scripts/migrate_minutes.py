"""导入历史快照。保留源文件，不以旧采样冒充完整市场批次。"""
import argparse
import csv
import hashlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dss.config import Config
from dss.data_layer.minute_store import MinuteStore, INSERT, quote_tuple


def migrate(directory):
    store = MinuteStore(directory)
    count = imported = 0
    with store.connect(write=True) as db:
        seen = dict(db.execute("SELECT filename,sha256 FROM minute_imports"))
        for path in sorted(Path(directory).glob("????????_??????_??.csv")):
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if path.name in seen:
                if seen[path.name] != digest:
                    raise ValueError(f"已导入文件发生变化 {path}")
                continue
            day, symbol, exchange = path.stem.split("_")
            rows = []
            for seq, r in enumerate(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))), 1):
                r.setdefault("time_source", "legacy")
                r.setdefault("quote_date", day)
                slot = r["timestamp"][11:16]
                rows.append(quote_tuple(day, slot, symbol+"."+exchange, r, seq=seq, source="csv"))
            db.executemany(INSERT, rows)
            db.execute("INSERT INTO minute_imports VALUES(?,?,?)", (path.name, digest, len(rows)))
            count += len(rows)
            imported += 1
            if imported % 100 == 0:
                db.commit()
    return imported, count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Config.MINUTE_DATA_DIR)
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    if args.backup:
        MinuteStore(args.directory).backup(args.backup)
    else:
        print("新增文件数、记录数", migrate(args.directory))
