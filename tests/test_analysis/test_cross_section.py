from dss.analysis_engine.cross_section import normalize_scores, percentile_rank, rank_candidates


def test_percentile_rank_basic():
    assert percentile_rank([10, 20, 30]) == [0.0, 50.0, 100.0]
    assert percentile_rank([30, 10, 20]) == [100.0, 0.0, 50.0]


def test_percentile_rank_ties():
    assert percentile_rank([10, 10, 30]) == [25.0, 25.0, 100.0]
    assert percentile_rank([5]) == [100.0]
    assert percentile_rank([]) == []


def rows():
    return [
        {"ts_code": "000003.SZ", "trend": 90, "momentum": 90, "volume": 90, "risk": 90, "market_env": 50},
        {"ts_code": "000001.SZ", "trend": 10, "momentum": 10, "volume": 10, "risk": 10, "market_env": 50},
        {"ts_code": "000002.SZ", "trend": 50, "momentum": 50, "volume": 50, "risk": 50, "market_env": 50},
    ]


def test_normalize_sets_cross_sectional_score():
    normalized = normalize_scores(rows())
    by_code = {r["ts_code"]: r for r in normalized}
    assert by_code["000003.SZ"]["composite_cs"] > by_code["000002.SZ"]["composite_cs"] > by_code["000001.SZ"]["composite_cs"]
    assert by_code["000001.SZ"]["raw_composite_score"] is None
    assert by_code["000001.SZ"]["composite_score"] == by_code["000001.SZ"]["composite_cs"]


def test_ranking_independent_of_input_order():
    forward = rank_candidates(normalize_scores(rows()))
    backward = rank_candidates(normalize_scores(list(reversed(rows()))))
    assert [r["ts_code"] for r in forward] == [r["ts_code"] for r in backward]
    assert [r["ts_code"] for r in forward] == ["000003.SZ", "000002.SZ", "000001.SZ"]


def test_tie_break_is_deterministic():
    tied = [
        {"ts_code": "000002.SZ", "trend": 50, "momentum": 50, "volume": 50, "risk": 50, "market_env": 50},
        {"ts_code": "000001.SZ", "trend": 50, "momentum": 50, "volume": 50, "risk": 50, "market_env": 50},
    ]
    ranked = rank_candidates(normalize_scores(tied))
    assert [r["ts_code"] for r in ranked] == ["000001.SZ", "000002.SZ"]
