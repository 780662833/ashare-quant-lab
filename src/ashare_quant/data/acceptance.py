"""Four-gate, fail-closed acceptance of a local CNEquity research lake."""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import polars as pl

PROFILE = "cn_a_sh_sz_wencai_screened_v1"
CN_EQUITY_UNIVERSE = "all_a_sh_sz"
DEFAULT_PIT_ITEMS = ("roe", "net_profit")


def _gate(name: str, passed: bool, details: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "status": "PASS" if passed else "FAIL", **details}


def _safe_version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _pit_coverage(
    frame: pl.DataFrame, symbols: list[str], items: list[str]
) -> tuple[bool, list[dict[str, str]]]:
    """Validate strict PIT rows against CNEquity's canonical item_code field."""
    required = {"pit_is_exact", "pit_quality", "symbol", "item_code"}
    if frame.is_empty() or not required.issubset(frame.columns):
        return False, []
    quality_ok = (
        frame["pit_is_exact"].null_count() == 0
        and frame["pit_is_exact"].all()
        and frame["pit_quality"].null_count() == 0
        and frame.filter(pl.col("pit_quality") != "strict").is_empty()
    )
    if not quality_ok:
        return False, []
    observed_pairs = set(frame.select("symbol", "item_code").unique().iter_rows())
    missing_pairs = [
        {"symbol": symbol, "item": item}
        for symbol in symbols
        for item in items
        if (symbol, item) not in observed_pairs
    ]
    return True, missing_pairs



def _historical_universe_without_st(
    config: Any, start: date, end: date, *, universe: str = CN_EQUITY_UNIVERSE
) -> dict[str, Any]:
    """Validate history without making historical ST evidence a data gate.

    Listing/delisting identity, whole-market daily-bar continuity and the
    catalogued-delisting audit remain mandatory. ST is deliberately not read
    here; current candidate screening excludes ST/*ST through iWencai.
    """
    from cnequity.quality.delisted_coverage import delisted_coverage_report
    from cnequity.query.calendar import list_trading_dates
    from cnequity.query.parquet_scan import scan_parquet_root
    from cnequity.query.universe import coverage_end_date, coverage_start_date

    observed_start = coverage_start_date(config, "daily_bars")
    observed_end = coverage_end_date(config, "daily_bars")
    window_valid = (
        observed_start is not None
        and observed_end is not None
        and observed_start <= start <= end <= observed_end
    )
    missing_sessions: list[date] = []
    if window_valid:
        expected = list_trading_dates(config, start, end)
        bars = scan_parquet_root(
            config.curated_root / "daily_bars",
            partition_col="trade_date",
            start=start,
            end=end,
            traded_only=True,
            dataset="daily_bars",
            meta_root=config.meta_root,
        )
        actual = set(
            bars.select("trade_date").unique().collect(engine="streaming")["trade_date"].to_list()
        )
        missing_sessions = [session for session in expected if session not in actual]

    delisted = delisted_coverage_report(config, start, end, universe=universe)
    return {
        "universe_ready": window_valid and not missing_sessions and bool(delisted.get("verified")),
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "observed_window": {
            "start": observed_start.isoformat() if observed_start else None,
            "end": observed_end.isoformat() if observed_end else None,
        },
        "checks": {
            "daily_bars_window": {"passed": window_valid},
            "daily_bars_interior_coverage": {
                "passed": not missing_sessions,
                "missing_sessions": len(missing_sessions),
                "sample_sessions": [value.isoformat() for value in missing_sessions[:15]],
            },
            "historical_st_labels": {
                "required": False,
                "checked": False,
                "policy": "ST/*ST exclusion is applied by iWencai at current candidate-screening time",
            },
            "delisted_universe": {
                "passed": bool(delisted.get("verified")),
                "report": delisted,
            },
        },
        "blockers": [
            *([] if window_valid else [{"check": "daily_bars_window", "code": "daily_bars_window_incomplete"}]),
            *([] if not missing_sessions else [{
                "check": "daily_bars_interior_coverage",
                "code": "daily_bars_interior_gap",
                "missing_sessions": len(missing_sessions),
            }]),
            *([] if delisted.get("verified") else [{
                "check": "delisted_universe",
                "code": "delisted_universe_unverified",
                "report": delisted,
            }]),
        ],
    }


