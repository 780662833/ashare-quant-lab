"""Lazy CZSC 1.x bridge from canonical adjusted daily bars."""
from __future__ import annotations

from datetime import date, datetime, time
from importlib import import_module
from typing import Any

import polars as pl


class CZSCUnavailableError(RuntimeError):
    """Raised when the optional CZSC engine is not installed."""


class ChanStructureError(ValueError):
    """Raised when bars cannot safely be converted to CZSC RawBar objects."""


def build_czsc_daily_analyzer(
    bars: pl.DataFrame,
    *,
    instrument: str,
    max_bi_num: int = 0,
    min_bi_len: int = 0,
) -> Any:
    """Build a CZSC analyzer from one instrument's exact HFQ-adjusted daily bars.

    CZSC is imported lazily, keeping the existing base installation independent
    of its Rust extension. The analyzer receives adjusted OHLC only; raw prices
    are not mixed into the structural series. Missing turnover amount is
    represented as 0.0 only in the CZSC adapter because it is not used by the
    configured native buy-point signals; source data remains unchanged.
    """
    required = {
        "instrument", "date", "adj_open", "adj_high", "adj_low", "adj_close",
        "volume", "amount", "adj_is_exact",
    }
    missing = required.difference(bars.columns)
    if missing:
        raise ChanStructureError(f"CZSC input is missing columns: {sorted(missing)}")
    if bars.is_empty():
        raise ChanStructureError(f"No bars supplied for {instrument}")
    if bars.filter(pl.col("instrument") != instrument).height:
        raise ChanStructureError("CZSC analyzer accepts exactly one instrument at a time")
    if bars.select(pl.col("date").is_duplicated().any()).item():
        raise ChanStructureError("CZSC input contains duplicate dates")
    if bars["adj_is_exact"].null_count() or not bars["adj_is_exact"].all():
        raise ChanStructureError("CZSC input requires exact HFQ-adjusted bars")

    required_numeric = ["adj_open", "adj_high", "adj_low", "adj_close", "volume"]
    invalid = {
        column: bars[column].null_count()
        for column in required_numeric
        if bars[column].null_count()
    }
    if invalid:
        raise ChanStructureError(
            f"CZSC input has null required OHLC/volume values: {invalid}"
        )

    try:
        czsc = import_module("czsc")
    except ImportError as exc:
        raise CZSCUnavailableError(
            'Install the optional dependency with: python -m pip install -e ".[chan]"'
        ) from exc

    ordered = bars.sort("date")
    raw_bars = []
    for index, row in enumerate(ordered.iter_rows(named=True)):
        raw_date = row["date"]
        if isinstance(raw_date, datetime):
            dt = raw_date
        elif isinstance(raw_date, date):
            dt = datetime.combine(raw_date, time.min)
        else:
            dt = datetime.combine(date.fromisoformat(str(raw_date)[:10]), time.min)
        raw_bars.append(
            czsc.RawBar(
                symbol=instrument,
                dt=dt,
                freq=czsc.Freq.D,
                open=float(row["adj_open"]),
                close=float(row["adj_close"]),
                high=float(row["adj_high"]),
                low=float(row["adj_low"]),
                vol=float(row["volume"]),
                amount=0.0 if row["amount"] is None else float(row["amount"]),
                id=index,
            )
        )
    if len(raw_bars) < 3:
        raise ChanStructureError("At least three daily bars are required for CZSC analysis")
    return czsc.CZSC(raw_bars, max_bi_num=max_bi_num, min_bi_len=min_bi_len)
