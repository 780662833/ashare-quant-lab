"""Run the existing iWencai pre-screen followed by CZSC native 1B/2B/3B scanning.

The script only scans the Wencai-returned PIT-intersected candidates. It does not
write to CNEquity, backfill, train, backtest, or place orders.
"""
from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import polars as pl

from ashare_quant.chan.buy_points import DEFAULT_WARMUP_BARS, generate_native_buy_points
from ashare_quant.chan.engine import build_czsc_daily_analyzer
from ashare_quant.chan.screening.wencai import query_wencai_candidates
from ashare_quant.chan.universe import BOARD_PREFIXES, filter_target_board_universe
from ashare_quant.data.cne_adapter import CNEquityAdapter

CSV_FIELDS = (
    "data_date", "instrument", "board", "point_type", "candidate_status",
    "signal_first_date", "signal_last_active_date", "continuous_active_sessions",
    "signal_function", "signal_key", "native_signal_value", "current_signal_valid",
    "exact_hfq", "czsc_version", "source_datasets", "source_receipts_replayable",
)


def _board_for(symbol: str) -> str:
    for board, prefixes in BOARD_PREFIXES.items():
        if symbol[:3] in prefixes:
            return board
    raise ValueError(f"Symbol is outside the configured SH/SZ target boards: {symbol}")


