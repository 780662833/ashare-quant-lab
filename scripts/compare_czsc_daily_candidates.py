"""Compare two consecutive daily CZSC candidate tables for the fixed 20-symbol sample.

This is a report-only transformation. It does not read CNEquity, run CZSC,
scan the market, write to the lake, backfill, train, or backtest.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

EXPECTED_SYMBOLS = 20
EVENT_TYPES = ("新出现", "持续", "信号变化", "消失")
CSV_FIELDS = (
    "event_type",
    "instrument",
    "board",
    "point_type",
    "previous_data_date",
    "current_data_date",
    "previous_signal_first_date",
    "current_signal_first_date",
    "previous_native_signal_value",
    "current_native_signal_value",
    "signal_function",
    "signal_key",
    "previous_continuous_active_sessions",
    "current_continuous_active_sessions",
)


def _validate_daily_report(report: dict[str, Any], label: str) -> None:
    if report.get("schema_version") != 1 or report.get("report") != "czsc_daily_candidates":
        raise ValueError(f"{label} input is not a schema v1 CZSC daily candidate report")
    scope = report.get("sample_scope") or {}
    if (
        scope.get("requested_symbols") != EXPECTED_SYMBOLS
        or scope.get("passed_symbols") != EXPECTED_SYMBOLS
        or scope.get("full_market_scan") is not False
    ):
        raise ValueError(f"{label} report must be a PASS-scoped 20-symbol sample, not full market")
    symbols = scope.get("symbols")
    if (
        not isinstance(symbols, list)
        or len(symbols) != EXPECTED_SYMBOLS
        or any(not isinstance(symbol, str) or not symbol for symbol in symbols)
        or len(set(symbols)) != EXPECTED_SYMBOLS
    ):
        raise ValueError(f"{label} report must include 20 unique sample symbols")
    summary = report.get("summary") or {}
    if summary.get("status") != "PASS":
        raise ValueError(f"{label} report summary.status must be PASS")
    if summary.get("candidate_rows") != len(report.get("candidates") or []):
        raise ValueError(f"{label} report candidate_rows does not match candidates")
    data_date = report.get("data_date")
    if not isinstance(data_date, str) or not data_date:
        raise ValueError(f"{label} report has no data_date")
    if (report.get("source") or {}).get("exact_hfq") is not True:
        raise ValueError(f"{label} report is not confirmed exact HFQ")
    if (report.get("source") or {}).get("czsc_version") is None:
        raise ValueError(f"{label} report has no CZSC version")
    seen: set[tuple[str, str, str, str]] = set()
    for row in report.get("candidates") or []:
        identity = _identity(row)
        if identity in seen:
            raise ValueError(f"{label} report contains duplicate candidate identity: {identity}")
        seen.add(identity)
        if row.get("data_date") != data_date:
            raise ValueError(f"{label} candidate data_date does not match report data_date")
        if row.get("current_signal_valid") is not True:
            raise ValueError(f"{label} report contains a candidate not marked currently valid")


def _identity(row: dict[str, Any]) -> tuple[str, str, str, str]:
    fields = ("instrument", "point_type", "signal_function", "signal_key")
    values = tuple(row.get(field) for field in fields)
    if any(not isinstance(value, str) or not value for value in values):
        raise ValueError(f"candidate identity fields are incomplete: {values}")
    return values  # type: ignore[return-value]


def compare_daily_candidates(
    previous: dict[str, Any], current: dict[str, Any]
) -> dict[str, Any]:
    """Classify candidate state changes between two daily reports."""
    _validate_daily_report(previous, "previous")
    _validate_daily_report(current, "current")
    previous_date = previous["data_date"]
    current_date = current["data_date"]
    if current_date <= previous_date:
        raise ValueError("current data_date must be later than previous data_date")
    previous_version = previous["source"]["czsc_version"]
    current_version = current["source"]["czsc_version"]
    if previous_version != current_version:
        raise ValueError("CZSC versions differ; compare reports from the same CZSC version")
    previous_symbols = set(previous["sample_scope"]["symbols"])
    current_symbols = set(current["sample_scope"]["symbols"])
    if previous_symbols != current_symbols:
        missing = sorted(previous_symbols - current_symbols)
        added = sorted(current_symbols - previous_symbols)
        raise ValueError(
            "sample symbol membership differs between reports; "
            f"missing={missing}, added={added}"
        )

    before = {_identity(row): row for row in previous.get("candidates") or []}
    after = {_identity(row): row for row in current.get("candidates") or []}
    events: list[dict[str, Any]] = []

    for identity in sorted(before.keys() | after.keys()):
        old = before.get(identity)
        new = after.get(identity)
        source = new or old
        assert source is not None
        if old is None:
            event_type = "新出现"
        elif new is None:
            event_type = "消失"
        elif old.get("native_signal_value") != new.get("native_signal_value"):
            event_type = "信号变化"
        else:
            event_type = "持续"
        events.append({
            "event_type": event_type,
            "instrument": source["instrument"],
            "board": source.get("board"),
            "point_type": source["point_type"],
            "previous_data_date": previous_date,
            "current_data_date": current_date,
            "previous_signal_first_date": old.get("signal_first_date") if old else None,
            "current_signal_first_date": new.get("signal_first_date") if new else None,
            "previous_native_signal_value": old.get("native_signal_value") if old else None,
            "current_native_signal_value": new.get("native_signal_value") if new else None,
            "signal_function": source["signal_function"],
            "signal_key": source["signal_key"],
            "previous_continuous_active_sessions": old.get("continuous_active_sessions") if old else None,
            "current_continuous_active_sessions": new.get("continuous_active_sessions") if new else None,
        })

    counts = {event: sum(row["event_type"] == event for row in events) for event in EVENT_TYPES}
    return {
        "schema_version": 1,
        "report": "czsc_daily_candidate_history_diff",
        "previous_data_date": previous_date,
        "current_data_date": current_date,
        "sample_scope": {
            "requested_symbols": EXPECTED_SYMBOLS,
            "full_market_scan": False,
            "same_symbol_membership_verified": True,
            "symbols": sorted(current_symbols),
        },
        "comparison_semantics": (
            "新出现: candidate identity exists only in current report; 持续: identity exists "
            "in both reports with the same native signal value; 信号变化: identity exists in "
            "both reports but native signal value changed; 消失: identity exists only in "
            "previous report. 消失 means absent from the current candidate table, not a sell instruction."
        ),
        "source": {
            "czsc_version": current_version,
            "previous_exact_hfq": previous["source"]["exact_hfq"],
            "current_exact_hfq": current["source"]["exact_hfq"],
            "previous_source_receipts": previous["source"].get("source_receipts", []),
            "current_source_receipts": current["source"].get("source_receipts", []),
        },
        "summary": {
            "status": "PASS",
            "previous_candidate_rows": len(before),
            "current_candidate_rows": len(after),
            "event_rows": len(events),
            "by_event_type": counts,
        },
        "events": events,
    }


def write_outputs(result: dict[str, Any], json_path: str, csv_path: str) -> None:
    json_output = Path(json_path)
    csv_output = Path(csv_path)
    json_output.parent.mkdir(parents=True, exist_ok=True)
    csv_output.parent.mkdir(parents=True, exist_ok=True)
    json_output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with csv_output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(result["events"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", required=True, help="previous trading day's candidate JSON")
    parser.add_argument("--current", required=True, help="current trading day's candidate JSON")
    parser.add_argument("--output-json", default="reports/czsc_candidate_history_diff.json")
    parser.add_argument("--output-csv", default="reports/czsc_candidate_history_diff.csv")
    args = parser.parse_args()
    previous = json.loads(Path(args.previous).read_text(encoding="utf-8"))
    current = json.loads(Path(args.current).read_text(encoding="utf-8"))
    result = compare_daily_candidates(previous, current)
    write_outputs(result, args.output_json, args.output_csv)
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print(f"JSON: {args.output_json}")
    print(f"CSV: {args.output_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
