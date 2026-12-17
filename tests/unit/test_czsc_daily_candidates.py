from __future__ import annotations

import pytest

from scripts.build_czsc_daily_candidates import build_daily_candidates


def _report() -> dict:
    lifecycle = [
        {
            "point_type": "1B",
            "signal_function": "cxt_first_buy_V221126",
            "signal_key": "1B_KEY",
            "signal_value": "一买成立",
            "first_date": "2026-11-20",
            "last_active_date": "2026-11-20",
            "active_session_count": 1,
            "end_date": None,
            "end_reason": "window_end",
        },
        {
            "point_type": "2B",
            "signal_function": "cxt_second_bs_V230320",
            "signal_key": "2B_KEY",
            "signal_value": "二买成立",
            "first_date": "2026-11-18",
            "last_active_date": "2026-11-20",
            "active_session_count": 3,
            "end_date": None,
            "end_reason": "window_end",
        },
        {
            "point_type": "3B",
            "signal_function": "cxt_third_buy_V230228",
            "signal_key": "3B_KEY",
            "signal_value": "三买成立",
            "first_date": "2026-11-19",
            "last_active_date": "2026-11-19",
            "active_session_count": 1,
            "end_date": "2026-11-20",
            "end_reason": "signal_inactive",
        },
    ]
    results = []
    for index in range(20):
        results.append({
            "board": "sh_main",
            "instrument": f"{600000 + index:06d}.SH",
            "status": "PASS",
            "last_bar_date": "2026-11-20",
            "analysis": {"signal_lifecycle": lifecycle if index == 0 else []},
        })
    return {
        "schema_version": 3,
        "diagnostic": "czsc_native_buy_point_signals_sample",
        "as_of_date": "2026-11-20",
        "czsc_version": "1.0.2",
        "bar_panel": {
            "requested_symbols": 20,
            "returned_symbols": 20,
            "exact_hfq": True,
        },
        "summary": {
            "status": "PASS",
            "requested_symbols": 20,
            "passed_symbols": 20,
            "failed_symbols": 0,
        },
        "source_receipts": [
            {"dataset": "daily_bars", "replayable": True},
            {"dataset": "trading_status", "replayable": True},
        ],
        "symbol_results": results,
    }


def test_daily_candidates_distinguish_new_continuing_and_inactive_signals():
    result = build_daily_candidates(_report())

    assert result["summary"]["candidate_rows"] == 2
    assert result["summary"]["by_point_type"] == {"1B": 1, "2B": 1, "3B": 0}
    assert [row["candidate_status"] for row in result["candidates"]] == [
        "当日新出现", "历史延续"
    ]
    assert result["candidates"][0]["continuous_active_sessions"] == 1
    assert result["candidates"][1]["continuous_active_sessions"] == 3
    assert all(row["current_signal_valid"] for row in result["candidates"])
    assert result["sample_scope"]["symbols"] == sorted(
        row["instrument"] for row in _report()["symbol_results"]
    )


def test_daily_candidates_rejects_non_20_symbol_or_failed_source_report():
    report = _report()
    report["summary"]["requested_symbols"] = 19
    with pytest.raises(ValueError, match="exactly 20"):
        build_daily_candidates(report)


def test_daily_candidates_rejects_duplicate_sample_instruments():
    report = _report()
    report["symbol_results"][1]["instrument"] = report["symbol_results"][0]["instrument"]
    with pytest.raises(ValueError, match="20 unique sample instruments"):
        build_daily_candidates(report)


def test_daily_candidates_rejects_missing_as_of_bar():
    report = _report()
    report["symbol_results"][0]["last_bar_date"] = "2026-11-19"
    with pytest.raises(ValueError, match="no as-of-date bar"):
        build_daily_candidates(report)


def test_daily_candidates_rejects_non_exact_hfq():
    report = _report()
    report["bar_panel"]["exact_hfq"] = False
    with pytest.raises(ValueError, match="exact HFQ"):
        build_daily_candidates(report)
