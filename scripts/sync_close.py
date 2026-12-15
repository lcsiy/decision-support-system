"""盘后无通知补采，不加载交易账户、重放决策或改写原始日报。"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dss.config import Config
from dss.data_layer.batch_client import TushareBatchClient
from dss.data_layer.warehouse import Warehouse
from dss.ops.close_sync import sync_day, sync_calendar, refresh_symbols


def main():
    now = datetime.now(timezone(timedelta(hours=8)))
    if now.hour < 16:
        raise SystemExit("仅在盘后执行收盘补采")
    day = now.strftime("%Y%m%d")
    wh = Warehouse(Config.DATA_DIR/"warehouse/market.db")
    try:
        client = TushareBatchClient(warehouse=wh)
        if not sync_calendar(wh, client, day):
            return 0
        result = sync_day(wh, client, day)
        try:
            result["symbols"] = refresh_symbols(wh, client)
        except Exception as exc:
            result["symbols_error"] = type(exc).__name__
    except Exception as exc:
        result = dict(status="error", date=day, reason=type(exc).__name__)
    finally:
        wh.close()
    result["checked_at"] = now.isoformat(timespec="seconds")
    text = json.dumps(result, ensure_ascii=False)
    Config.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (Config.REPORT_DIR/f"close_sync_{day}.json").write_text(text+"\n", encoding="utf-8")
    print(text)
    return int(result["status"] != "complete" or "symbols_error" in result)


if __name__ == "__main__":
    sys.exit(main())
