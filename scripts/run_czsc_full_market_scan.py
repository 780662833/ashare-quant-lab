"""Read-only daily CZSC native 1B/2B/3B scan across the CNEquity SH/SZ target universe.

Single-process, sequential batches. No iWencai dependency, lake writes, backfill,
training, backtest, or orders. A run lock prevents overlapping executions.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

from ashare_quant.chan.buy_points import DEFAULT_WARMUP_BARS, generate_native_buy_points
from ashare_quant.chan.engine import build_czsc_daily_analyzer
from ashare_quant.chan.universe import BOARD_PREFIXES, filter_target_board_universe
from ashare_quant.data.cne_adapter import CNEquityAdapter

CSV_FIELDS = (
    "data_date", "instrument", "board", "point_type", "event_status",
    "signal_first_date", "signal_last_active_date", "continuous_active_sessions",
    "signal_function", "signal_key", "native_signal_value", "current_signal_valid",
    "exact_hfq", "czsc_version", "source_datasets", "source_receipts_replayable",
    "error_type", "error",
)


def _board_for(symbol: str) -> str:
    for board, prefixes in BOARD_PREFIXES.items():
        if symbol[:3] in prefixes:
            return board
    raise ValueError(f"Symbol is outside target SH/SZ boards: {symbol}")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _atomic_write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _select_symbols(symbols: list[str], limit: int | None) -> list[str]:
    """Return a deterministic board-balanced subset when a smoke-test limit is set."""
    if limit is None:
        return symbols
    if limit < 1:
        raise ValueError("symbol_limit must be >= 1")
    by_board = {board: [symbol for symbol in symbols if _board_for(symbol) == board] for board in BOARD_PREFIXES}
    selected: list[str] = []
    while len(selected) < limit:
        progressed = False
        for board in BOARD_PREFIXES:
            if by_board[board]:
                selected.append(by_board[board].pop(0))
                progressed = True
                if len(selected) == limit:
                    break
        if not progressed:
            break
    return selected


def _read_batch_with_isolation(adapter, symbols, start_date, as_of_date, minimum_isolation_batch=1, attempt_budget=25, _attempts=None):
    """Split failed batches to isolate bad symbols, with a bounded retry budget."""
    if _attempts is None:
        _attempts = [0]
    _attempts[0] += 1
    if _attempts[0] > attempt_budget:
        error = RuntimeError(f"batch isolation attempt budget exhausted ({attempt_budget})")
        return pl.DataFrame(), {symbol: error for symbol in symbols}
    try:
        bars = adapter.daily_bars(symbols, start_date, as_of_date)
        if bars.select(pl.struct(["instrument", "date"]).is_duplicated().any()).item():
            raise RuntimeError("duplicate instrument/date rows in CNEquity batch")
        if bars.filter(pl.col("date").cast(pl.String) > as_of_date).height:
            raise RuntimeError("future daily bars returned by CNEquity batch")
        return bars, {}
    except Exception as exc:
        if len(symbols) <= minimum_isolation_batch:
            return pl.DataFrame(), {symbol: exc for symbol in symbols}
        midpoint = len(symbols) // 2
        left_bars, left_errors = _read_batch_with_isolation(adapter, symbols[:midpoint], start_date, as_of_date, minimum_isolation_batch, attempt_budget, _attempts)
        right_bars, right_errors = _read_batch_with_isolation(adapter, symbols[midpoint:], start_date, as_of_date, minimum_isolation_batch, attempt_budget, _attempts)
        frames = [frame for frame in (left_bars, right_bars) if not frame.is_empty()]
        combined = pl.concat(frames, how="vertical_relaxed") if frames else pl.DataFrame()
        return combined, {**left_errors, **right_errors}
def run_full_market_scan(
    *,
    data_root: str,
    start_date: str,
    as_of_date: str,
    batch_size: int = 200,
    warmup_bars: int = DEFAULT_WARMUP_BARS,
    symbol_limit: int | None = None,
    adapter: CNEquityAdapter | None = None,
) -> dict[str, Any]:
    if start_date > as_of_date:
        raise ValueError("start_date must be <= as_of_date")
    if batch_size < 1 or warmup_bars < 1:
        raise ValueError("batch_size and warmup_bars must be >= 1")

    adapter = adapter or CNEquityAdapter(data_root=data_root)
    sessions = adapter.trading_calendar(start_date, as_of_date)
    if as_of_date not in sessions:
        raise RuntimeError(f"{as_of_date} is not an official trading session")

    universe = filter_target_board_universe(adapter.point_in_time_universe(as_of_date))
    symbols = sorted(universe["instrument"].to_list())
    total_universe_symbols = len(symbols)
    symbols = _select_symbols(symbols, symbol_limit)
    if not symbols:
        raise RuntimeError("CNEquity returned an empty target-board PIT universe")

    report: dict[str, Any] = {
        "schema_version": 1,
        "diagnostic": "czsc_full_market_native_daily_scan",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": data_root,
        "data_window": {"start_date": start_date, "as_of_date": as_of_date},
        "scope": {
            "universe": "CNEquity PIT SH/SZ mainboard+ChiNext+STAR",
            "universe_symbols": total_universe_symbols,
            "selected_symbols": len(symbols),
            "symbol_limit": symbol_limit,
            "universe_symbols_by_board": {
                board: sum(_board_for(symbol) == board for symbol in symbols)
                for board in BOARD_PREFIXES
            },
            "scan_mode": "single_process_sequential_batches",
            "batch_size": batch_size,
            "wencai_prefilter": False,
        },
        "limits": {
            "read_only": True, "network_access": False, "lake_writes": False,
            "backfill": False, "training": False, "backtest": False, "orders": False,
            "native_signal_functions_modified": False,
        },
        "signal_engine": "czsc.generate_czsc_signals",
        "signal_functions": [
            "cxt_first_buy_V221126", "cxt_second_bs_V230320", "cxt_third_buy_V230228"
        ],
        "symbol_results": [],
        "signal_events": [],
        "source_receipts": [],
    }

    for offset in range(0, len(symbols), batch_size):
        batch = symbols[offset: offset + batch_size]
        bars, batch_errors = _read_batch_with_isolation(adapter, batch, start_date, as_of_date)
        returned = set(bars["instrument"].unique().to_list()) if not bars.is_empty() else set()
        for symbol in batch:
            if symbol in batch_errors:
                exc = batch_errors[symbol]
                report["symbol_results"].append({
                    "instrument": symbol, "board": _board_for(symbol),
                    "status": "DATA_FAIL", "error_type": type(exc).__name__,
                    "error": str(exc)[:500], "bar_count": 0, "last_bar_date": None,
                })
                continue
            one = bars.filter(pl.col("instrument") == symbol).sort("date") if symbol in returned else pl.DataFrame()
            item: dict[str, Any] = {
                "instrument": symbol, "board": _board_for(symbol),
                "bar_count": one.height,
                "last_bar_date": str(one["date"].max()) if one.height else None,
                "amount_null_rows": one["amount"].null_count() if one.height else 0,
            }
            try:
                if symbol not in returned or one.is_empty():
                    raise RuntimeError("NO_DAILY_BARS_IN_REQUESTED_WINDOW")
                if not one.filter(pl.col("date").cast(pl.String) == as_of_date).height:
                    raise RuntimeError("MISSING_AS_OF_DATE_BAR")
                if one["adj_is_exact"].null_count() or not one["adj_is_exact"].all():
                    raise RuntimeError("NON_EXACT_HFQ")
                analyzer = build_czsc_daily_analyzer(one, instrument=symbol)
                raw_bars = getattr(analyzer, "bars_raw", None)
                if not raw_bars:
                    raise RuntimeError("CZSC analyzer did not expose bars_raw")
                analysis = generate_native_buy_points(
                    list(raw_bars), instrument=symbol,
                    start_date=start_date, warmup_bars=warmup_bars,
                )
                item.update({
                    "status": "PASS",
                    "signal_counts": analysis.get("signal_counts", {}),
                    "signal_lifecycle": analysis.get("signal_lifecycle", []),
                    "czsc_version": analysis.get("czsc_version"),
                    "output_rows": analysis.get("output_rows"),
                })
                for lifecycle in analysis.get("signal_lifecycle", []):
                    end_reason = lifecycle.get("end_reason")
                    last_active = lifecycle.get("last_active_date")
                    if end_reason == "window_end" and last_active == as_of_date:
                        event_status = (
                            "当日新出现" if lifecycle.get("first_date") == as_of_date
                            else "持续有效"
                        )
                        active = True
                    elif lifecycle.get("end_date") == as_of_date:
                        event_status, active = "当日失效", False
                    else:
                        continue
                    report["signal_events"].append({
                        "data_date": as_of_date, "instrument": symbol,
                        "board": item["board"], "point_type": lifecycle["point_type"],
                        "event_status": event_status,
                        "signal_first_date": lifecycle.get("first_date"),
                        "signal_last_active_date": last_active,
                        "continuous_active_sessions": int(lifecycle.get("active_session_count", 0)),
                        "signal_function": lifecycle.get("signal_function"),
                        "signal_key": lifecycle.get("signal_key"),
                        "native_signal_value": lifecycle.get("signal_value"),
                        "current_signal_valid": active,
                        "exact_hfq": True,
                        "czsc_version": analysis.get("czsc_version"),
                        "source_datasets": "daily_bars;trading_calendar;trading_status",
                        "source_receipts_replayable": True,
                        "error_type": "", "error": "",
                    })
            except Exception as exc:
                item.update({
                    "status": "SCAN_FAIL", "error_type": type(exc).__name__,
                    "error": str(exc)[:500],
                })
            report["symbol_results"].append(item)

    report["source_receipts"] = [
        {
            "dataset": item["dataset"],
            "replayable": item["receipt"].get("replayable") is True,
            "dependencies": item["receipt"].get("dependencies", {}),
        }
        for item in adapter.source_receipts
    ]
    report["source_revisions"] = adapter.source_revision_map
    report["source_contract_fingerprints"] = adapter.source_contract_fingerprints
    counts = {
        "requested_symbols": len(symbols),
        "passed_symbols": sum(x["status"] == "PASS" for x in report["symbol_results"]),
        "data_failed_symbols": sum(x["status"] == "DATA_FAIL" for x in report["symbol_results"]),
        "scan_failed_symbols": sum(x["status"] == "SCAN_FAIL" for x in report["symbol_results"]),
    }
    counts["not_completed_symbols"] = (
        counts["data_failed_symbols"] + counts["scan_failed_symbols"]
    )
    counts["signal_event_rows"] = len(report["signal_events"])
    counts["by_point_type"] = {
        point: sum(x["point_type"] == point for x in report["signal_events"])
        for point in ("1B", "2B", "3B")
    }
    counts["by_event_status"] = {
        status: sum(x["event_status"] == status for x in report["signal_events"])
        for status in ("当日新出现", "持续有效", "当日失效")
    }
    counts["status"] = (
        "PASS" if counts["passed_symbols"] == len(symbols)
        else ("PARTIAL" if counts["passed_symbols"] else "FAIL")
    )
    report["summary"] = counts
    report["signal_events"].sort(
        key=lambda x: (x["point_type"], x["event_status"], x["instrument"], x["signal_key"])
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", default=r"F:\cnequity")
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--as-of-date", required=True)
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--warmup-bars", type=int, default=DEFAULT_WARMUP_BARS)
    parser.add_argument("--limit", type=int, default=None, help="Scan a deterministic board-balanced subset; smoke tests only.")
    parser.add_argument("--output-json", required=True)
    parser.add_argument("--output-csv", required=True)
    args = parser.parse_args()

    json_path, csv_path = Path(args.output_json), Path(args.output_csv)
    lock_path = json_path.with_suffix(json_path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        print(f"Another scan may be running; lock exists: {lock_path}")
        return 2

    try:
        with os.fdopen(lock_fd, "w", encoding="utf-8") as lock:
            lock.write(json.dumps({"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat()}))
            lock.flush()
        report = run_full_market_scan(
            data_root=args.data_root, start_date=args.start_date,
            as_of_date=args.as_of_date, batch_size=args.batch_size,
            warmup_bars=args.warmup_bars, symbol_limit=args.limit,
        )
        _atomic_write_text(json_path, json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
        _atomic_write_csv(csv_path, report["signal_events"])
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        print(f"JSON: {json_path}")
        print(f"CSV: {csv_path}")
        return 0 if report["summary"]["status"] == "PASS" else 1
    except Exception as exc:
        failure = {
            "schema_version": 1, "diagnostic": "czsc_full_market_native_daily_scan",
            "summary": {"status": "FAIL"}, "error_type": type(exc).__name__,
            "error": str(exc)[:1000], "read_only": True,
        }
        _atomic_write_text(json_path, json.dumps(failure, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(failure, ensure_ascii=False, indent=2))
        return 1
    finally:
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
