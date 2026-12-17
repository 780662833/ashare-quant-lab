"""Build a daily CZSC candidate table from a completed 20-symbol native-signal report.

This is a report transformation only. It does not access CNEquity, run CZSC,
write to the lake, backfill, scan the full market, train, or backtest.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

EXPECTED_SYMBOLS = 20
POINT_TYPES = ("1B", "2B", "3B")
CSV_FIELDS = (
    "data_date",
    "instrument",
    "board",
    "point_type",
    "candidate_status",
    "signal_first_date",
    "signal_last_active_date",
    "continuous_active_sessions",
    "signal_function",
    "signal_key",
    "native_signal_value",
    "current_signal_valid",
    "exact_hfq",
    "czsc_version",
    "source_datasets",
    "source_receipts_replayable",
)


def build_daily_candidates(report: dict[str, Any]) -> dict[str, Any]:
    """Extract only native signal states still active on the report's as-of date."""
    if report.get("schema_version") != 3:
        raise ValueError("expected CZSC native buy-point report schema_version=3")
    if report.get("diagnostic") != "czsc_native_buy_point_signals_sample":
        raise ValueError("input is not a CZSC native buy-point sample report")
    summary = report.get("summary") or {}
    if summary.get("status") != "PASS":
        raise ValueError("source diagnostic must have summary.status=PASS")
    if summary.get("requested_symbols") != EXPECTED_SYMBOLS:
        raise ValueError(f"source report must cover exactly {EXPECTED_SYMBOLS} symbols")
    if summary.get("passed_symbols") != EXPECTED_SYMBOLS or summary.get("failed_symbols") != 0:
        raise ValueError("all 20 sample symbols must pass")
    panel = report.get("bar_panel") or {}
    if panel.get("requested_symbols") != EXPECTED_SYMBOLS:
        raise ValueError("bar panel must request exactly 20 symbols")
    if panel.get("returned_symbols") != EXPECTED_SYMBOLS:
        raise ValueError("bar panel must return all 20 symbols")
    if panel.get("exact_hfq") is not True:
        raise ValueError("source bar panel is not confirmed exact HFQ")
    as_of_date = report.get("as_of_date")
    if not isinstance(as_of_date, str) or not as_of_date:
        raise ValueError("source report has no as_of_date")
    symbol_results = report.get("symbol_results")
    if not isinstance(symbol_results, list) or len(symbol_results) != EXPECTED_SYMBOLS:
        raise ValueError("source report must contain exactly 20 symbol results")
    sample_symbols = [
        result.get("instrument") for result in symbol_results
        if isinstance(result, dict) and isinstance(result.get("instrument"), str)
        and result.get("instrument")
    ]
    if len(sample_symbols) != EXPECTED_SYMBOLS or len(set(sample_symbols)) != EXPECTED_SYMBOLS:
        raise ValueError("source report must contain 20 unique sample instruments")

    receipts = report.get("source_receipts") or []
    source_datasets = sorted({
        str(item.get("dataset"))
        for item in receipts
        if isinstance(item, dict) and item.get("dataset")
    })
    receipts_replayable = bool(receipts) and all(
        isinstance(item, dict) and item.get("replayable") is True for item in receipts
    )

    candidates: list[dict[str, Any]] = []
    for result in symbol_results:
        if result.get("status") != "PASS":
            raise ValueError(f"sample symbol did not pass: {result.get('instrument')}")
        if result.get("last_bar_date") != as_of_date:
            raise ValueError(
                f"sample symbol {result.get('instrument')} has no as-of-date bar"
            )
        analysis = result.get("analysis") or {}
        lifecycles = analysis.get("signal_lifecycle")
        if not isinstance(lifecycles, list):
            raise ValueError(f"missing signal_lifecycle for {result.get('instrument')}")
        for lifecycle in lifecycles:
            # build_signal_lifecycle marks an interval reaching the final emitted
            # row as window_end. Confirm its last active date is the report date.
            if lifecycle.get("end_reason") != "window_end":
                continue
            if lifecycle.get("last_active_date") != as_of_date:
                continue
            point_type = lifecycle.get("point_type")
            if point_type not in POINT_TYPES:
                raise ValueError(f"unknown native point type: {point_type}")
            first_date = lifecycle.get("first_date")
            if not isinstance(first_date, str) or not first_date:
                raise ValueError("active signal lifecycle has no first_date")
            is_new = first_date == as_of_date
            candidates.append({
                "data_date": as_of_date,
                "instrument": result["instrument"],
                "board": result["board"],
                "point_type": point_type,
                "candidate_status": "当日新出现" if is_new else "历史延续",
                "signal_first_date": first_date,
                "signal_last_active_date": lifecycle["last_active_date"],
                "continuous_active_sessions": int(lifecycle["active_session_count"]),
                "signal_function": lifecycle["signal_function"],
                "signal_key": lifecycle["signal_key"],
                "native_signal_value": lifecycle["signal_value"],
                "current_signal_valid": True,
                "exact_hfq": True,
                "czsc_version": report.get("czsc_version"),
                "source_datasets": ";".join(source_datasets),
                "source_receipts_replayable": receipts_replayable,
            })

    candidates.sort(key=lambda row: (
        row["point_type"], row["instrument"], row["signal_key"]
    ))
    counts = {
        point_type: sum(row["point_type"] == point_type for row in candidates)
        for point_type in POINT_TYPES
    }
    status_counts = {
        status: sum(row["candidate_status"] == status for row in candidates)
        for status in ("当日新出现", "历史延续")
    }
    return {
        "schema_version": 1,
        "report": "czsc_daily_candidates",
        "data_date": as_of_date,
        "sample_scope": {
            "requested_symbols": EXPECTED_SYMBOLS,
            "passed_symbols": EXPECTED_SYMBOLS,
            "full_market_scan": False,
            "symbols": sorted(sample_symbols),
        },
        "signal_semantics": (
            "Only CZSC-native signal lifecycles still active on data_date are candidates. "
            "当日新出现 means first_date equals data_date; 历史延续 means the native "
            "signal began earlier and remains active. Lifecycle duration is not a holding period."
        ),
        "source": {
            "diagnostic": report["diagnostic"],
            "schema_version": report["schema_version"],
            "czsc_version": report.get("czsc_version"),
            "exact_hfq": True,
            "source_receipts": receipts,
        },
        "summary": {
            "status": "PASS",
            "candidate_rows": len(candidates),
            "by_point_type": counts,
            "by_candidate_status": status_counts,
        },
        "candidates": candidates,
    }


def write_outputs(result: dict[str, Any], json_path: str, csv_path: str) -> None:
    json_output = Path(json_path)
    csv_output = Path(csv_path)
    json_output.parent.mkdir(parents=True, exist_ok=True)
    csv_output.parent.mkdir(parents=True, exist_ok=True)
    json_output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with csv_output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(result["candidates"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        default="reports/czsc_native_buy_point_signals_20261120.json",
    )
    parser.add_argument(
        "--output-json",
        default="reports/czsc_daily_candidates_20261120.json",
    )
    parser.add_argument(
        "--output-csv",
        default="reports/czsc_daily_candidates_20261120.csv",
    )
    args = parser.parse_args()
    report = json.loads(Path(args.input).read_text(encoding="utf-8"))
    result = build_daily_candidates(report)
    write_outputs(result, args.output_json, args.output_csv)
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print(f"JSON: {args.output_json}")
    print(f"CSV: {args.output_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
