"""Read-only, bounded CNEquity validation for the CZSC target-board universe.

This script never writes to the CNEquity lake, performs backfills, calls iWencai,
or starts a scan/training/backtest. It checks full PIT membership for one date,
then reads HFQ bars and trading status for a deterministic, board-stratified sample.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

from ashare_quant.chan.universe import filter_target_board_universe
from ashare_quant.data.cne_adapter import CNEquityAdapter


BOARD_PREFIXES = {
    "sh_main": ("600", "601", "603", "605"),
    "star": ("688", "689"),
    "sz_main": ("000", "001", "002", "003"),
    "chinext": ("300", "301"),
}


def board_of(symbol: str) -> str:
    prefix = symbol[:3]
    for board, prefixes in BOARD_PREFIXES.items():
        if prefix in prefixes:
            return board
    return "other"


def stratified_sample(symbols: list[str], per_board: int) -> list[str]:
    grouped: dict[str, list[str]] = {name: [] for name in BOARD_PREFIXES}
    for symbol in sorted(symbols):
        board = board_of(symbol)
        if board in grouped and len(grouped[board]) < per_board:
            grouped[board].append(symbol)
    return [symbol for board in BOARD_PREFIXES for symbol in grouped[board]]


def receipt_summary(receipts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for item in receipts:
        receipt = item.get("receipt", {})
        result.append({
            "dataset": item.get("dataset"),
            "replayable": receipt.get("replayable"),
            "dependencies": receipt.get("dependencies", {}),
        })
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default=r"F:\cnequity")
    parser.add_argument("--as-of", default="2026-11-20")
    parser.add_argument("--start-date", default="2026-11-10")
    parser.add_argument("--per-board-sample", type=int, default=5)
    parser.add_argument("--output", type=Path, help="Optional JSON report path; lake remains read-only.")
    args = parser.parse_args()

    if args.start_date > args.as_of:
        parser.error("--start-date must be <= --as-of")
    if args.per_board_sample < 1:
        parser.error("--per-board-sample must be >= 1")

    report: dict[str, Any] = {
        "schema_version": 1,
        "diagnostic": "cnequity_readonly_target_board_sample",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": str(Path(args.data_root)),
        "as_of_date": args.as_of,
        "bar_window": {"start": args.start_date, "end": args.as_of},
        "limits": {
            "read_only": True,
            "network_access": False,
            "lake_writes": False,
            "backfill": False,
            "iwencai_requests": False,
            "full_market_bar_load": False,
            "detailed_bar_sample_per_board": args.per_board_sample,
            "training": False,
            "backtest": False,
            "czsc_scan": False,
        },
        "checks": {},
        "status": "FAIL",
    }

    try:
        adapter = CNEquityAdapter(data_root=args.data_root)

        sessions = adapter.trading_calendar(args.start_date, args.as_of)
        report["checks"]["trading_calendar"] = {
            "status": "PASS" if args.as_of in sessions else "FAIL",
            "session_count": len(sessions),
            "as_of_is_session": args.as_of in sessions,
            "first_session": sessions[0] if sessions else None,
            "last_session": sessions[-1] if sessions else None,
        }
        if args.as_of not in sessions:
            raise RuntimeError(f"{args.as_of} is not a trading session in CNEquity calendar")

        pit = adapter.point_in_time_universe(args.as_of)
        all_symbols = pit["instrument"].cast(pl.String).to_list()
        target = filter_target_board_universe(pit)
        target_symbols = target["instrument"].cast(pl.String).to_list()
        board_counts = dict(Counter(board_of(symbol) for symbol in target_symbols))
        other_count = len(all_symbols) - len(target_symbols)
        report["checks"]["pit_target_board_universe"] = {
            "status": "PASS" if target_symbols else "FAIL",
            "pit_symbol_count": len(all_symbols),
            "target_board_symbol_count": len(target_symbols),
            "excluded_non_target_count": other_count,
            "board_counts": board_counts,
            "duplicate_target_symbols": len(target_symbols) - len(set(target_symbols)),
            "sample_symbols": target_symbols[:10],
        }
        if not target_symbols:
            raise RuntimeError("Target-board filter returned an empty universe")
        if len(target_symbols) != len(set(target_symbols)):
            raise RuntimeError("Target-board universe contains duplicate symbols")

        sample = stratified_sample(target_symbols, args.per_board_sample)
        if not sample:
            raise RuntimeError("Could not form a target-board stratified sample")

        bars = adapter.daily_bars(sample, args.start_date, args.as_of)
        bar_dates = sorted(bars["date"].cast(pl.String).unique().to_list())
        close_symbols = set(
            bars.filter(pl.col("date").cast(pl.String) == args.as_of)["instrument"].to_list()
        )
        missing_close = sorted(set(sample) - close_symbols)
        report["checks"]["sample_hfq_daily_bars"] = {
            "status": "PASS" if not missing_close else "FAIL",
            "sample_symbol_count": len(sample),
            "sample_symbols": sample,
            "bar_rows": bars.height,
            "bar_date_count": len(bar_dates),
            "first_bar_date": bar_dates[0] if bar_dates else None,
            "last_bar_date": bar_dates[-1] if bar_dates else None,
            "as_of_close_symbol_count": len(close_symbols),
            "missing_as_of_close_symbols": missing_close,
            "adj_is_exact_all_true": bool(bars["adj_is_exact"].all()),
            "null_adj_is_exact_count": bars["adj_is_exact"].null_count(),
        }
        if missing_close:
            raise RuntimeError(f"Sample has no {args.as_of} close for: {missing_close}")

        status = adapter.trading_status(sample, args.as_of, args.as_of)
        status_symbols = set(
            status.filter(pl.col("date").cast(pl.String) == args.as_of)["instrument"].to_list()
        )
        missing_status = sorted(set(sample) - status_symbols)
        unknown_status = status.filter(
            pl.col("date").cast(pl.String) == args.as_of
        ).filter(pl.col("is_trading").is_null() | pl.col("status").is_null()).height
        nontrading = status.filter(
            (pl.col("date").cast(pl.String) == args.as_of) & (~pl.col("is_trading"))
        )["instrument"].to_list()
        report["checks"]["sample_trading_status"] = {
            "status": "PASS" if not missing_status and not unknown_status and not nontrading else "FAIL",
            "sample_symbol_count": len(sample),
            "status_rows": status.height,
            "covered_symbol_count": len(status_symbols),
            "missing_status_symbols": missing_status,
            "unknown_state_rows": unknown_status,
            "nontrading_symbols_with_bars_universe_membership": nontrading,
        }
        if missing_status or unknown_status or nontrading:
            raise RuntimeError(
                "Sample trading-status validation failed: "
                f"missing={missing_status}, unknown={unknown_status}, nontrading={nontrading}"
            )

        report["source_receipts"] = receipt_summary(adapter.source_receipts)
        report["source_revisions"] = adapter.source_revision_map
        report["source_contract_fingerprints"] = adapter.source_contract_fingerprints
        report["status"] = "PASS"
    except Exception as exc:
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        try:
            report["source_receipts"] = receipt_summary(adapter.source_receipts)  # type: ignore[possibly-undefined]
        except Exception:
            report["source_receipts"] = []

    rendered = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
        print(f"\nREPORT_WRITTEN={args.output}")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
