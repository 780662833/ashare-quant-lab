"""Run the versioned CZSC buy-point evidence rules on at most 20 PIT sample symbols.

Read-only only: CNEquity receipts are retained; no iWencai, writes, backfill,
training, backtest, or full-market scan.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import polars as pl

from ashare_quant.chan.buy_points import detect_buy_points
from ashare_quant.chan.engine import build_czsc_daily_analyzer
from ashare_quant.chan.universe import BOARD_PREFIXES
from ashare_quant.data.cne_adapter import CNEquityAdapter
from diagnose_czsc_sample import select_stratified_symbols


def run_diagnostic(*, data_root: str, start_date: str, as_of_date: str,
                   per_board: int = 5) -> dict[str, Any]:
    if start_date > as_of_date or not 1 <= per_board <= 5:
        raise ValueError("invalid date range or per_board; maximum is 20 symbols")
    adapter = CNEquityAdapter(data_root=data_root)
    sessions = adapter.trading_calendar(start_date, as_of_date)
    if as_of_date not in sessions:
        raise RuntimeError(f"{as_of_date} is not a trading session")
    universe = adapter.point_in_time_universe(as_of_date)
    samples = select_stratified_symbols(universe, per_board)
    if any(not values for values in samples.values()):
        raise RuntimeError("one or more target boards have no PIT sample")
    symbols = [s for board in BOARD_PREFIXES for s in samples[board]]
    bars = adapter.daily_bars(symbols, start_date, as_of_date)
    required = {"instrument", "date", "adj_open", "adj_high", "adj_low",
                "adj_close", "volume", "amount", "adj_is_exact"}
    if required.difference(bars.columns):
        raise RuntimeError(f"missing columns: {sorted(required.difference(bars.columns))}")
    if bars.is_empty() or bars["adj_is_exact"].null_count() or not bars["adj_is_exact"].all():
        raise RuntimeError("empty bars or non-exact HFQ data")
    if bars.select(pl.struct(["instrument", "date"]).is_duplicated().any()).item():
        raise RuntimeError("duplicate instrument/date bars")
    if bars.filter(pl.col("date").cast(pl.String) > as_of_date).height:
        raise RuntimeError("future bars returned")

    report: dict[str, Any] = {
        "schema_version": 1,
        "diagnostic": "czsc_buy_point_evidence_sample",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": data_root,
        "start_date": start_date,
        "as_of_date": as_of_date,
        "limits": {"read_only": True, "network_access": False, "lake_writes": False,
                   "backfill": False, "iwencai_requests": False, "training": False,
                   "backtest": False, "full_market_scan": False,
                   "max_symbols": per_board * len(BOARD_PREFIXES)},
        "board_samples": {k: v for k, v in samples.items()},
        "bar_panel": {"requested_symbols": len(symbols),
                      "returned_symbols": bars["instrument"].n_unique(),
                      "rows": bars.height, "first_date": str(bars["date"].min()),
                      "last_date": str(bars["date"].max()), "exact_hfq": True},
        "symbol_results": [],
        "source_receipts": [
            {"dataset": item["dataset"],
             "replayable": item["receipt"].get("replayable") is True,
             "dependencies": item["receipt"].get("dependencies", {})}
            for item in adapter.source_receipts
        ],
        "source_revisions": adapter.source_revision_map,
    }
    for board, board_symbols in samples.items():
        for symbol in board_symbols:
            one = bars.filter(pl.col("instrument") == symbol).sort("date")
            item: dict[str, Any] = {"board": board, "instrument": symbol,
                                    "bar_count": one.height,
                                    "last_bar_date": str(one["date"].max()) if one.height else None}
            try:
                if one.is_empty() or not one.filter(
                    pl.col("date").cast(pl.String) == as_of_date
                ).height:
                    raise RuntimeError("missing as-of-date bar")
                analyzer = build_czsc_daily_analyzer(one, instrument=symbol)
                item.update({"status": "PASS", "analysis": detect_buy_points(
                    analyzer, instrument=symbol)})
            except Exception as exc:
                item.update({"status": "FAIL", "error_type": type(exc).__name__,
                             "error": str(exc)[:500]})
            report["symbol_results"].append(item)
    try:
        report["czsc_version"] = version("czsc")
    except PackageNotFoundError:
        report["czsc_version"] = None
    passed = sum(x["status"] == "PASS" for x in report["symbol_results"])
    counts = {"1B": 0, "2B": 0, "3B": 0}
    status_counts: dict[str, int] = {}
    for row in report["symbol_results"]:
        for signal in row.get("analysis", {}).get("signals", []):
            counts[signal["point_type"]] += 1
            status_counts[signal["status"]] = status_counts.get(signal["status"], 0) + 1
    report["summary"] = {"status": "PASS" if passed == len(symbols) else "FAIL",
                         "requested_symbols": len(symbols), "passed_symbols": passed,
                         "failed_symbols": len(symbols) - passed,
                         "signal_counts": counts, "signal_status_counts": status_counts}
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default=r"F:\\cnequity")
    parser.add_argument("--start-date", default="2026-01-01")
    parser.add_argument("--as-of-date", default="2026-11-20")
    parser.add_argument("--per-board", type=int, default=5)
    parser.add_argument("--output", default="reports/czsc_buy_point_evidence_20261120.json")
    args = parser.parse_args()
    try:
        report = run_diagnostic(data_root=args.data_root, start_date=args.start_date,
                                as_of_date=args.as_of_date, per_board=args.per_board)
    except Exception as exc:
        report = {"diagnostic": "czsc_buy_point_evidence_sample", "status": "FAIL",
                  "error_type": type(exc).__name__, "error": str(exc)[:1000],
                  "read_only": True}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\\n",
                      encoding="utf-8")
    print(json.dumps(report.get("summary", report), ensure_ascii=False, indent=2))
    print(f"REPORT: {output}")
    return 0 if report.get("summary", {}).get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