def run_screen(
    *,
    data_root: str,
    query: str,
    start_date: str,
    as_of_date: str,
    warmup_bars: int = DEFAULT_WARMUP_BARS,
    adapter: CNEquityAdapter | None = None,
    wencai_getter: Callable[..., Any] | None = None,
    analyzer_builder: Callable[..., Any] | None = None,
    signal_generator: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the existing Wencai adapter, then CZSC on its matched candidates."""
    if not query.strip():
        raise ValueError("query must not be empty")
    if start_date > as_of_date:
        raise ValueError("start_date must be <= as_of_date")
    if warmup_bars < 1:
        raise ValueError("warmup_bars must be >= 1")

    adapter = adapter or CNEquityAdapter(data_root=data_root)
    analyzer_builder = analyzer_builder or build_czsc_daily_analyzer
    signal_generator = signal_generator or generate_native_buy_points

    sessions = adapter.trading_calendar(start_date, as_of_date)
    if as_of_date not in sessions:
        raise RuntimeError(f"{as_of_date} is not an official trading session")

    pit_universe = filter_target_board_universe(adapter.point_in_time_universe(as_of_date))
    if pit_universe.is_empty():
        raise RuntimeError("CNEquity PIT universe has no supported target-board securities")

    # Reuse the existing adapter unchanged: it owns ST exclusion, code
    # normalization, de-duplication, PIT intersection, and fail-closed checks.
    wencai = query_wencai_candidates(
        query=query,
        pit_universe=pit_universe,
        getter=wencai_getter,
    )
    symbols = list(wencai.matched_symbols)
    if not symbols:
        raise RuntimeError("Wencai returned no matched target-board candidates")

    bars = adapter.daily_bars(symbols, start_date, as_of_date)
    required = {
        "instrument", "date", "adj_open", "adj_high", "adj_low",
        "adj_close", "volume", "amount", "adj_is_exact",
    }
    missing = required.difference(bars.columns)
    if missing:
        raise RuntimeError(f"CNEquity daily bars missing columns: {sorted(missing)}")
    if bars.is_empty():
        raise RuntimeError("CNEquity returned no HFQ daily bars for Wencai candidates")
    if bars.select(pl.struct(["instrument", "date"]).is_duplicated().any()).item():
        raise RuntimeError("CNEquity returned duplicate instrument/date bars")
    if bars["adj_is_exact"].null_count() or not bars["adj_is_exact"].all():
        raise RuntimeError("CNEquity returned missing or non-exact HFQ evidence")
    if bars.filter(pl.col("date").cast(pl.String) > as_of_date).height:
        raise RuntimeError("CNEquity returned future daily bars")
    unexpected = sorted(set(bars["instrument"].to_list()) - set(symbols))
    if unexpected:
        raise RuntimeError(
            f"CNEquity returned symbols outside the Wencai candidate list: {unexpected[:5]}"
        )

    receipts = adapter.source_receipts
    source_datasets = sorted({
        str(item.get("dataset")) for item in receipts
        if isinstance(item, dict) and item.get("dataset")
    })
    receipts_replayable = bool(receipts) and all(
        isinstance(item, dict)
        and item.get("receipt", {}).get("replayable") is True
        for item in receipts
    )
    report: dict[str, Any] = {
        "schema_version": 1,
        "diagnostic": "wencai_screened_czsc_native_scan",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "query": {
            "text": wencai.query,
            "effective_text": wencai.effective_query,
            "sha256": wencai.query_sha256,
            "fetched_at": wencai.fetched_at,
            "returned_rows": wencai.returned_rows,
            "unique_returned_symbols": len(wencai.unique_returned_symbols),
            "excluded_st_rows": wencai.excluded_st_rows,
            "matched_target_board_symbols": len(wencai.matched_symbols),
            "unmatched_symbols": list(wencai.unmatched_symbols),
        },
        "data_window": {"start_date": start_date, "as_of_date": as_of_date},
        "scope": {
            "universe": "CNEquity PIT SH/SZ mainboard+ChiNext+STAR",
            "scan_scope": "Wencai candidates only; not an unconditional all-symbol CZSC scan",
            "candidate_symbols": symbols,
            "requested_symbols": len(symbols),
            "full_market_pre_screen": True,
            "max_wencai_rows": 99,
        },
        "limits": {
            "read_only": True,
            "cn_equity_lake_writes": False,
            "backfill": False,
            "training": False,
            "backtest": False,
            "orders": False,
            "native_signal_functions_modified": False,
            "wencai_adapter_reused": True,
        },
        "signal_engine": "czsc.generate_czsc_signals",
        "source_receipts": receipts,
        "source_revisions": adapter.source_revision_map,
        "source_receipts_replayable": receipts_replayable,
        "symbol_results": [],
        "candidates": [],
    }

    for symbol in symbols:
        one = bars.filter(pl.col("instrument") == symbol).sort("date")
        item: dict[str, Any] = {
            "instrument": symbol,
            "board": _board_for(symbol),
            "bar_count": one.height,
            "last_bar_date": str(one["date"].max()) if one.height else None,
            "amount_null_rows": one["amount"].null_count() if one.height else 0,
        }
        try:
            if one.is_empty():
                raise RuntimeError("No daily bars returned for Wencai candidate")
            if not one.filter(pl.col("date").cast(pl.String) == as_of_date).height:
                raise RuntimeError("Missing as-of-date daily bar")
            analyzer = analyzer_builder(one, instrument=symbol)
            raw_bars = getattr(analyzer, "bars_raw", None)
            if not raw_bars:
                raise RuntimeError("CZSC analyzer did not expose bars_raw")
            analysis = signal_generator(
                list(raw_bars),
                instrument=symbol,
                start_date=start_date,
                warmup_bars=warmup_bars,
            )
            item.update({
                "status": "PASS",
                "signal_counts": analysis.get("signal_counts", {}),
                "signal_lifecycle": analysis.get("signal_lifecycle", []),
                "signal_rule_version": analysis.get("signal_rule_version"),
                "czsc_version": analysis.get("czsc_version"),
                "output_rows": analysis.get("output_rows"),
            })
            for lifecycle in analysis.get("signal_lifecycle", []):
                if (
                    lifecycle.get("end_reason") != "window_end"
                    or lifecycle.get("last_active_date") != as_of_date
                ):
                    continue
                first_date = lifecycle.get("first_date")
                item_candidate = {
                    "data_date": as_of_date,
                    "instrument": symbol,
                    "board": item["board"],
                    "point_type": lifecycle["point_type"],
                    "candidate_status": "当日新出现" if first_date == as_of_date else "历史延续",
                    "signal_first_date": first_date,
                    "signal_last_active_date": lifecycle["last_active_date"],
                    "continuous_active_sessions": int(lifecycle["active_session_count"]),
                    "signal_function": lifecycle["signal_function"],
                    "signal_key": lifecycle["signal_key"],
                    "native_signal_value": lifecycle["signal_value"],
                    "current_signal_valid": True,
                    "exact_hfq": True,
                    "czsc_version": analysis.get("czsc_version"),
                    "source_datasets": ";".join(source_datasets),
                    "source_receipts_replayable": receipts_replayable,
                }
                report["candidates"].append(item_candidate)
        except Exception as exc:
            item.update({
                "status": "FAIL",
                "error_type": type(exc).__name__,
                "error": str(exc)[:500],
            })
        report["symbol_results"].append(item)

    report["candidates"].sort(
        key=lambda row: (row["point_type"], row["instrument"], row["signal_key"])
    )
    passed = sum(row["status"] == "PASS" for row in report["symbol_results"])
    failed = len(symbols) - passed
    point_counts = {
        point: sum(row["point_type"] == point for row in report["candidates"])
        for point in ("1B", "2B", "3B")
    }
    status_counts = {
        status: sum(row["candidate_status"] == status for row in report["candidates"])
        for status in ("当日新出现", "历史延续")
    }
    report["summary"] = {
        "status": "PASS" if failed == 0 else ("PARTIAL" if passed else "FAIL"),
        "requested_symbols": len(symbols),
        "passed_symbols": passed,
        "failed_symbols": failed,
        "candidate_rows": len(report["candidates"]),
        "by_point_type": point_counts,
        "by_candidate_status": status_counts,
    }
    return report


def write_outputs(report: dict[str, Any], json_path: str, csv_path: str) -> None:
    json_output, csv_output = Path(json_path), Path(csv_path)
    json_output.parent.mkdir(parents=True, exist_ok=True)
    csv_output.parent.mkdir(parents=True, exist_ok=True)
    json_output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    with csv_output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(report["candidates"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default=r"F:\cnequity")
    parser.add_argument(
        "--query", required=True,
        help="Existing iWencai natural-language screening condition",
    )
    parser.add_argument(
        "--start-date", required=True,
        help="First date included in CZSC signal output",
    )
    parser.add_argument(
        "--as-of-date", required=True,
        help="Latest CNEquity trading date to scan",
    )
    parser.add_argument("--warmup-bars", type=int, default=DEFAULT_WARMUP_BARS)
    parser.add_argument("--output-json", default="reports/wencai_czsc_scan.json")
    parser.add_argument("--output-csv", default="reports/wencai_czsc_candidates.csv")
    args = parser.parse_args()

    try:
        report = run_screen(
            data_root=args.data_root,
            query=args.query,
            start_date=args.start_date,
            as_of_date=args.as_of_date,
            warmup_bars=args.warmup_bars,
        )
    except Exception as exc:
        report = {
            "schema_version": 1,
            "diagnostic": "wencai_screened_czsc_native_scan",
            "summary": {"status": "FAIL"},
            "error_type": type(exc).__name__,
            "error": str(exc)[:1000],
            "limits": {"read_only": True, "cn_equity_lake_writes": False},
        }
    write_outputs(report, args.output_json, args.output_csv)
    print(json.dumps(report.get("summary", {}), ensure_ascii=False, indent=2))
    if report.get("error"):
        print(f"ERROR: {report['error']}")
    print(f"JSON: {args.output_json}")
    print(f"CSV: {args.output_csv}")
    return 0 if report.get("summary", {}).get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
