"""Read-only CZSC calculation smoke test on a bounded, stratified CNEquity sample.

This script reads a PIT universe and daily bars for at most 20 symbols. It does not
write to the CNEquity lake, backfill data, call iWencai, train models, backtest,
or run a full-market scan.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import polars as pl

from ashare_quant.chan.engine import build_czsc_daily_analyzer
from ashare_quant.chan.universe import BOARD_PREFIXES, filter_target_board_universe
from ashare_quant.data.cne_adapter import CNEquityAdapter


def _stable_sample(symbols: list[str], count: int) -> list[str]:
    """Choose a repeatable, well-distributed sample independent of row ordering."""
    ranked = sorted(
        set(symbols),
        key=lambda symbol: hashlib.sha256(symbol.encode("utf-8")).hexdigest(),
    )
    if len(ranked) <= count:
        return ranked
    if count == 1:
        return [ranked[len(ranked) // 2]]
    last = len(ranked) - 1
    indexes = [round(i * last / (count - 1)) for i in range(count)]
    return [ranked[index] for index in indexes]


def select_stratified_symbols(universe: pl.DataFrame, per_board: int) -> dict[str, list[str]]:
    """Select a deterministic sample from each supported target board."""
    admitted = filter_target_board_universe(universe)
    symbols = admitted["instrument"].cast(pl.String).to_list()
    selected: dict[str, list[str]] = {}
    for board, prefixes in BOARD_PREFIXES.items():
        board_symbols = [
            symbol for symbol in symbols
            if symbol[:3] in prefixes
        ]
        selected[board] = _stable_sample(board_symbols, per_board)
    return selected


def _safe_structure_metadata(analyzer: Any) -> dict[str, Any]:
    """Report only structure attributes exposed by the installed CZSC object."""
    metadata: dict[str, Any] = {}
    for name in ("bi_list", "ubi", "bars_raw", "bars_ubi", "fx_list", "finished_bis", "zs_list"):
        try:
            value = getattr(analyzer, name)
        except Exception:
            continue
        if value is None:
            metadata[name] = {"available": True, "count": 0}
        elif isinstance(value, (list, tuple)):
            metadata[name] = {"available": True, "count": len(value)}
        else:
            metadata[name] = {"available": True, "type": type(value).__name__}
    return metadata


def run_diagnostic(
    *,
    data_root: str,
    start_date: str,
    as_of_date: str,
    per_board: int,
) -> dict[str, Any]:
    if start_date > as_of_date:
        raise ValueError("--start-date must be <= --as-of-date")
    if per_board < 1 or per_board > 5:
        raise ValueError("--per-board must be between 1 and 5 (maximum 20 symbols total)")

    report: dict[str, Any] = {
        "schema_version": 1,
        "diagnostic": "czsc_readonly_stratified_sample",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": str(Path(data_root)),
        "start_date": start_date,
        "as_of_date": as_of_date,
        "limits": {
            "read_only": True,
            "network_access": False,
            "lake_writes": False,
            "backfill": False,
            "iwencai_requests": False,
            "training": False,
            "backtest": False,
            "full_market_scan": False,
            "max_symbols": per_board * len(BOARD_PREFIXES),
        },
        "board_samples": {},
        "symbol_results": [],
        "source_receipts": [],
        "source_revisions": {},
    }

    adapter = CNEquityAdapter(data_root=data_root)
    sessions = adapter.trading_calendar(start_date, as_of_date)
    report["calendar"] = {
        "status": "PASS" if as_of_date in sessions else "FAIL",
        "session_count": len(sessions),
        "first_session": sessions[0],
        "last_session": sessions[-1],
        "as_of_is_session": as_of_date in sessions,
    }
    if as_of_date not in sessions:
        raise RuntimeError(f"{as_of_date} is not a trading session")

    universe = adapter.point_in_time_universe(as_of_date)
    board_samples = select_stratified_symbols(universe, per_board)
    empty_boards = [board for board, symbols in board_samples.items() if not symbols]
    report["board_samples"] = {
        board: {"count": len(symbols), "symbols": symbols}
        for board, symbols in board_samples.items()
    }
    if empty_boards:
        raise RuntimeError(f"No PIT symbols found for target board(s): {empty_boards}")

    symbols = [symbol for board in BOARD_PREFIXES for symbol in board_samples[board]]
    bars = adapter.daily_bars(symbols, start_date, as_of_date)
    report["bar_panel"] = {
        "symbols_requested": len(symbols),
        "symbols_returned": bars["instrument"].n_unique(),
        "rows": bars.height,
        "first_date": str(bars["date"].min()),
        "last_date": str(bars["date"].max()),
        "exact_hfq": bool(bars["adj_is_exact"].all()) and bars["adj_is_exact"].null_count() == 0,
    }

    for board, board_symbols in board_samples.items():
        for symbol in board_symbols:
            one = bars.filter(pl.col("instrument") == symbol).sort("date")
            result: dict[str, Any] = {
                "board": board,
                "instrument": symbol,
                "bar_count": one.height,
                "first_bar_date": str(one["date"].min()) if one.height else None,
                "last_bar_date": str(one["date"].max()) if one.height else None,
                "has_as_of_bar": bool(
                    one.filter(pl.col("date").cast(pl.String) == as_of_date).height
                ) if one.height else False,
            }
            try:
                if one.height == 0:
                    raise RuntimeError("No daily bars returned")
                if not result["has_as_of_bar"]:
                    raise RuntimeError("Missing as-of-date daily bar")
                analyzer = build_czsc_daily_analyzer(one, instrument=symbol)
                result.update({
                    "status": "PASS",
                    "analyzer_type": type(analyzer).__name__,
                    "structure_metadata": _safe_structure_metadata(analyzer),
                })
            except Exception as exc:
                result.update({
                    "status": "FAIL",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:500],
                })
            report["symbol_results"].append(result)

    try:
        report["czsc_version"] = version("czsc")
    except PackageNotFoundError:
        report["czsc_version"] = None

    report["source_receipts"] = [
        {
            "dataset": item["dataset"],
            "replayable": item["receipt"].get("replayable") is True,
            "dependencies": item["receipt"].get("dependencies", {}),
        }
        for item in adapter.source_receipts
    ]
    report["source_revisions"] = adapter.source_revision_map
    passed = sum(item["status"] == "PASS" for item in report["symbol_results"])
    report["summary"] = {
        "requested_symbols": len(symbols),
        "passed_symbols": passed,
        "failed_symbols": len(symbols) - passed,
        "status": "PASS" if passed == len(symbols) else "FAIL",
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default=r"F:\cnequity")
    parser.add_argument("--start-date", default="2026-01-01")
    parser.add_argument("--as-of-date", default="2026-11-20")
    parser.add_argument("--per-board", type=int, default=5)
    parser.add_argument(
        "--output",
        default="reports/czsc_readonly_sample_20261120.json",
    )
    args = parser.parse_args()

    try:
        report = run_diagnostic(
            data_root=args.data_root,
            start_date=args.start_date,
            as_of_date=args.as_of_date,
            per_board=args.per_board,
        )
    except Exception as exc:
        report = {
            "schema_version": 1,
            "diagnostic": "czsc_readonly_stratified_sample",
            "status": "FAIL",
            "error_type": type(exc).__name__,
            "error": str(exc)[:1000],
            "read_only": True,
        }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(report.get("summary", report), ensure_ascii=False, indent=2, default=str))
    print(f"REPORT: {output}")
    return 0 if report.get("summary", {}).get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
