"""Receipt-backed daily scan input assembly for the parallel CZSC route."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import polars as pl

from ashare_quant.chan.screening.wencai import (
    WencaiScreeningResult,
    query_wencai_candidates,
)
from ashare_quant.chan.universe import filter_target_board_universe
from ashare_quant.data.cne_adapter import CNEquityAdapter


class ChanScanDataError(RuntimeError):
    """Raised when a daily scan input cannot be admitted safely."""


@dataclass(frozen=True, slots=True)
class DailyScanInput:
    signal_date: str
    universe: pl.DataFrame
    bars: pl.DataFrame
    missing_close_symbols: tuple[str, ...]
    source_receipts: tuple[dict[str, Any], ...]
    source_revisions: tuple[tuple[str, str | int], ...]
    wencai_screening: WencaiScreeningResult | None = None


def load_daily_scan_input(
    adapter: CNEquityAdapter,
    *,
    start_date: str,
    signal_date: str,
    wencai_query: str | None = None,
    wencai_cookie: str | None = None,
    wencai_code_column: str | None = None,
    wencai_max_pages: int = 5,
) -> DailyScanInput:
    """Load an after-close daily scan panel, optionally prefiltered by iWencai.

    The CNEquity PIT universe remains authoritative. When wencai_query is
    supplied, live pywencai candidates are intersected with that universe before
    bars are loaded. The query result is not a historical universe and must not
    be used to reconstruct prior-date backtests.

    This function never reads local Parquet files directly, writes to the lake,
    backfills history, or silently fills missing bars. The caller must schedule
    it only after the exchange session is complete.
    """
    if start_date > signal_date:
        raise ValueError("start_date must be <= signal_date")

    sessions = adapter.trading_calendar(start_date, signal_date)
    if signal_date not in sessions:
        raise ChanScanDataError(f"{signal_date} is not a CNEquity trading session")

    admitted = adapter.point_in_time_universe(signal_date)
    universe = filter_target_board_universe(admitted)
    if universe.is_empty():
        raise ChanScanDataError(f"No target-board securities admitted on {signal_date}")

    screening_result: WencaiScreeningResult | None = None
    if wencai_query is not None:
        try:
            screening_result = query_wencai_candidates(
                wencai_query,
                universe,
                cookie=wencai_cookie,
                code_column=wencai_code_column,
                max_pages=wencai_max_pages,
            )
        except Exception as exc:
            raise ChanScanDataError(
                f"iWencai screening failed; refusing to continue with an unfiltered universe: "
                f"{type(exc).__name__}"
            ) from exc
        universe = universe.filter(
            pl.col("instrument").cast(pl.String).is_in(list(screening_result.matched_symbols))
        )
        if universe.is_empty():
            raise ChanScanDataError(
                "iWencai returned no candidates in the CNEquity PIT target-board universe"
            )

    symbols = universe["instrument"].to_list()
    bars = adapter.daily_bars(symbols, start_date, signal_date)
    required = {
        "instrument", "date", "open", "high", "low", "close", "volume", "amount",
        "adj_open", "adj_high", "adj_low", "adj_close", "adj_is_exact",
    }
    missing = required.difference(bars.columns)
    if missing:
        raise ChanScanDataError(f"CNEquity scan bars missing columns: {sorted(missing)}")
    if bars.is_empty():
        raise ChanScanDataError("CNEquity returned no daily bars for the target universe")
    if bars.select(pl.struct(["instrument", "date"]).is_duplicated().any()).item():
        raise ChanScanDataError("Duplicate instrument/date keys in daily scan bars")
    if bars.filter(pl.col("date").cast(pl.String) > signal_date).height:
        raise ChanScanDataError("CNEquity returned bars after the requested signal date")

    price_columns = [
        "open", "high", "low", "close",
        "adj_open", "adj_high", "adj_low", "adj_close",
    ]
    invalid_price = bars.filter(
        pl.any_horizontal(
            *[
                pl.col(name).is_null()
                | ~pl.col(name).cast(pl.Float64).is_finite()
                | (pl.col(name).cast(pl.Float64) <= 0)
                for name in price_columns
            ]
        )
    )
    if invalid_price.height:
        raise ChanScanDataError(
            f"Daily scan bars contain null/non-finite/non-positive prices "
            f"({invalid_price.height} rows)"
        )
    invalid_hilo = bars.filter(
        (pl.col("high") < pl.max_horizontal("open", "close", "low"))
        | (pl.col("low") > pl.min_horizontal("open", "close", "high"))
        | (pl.col("adj_high") < pl.max_horizontal("adj_open", "adj_close", "adj_low"))
        | (pl.col("adj_low") > pl.min_horizontal("adj_open", "adj_close", "adj_high"))
    )
    if invalid_hilo.height:
        raise ChanScanDataError(f"Daily scan bars contain invalid OHLC ordering ({invalid_hilo.height} rows)")
    if bars["adj_is_exact"].null_count() or not bars["adj_is_exact"].all():
        raise ChanScanDataError("Daily scan requires exact HFQ adjustment evidence")

    close_symbols = set(
        bars.filter(pl.col("date").cast(pl.String) == signal_date)["instrument"].to_list()
    )
    missing_close = tuple(sorted(set(symbols) - close_symbols))
    bars = bars.filter(pl.col("instrument").is_in(list(close_symbols))).sort(
        ["instrument", "date"]
    )
    return DailyScanInput(
        signal_date=signal_date,
        universe=universe,
        bars=bars,
        missing_close_symbols=missing_close,
        source_receipts=tuple(adapter.source_receipts),
        source_revisions=tuple(sorted(adapter.source_revision_map.items())),
        wencai_screening=screening_result,
    )