def run_acceptance(
    *,
    data_root: str | Path,
    start_date: str,
    end_date: str,
    pit_items: list[str] | None = None,
    profile: str = PROFILE,
) -> dict[str, Any]:
    """Run historical universe, HFQ, strict PIT and trading-state gates.

    A failure in one gate is recorded rather than aborting the report. No
    training dataset is created or unlocked by this function.
    """
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if start > end:
        raise ValueError("start_date must be on or before end_date")
    items = list(pit_items or DEFAULT_PIT_ITEMS)
    if not items:
        raise ValueError("pit_items must contain at least one documented item code")

    from cnequity.query import load_with_receipt, resolve_config
    from cnequity.quality.factor_diagnostics import publish_factor_diagnostics

    root = Path(data_root).expanduser().resolve()
    config = resolve_config(data_root=root)
    report: dict[str, Any] = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": str(root),
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "profile": profile,
        "pit_items": items,
        "universe_policy": "SH/SZ A shares; historical ST evidence is not required; iWencai excludes ST/*ST at candidate screening.",
        "software": {
            "ashare_quant_lab": _safe_version("ashare-quant-lab"),
            "cnequity": _safe_version("cnequity"),
            "polars": pl.__version__,
        },
        "gates": [],
        "receipts": {},
        "training_dataset_unlocked": False,
    }


    # 1. Historical listing/delisting and whole-market session coverage.
    # ST evidence is intentionally not queried or required by this project contract.
    try:
        universe = _historical_universe_without_st(config, start, end)
        universe_ok = bool(universe.get("universe_ready"))
        report["gates"].append(
            _gate(
                "historical_universe",
                universe_ok,
                {
                    "universe_ready": universe_ok,
                    "observed_window": universe.get("observed_window"),
                    "checks": universe.get("checks"),
                    "blockers": universe.get("blockers", []),
                    "st_evidence_required": False,
                },
            )
        )
    except Exception as exc:
        report["gates"].append(
            _gate("historical_universe", False, {"error": _error(exc), "st_evidence_required": False})
        )

    # Use CNEquity's compatibility SH/SZ universe mechanics without its strict
    # historical-ST receipt requirement. Listing/delisting dates and available
    # per-date trading status still apply; the receipt remains replayable.
    universe_read = None
    symbols: list[str] = []
    try:
        universe_read = load_with_receipt(
            "daily_bars",
            start=start.isoformat(),
            end=end.isoformat(),
            universe=CN_EQUITY_UNIVERSE,
            strict_universe=False,
            require_replayable=True,
            data_root=root,
        )
        report["receipts"]["historical_universe"] = universe_read.receipt
        universe_receipt_ok = (
            not universe_read.frame.is_empty()
            and universe_read.receipt.get("replayable") is True
        )
        report["gates"].append(
            _gate(
                "historical_universe_receipt",
                universe_receipt_ok,
                {
                    "rows": universe_read.frame.height,
                    "receipt_id": universe_read.receipt.get("receipt_id"),
                    "replayable": universe_read.receipt.get("replayable") is True,
                    "universe": CN_EQUITY_UNIVERSE,
                    "strict_universe": False,
                },
            )
        )
        if not universe_read.frame.is_empty():
            symbols = sorted(universe_read.frame["symbol"].unique().to_list())
    except Exception as exc:
        report["gates"].append(
            _gate(
                "historical_universe_receipt",
                False,
                {"error": _error(exc), "reason": "receipt-backed SH/SZ universe read failed"},
            )
        )


    report["scope"] = {"symbols": len(symbols)}
    if universe_read is not None and not universe_read.frame.is_empty():
        scope_bars = universe_read.frame
        report["scope"].update(
            {
                "daily_bar_rows": scope_bars.height,
                "observed_start": str(scope_bars["trade_date"].min()),
                "observed_end": str(scope_bars["trade_date"].max()),
            }
        )

    # 2. HFQ factor coverage plus a revision-bound historical diagnostic.
    try:
        if not symbols:
            raise RuntimeError("No historical symbols available for factor audit")
        factor_diagnostic = publish_factor_diagnostics(config, symbols=symbols)
        adjusted = load_with_receipt(
            "daily_bars",
            start=start.isoformat(),
            end=end.isoformat(),
            symbols=symbols,
            universe=CN_EQUITY_UNIVERSE,
            strict_universe=False,
            adjust="hfq",
            strict_adj=True,
            require_replayable=True,
            data_root=root,
        )
        adjustment = adjusted.receipt.get("adjustment", {})
        factor_rows = adjusted.frame.height
        assessed = adjustment.get("diagnostics_assessed") is True
        related_events = int(adjustment.get("related_event_count", 0) or 0)
        missing_factor_rows = int(adjustment.get("missing_factor_rows", 0) or 0)
        hfq_ok = (
            not adjusted.frame.is_empty()
            and assessed
            and factor_diagnostic.get("assessed") is True
            and related_events == 0
            and missing_factor_rows == 0
            and bool(adjusted.receipt.get("replayable"))
        )
        report["receipts"]["hfq"] = adjusted.receipt
        report["gates"].append(
            _gate(
                "hfq_adjustment",
                hfq_ok,
                {
                    "rows": factor_rows,
                    "diagnostics_assessed": assessed,
                    "related_historical_events": related_events,
                    "missing_factor_rows": missing_factor_rows,
                    "factor_diagnostic": factor_diagnostic,
                    "historical_accuracy_is_not_inferred_from_adj_is_exact": True,
                },
            )
        )
    except Exception as exc:
        report["gates"].append(_gate("hfq_adjustment", False, {"error": _error(exc)}))

    # 3. Strict PIT fundamentals, checked against every in-scope symbol/item.
    try:
        if not symbols:
            raise RuntimeError("No historical symbols available for PIT audit")
        pit = load_with_receipt(
            "financial_statement_items",
            start=start.isoformat(),
            end=end.isoformat(),
            as_of=end.isoformat(),
            items=items,
            symbols=symbols,
            pit_mode="strict",
            require_replayable=True,
            data_root=root,
        )
        frame = pit.frame
        columns = set(frame.columns)
        quality_ok, missing_pairs = _pit_coverage(frame, symbols, items)
        pit_ok = quality_ok and not missing_pairs and bool(pit.receipt.get("replayable"))
        report["receipts"]["pit"] = pit.receipt
        report["gates"].append(
            _gate(
                "point_in_time_fundamentals",
                pit_ok,
                {
                    "as_of": end.isoformat(),
                    "mode": "strict",
                    "items": items,
                    "rows": frame.height,
                    "symbols_with_rows": frame["symbol"].n_unique() if "symbol" in columns else 0,
                    "pit_quality_counts": (
                        frame.group_by("pit_quality").len().to_dicts()
                        if "pit_quality" in columns else []
                    ),
                    "missing_symbol_item_pairs": len(missing_pairs),
                    "missing_pair_sample": missing_pairs[:50],
                },
            )
        )
    except Exception as exc:
        report["gates"].append(
            _gate("point_in_time_fundamentals", False, {"error": _error(exc)})
        )


    # 4. Receipt-backed actual-print trading-status coverage.
    # risk_warning/ST labels are deliberately not part of this gate.
    try:
        if not symbols or universe_read is None:
            raise RuntimeError("No receipt-backed SH/SZ daily bars available for status audit")
        status_read = load_with_receipt(
            "trading_status",
            start=start.isoformat(),
            end=end.isoformat(),
            symbols=symbols,
            require_replayable=True,
            data_root=root,
        )
        status = status_read.frame
        required_status = {"symbol", "trade_date", "is_trading", "status"}
        missing_columns = required_status.difference(status.columns)
        if missing_columns:
            raise RuntimeError(f"trading_status missing columns: {sorted(missing_columns)}")
        if status.is_empty():
            raise RuntimeError("trading_status returned no evidence")
        bar_keys = (
            universe_read.frame
            .filter(pl.col("volume").cast(pl.Float64) > 0)
            .select("symbol", "trade_date")
            .unique()
        )
        status_keys = status.select("symbol", "trade_date").unique()
        missing_keys = bar_keys.join(status_keys, on=["symbol", "trade_date"], how="anti")
        status_for_bars = bar_keys.join(status, on=["symbol", "trade_date"], how="inner")
        unknown_status = status_for_bars.filter(
            pl.col("is_trading").is_null() | pl.col("status").is_null()
        ).height
        contradictory = status_for_bars.filter(~pl.col("is_trading")).height
        status_ok = (
            bar_keys.height > 0
            and not missing_keys.height
            and unknown_status == 0
            and contradictory == 0
            and status_read.receipt.get("replayable") is True
        )
        report["receipts"]["trading_status"] = status_read.receipt
        report["gates"].append(
            _gate(
                "trading_status",
                status_ok,
                {
                    "scope": "SH/SZ positive-volume daily bars",
                    "traded_bar_keys": bar_keys.height,
                    "missing_status_keys": missing_keys.height,
                    "unknown_status_rows": unknown_status,
                    "contradictory_nontrading_rows": contradictory,
                    "receipt_id": status_read.receipt.get("receipt_id"),
                    "replayable": status_read.receipt.get("replayable") is True,
                    "risk_warning_checked": False,
                },
            )
        )
    except Exception as exc:
        report["gates"].append(_gate("trading_status", False, {"error": _error(exc)}))

    report["overall_status"] = (
        "PASS" if report["gates"] and all(g["status"] == "PASS" for g in report["gates"])
        else "FAIL"
    )
    # Deliberately remains false even on PASS: training integration must
    # consume and verify this report in a separate, explicit change.
    report["training_dataset_unlocked"] = False
    canonical = json.dumps(
        report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode("utf-8")
    report["report_id"] = hashlib.sha256(canonical).hexdigest()
    return report


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# CNEquity 数据准入验收报告",
        "",
        f"- 总状态：**{report.get('overall_status', 'FAIL')}**",
        f"- 数据目录：`{report.get('data_root')}`",
        f"- 验收区间：{report.get('window', {}).get('start')} 至 {report.get('window', {}).get('end')}",
        f"- 股票池：`{report.get('profile')}`",
        f"- 股票数量：{report.get('scope', {}).get('symbols', 'N/A')}",
        "- 训练数据集开放：否（本工具只验收，不开放训练接口）",
        "",
        "| 门禁 | 状态 |",
        "|---|---|",
    ]
    for gate in report.get("gates", []):
        lines.append(f"| {gate['name']} | **{gate['status']}** |")
    lines.extend(["", "完整证据、覆盖统计和数据版本见同目录 JSON 报告。", ""])
    return "\n".join(lines)
