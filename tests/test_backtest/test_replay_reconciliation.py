import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from dss.ledger.db import init_db
from dss.performance.metrics import balances_match


def test_absolute_two_cent_limit_and_nonfinite_amounts():
    assert balances_match(100000.02, 100000)
    assert not balances_match(100000000.03, 100000000)
    assert not balances_match(float("inf"), float("inf"))
    assert not balances_match(float("nan"), 100000)


@pytest.mark.parametrize("cash,equity", [(99900, 100000), (99900, 99900), (100000, 100000)])
def test_summary_checks_cash_and_attribution_under_optimization(tmp_path, cash, equity):
    path = tmp_path / "ledger.db"
    init_db(path).close()
    with sqlite3.connect(path) as db:
        db.execute("""INSERT INTO equity_snapshots
            (snapshot_date, equity, cash, gross_exposure, created_at)
            VALUES ('20261211', ?, ?, 0, 't')""", (equity, cash))
    (tmp_path / "platform_daily_20261211.json").write_text(json.dumps({
        "open_positions": [], "enabled_strategies": [], "buys": [], "sells": []}))
    cmd = ("from pathlib import Path; import sys; from scripts.summarize_replay import summarize; "
           "summarize(Path(sys.argv[1]), 'switch', 100000, [], [], [])")
    out = subprocess.run([sys.executable, "-O", "-c", cmd, str(tmp_path)], capture_output=True,
                         text=True, cwd=Path(__file__).resolve().parents[2])
    if cash == equity == 100000:
        assert out.returncode == 0, out.stderr
    else:
        assert out.returncode != 0 and "对账" in out.stderr
