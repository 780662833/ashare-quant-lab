from __future__ import annotations

import copy

import pytest

from scripts.compare_czsc_daily_candidates import compare_daily_candidates


def _candidate(
    instrument: str,
    point_type: str,
    signal_value: str,
    *,
    first_date: str = "2026-11-19",
    sessions: int = 2,
) -> dict:
    return {
        "data_date": "2026-11-20",
        "instrument": instrument,
        "board": "sh_main",
        "point_type": point_type,
        "signal_first_date": first_date,
        "signal_last_active_date": "2026-11-20",
        "continuous_active_sessions": sessions,
        "signal_function": f"native_{point_type}",
        "signal_key": f"key_{point_type}",
        "native_signal_value": signal_value,
        "current_signal_valid": True,
        "exact_hfq": True,
    }


def _report(data_date: str, candidates: list[dict]) -> dict:
    rows = copy.deepcopy(candidates)
    for row in rows:
        row["data_date"] = data_date
        row["signal_last_active_date"] = data_date
    return {
        "schema_version": 1,
        "report": "czsc_daily_candidates",
        "data_date": data_date,
        "sample_scope": {
            "requested_symbols": 20,
            "passed_symbols": 20,
            "full_market_scan": False,
            "symbols": [f"{600000 + index:06d}.SH" for index in range(20)],
        },
        "source": {
            "czsc_version": "1.0.2",
            "exact_hfq": True,
            "source_receipts": [{"dataset": "daily_bars", "replayable": True}],
        },
        "summary": {"status": "PASS", "candidate_rows": len(rows)},
        "candidates": rows,
    }


def test_history_diff_classifies_new_continuing_changed_and_disappeared():
    previous = _report("2026-11-19", [
        _candidate("600001.SH", "1B", "一买_成立"),
        _candidate("600002.SH", "2B", "二买_成立"),
        _candidate("600003.SH", "3B", "三买_旧值"),
    ])
    current = _report("2026-11-20", [
        _candidate("600001.SH", "1B", "一买_成立", sessions=2),
        _candidate("600003.SH", "3B", "三买_新值", sessions=1),
        _candidate("600004.SH", "1B", "一买_新增", first_date="2026-11-20", sessions=1),
    ])

    result = compare_daily_candidates(previous, current)

    assert result["summary"]["status"] == "PASS"
    assert result["summary"]["by_event_type"] == {
        "新出现": 1,
        "持续": 1,
        "信号变化": 1,
        "消失": 1,
    }
    events = {(row["instrument"], row["point_type"]): row["event_type"] for row in result["events"]}
    assert events[("600001.SH", "1B")] == "持续"
    assert events[("600002.SH", "2B")] == "消失"
    assert events[("600003.SH", "3B")] == "信号变化"
    assert events[("600004.SH", "1B")] == "新出现"
    assert result["sample_scope"]["same_symbol_membership_verified"] is True


def test_history_diff_rejects_non_increasing_dates():
    report = _report("2026-11-20", [])
    with pytest.raises(ValueError, match="later"):
        compare_daily_candidates(report, report)


def test_history_diff_rejects_different_czsc_versions():
    previous = _report("2026-11-19", [])
    current = _report("2026-11-20", [])
    current["source"]["czsc_version"] = "different"
    with pytest.raises(ValueError, match="versions differ"):
        compare_daily_candidates(previous, current)


def test_history_diff_rejects_full_market_or_incomplete_sample():
    previous = _report("2026-11-19", [])
    current = _report("2026-11-20", [])
    current["sample_scope"]["full_market_scan"] = True
    with pytest.raises(ValueError, match="20-symbol sample"):
        compare_daily_candidates(previous, current)


def test_history_diff_rejects_different_sample_membership():
    previous = _report("2026-11-19", [])
    current = _report("2026-11-20", [])
    current["sample_scope"]["symbols"][-1] = "688001.SH"
    with pytest.raises(ValueError, match="membership differs"):
        compare_daily_candidates(previous, current)


def test_history_diff_rejects_missing_sample_membership():
    report = _report("2026-11-19", [])
    report["sample_scope"]["symbols"] = report["sample_scope"]["symbols"][:-1]
    with pytest.raises(ValueError, match="20 unique sample symbols"):
        compare_daily_candidates(report, report)


def test_history_diff_rejects_duplicate_candidate_identity():
    previous = _report("2026-11-19", [])
    duplicate = _candidate("600001.SH", "1B", "一买_成立")
    current = _report("2026-11-20", [duplicate, duplicate])
    with pytest.raises(ValueError, match="duplicate"):
        compare_daily_candidates(previous, current)
