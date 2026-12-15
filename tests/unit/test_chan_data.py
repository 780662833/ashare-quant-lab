from __future__ import annotations

import polars as pl
import pytest

from ashare_quant.chan.data import ChanScanDataError, load_daily_scan_input


class FakeAdapter:
    def __init__(self, *, universe=None, bars=None):
        self.universe = universe or pl.DataFrame(
            {"instrument": ["600000.SH", "688001.SH", "300750.SZ", "430047.BJ"]}
        )
        self.bars = bars if bars is not None else self._bars()
        self.source_receipts = [{"dataset": "daily_bars", "receipt": {"replayable": True}}]
        self.source_revision_map = {"daily_bars": "synthetic-r1"}

    @staticmethod
    def _bars():
        rows = []
        for symbol in ["600000.SH", "688001.SH", "300750.SZ"]:
            for day, close in [("2024-01-02", 10.0), ("2024-01-03", 10.5)]:
                rows.append({
                    "instrument": symbol, "date": day,
                    "open": close, "high": close + 0.5, "low": close - 0.5,
                    "close": close, "volume": 1000.0, "amount": 10000.0,
                    "adj_open": close * 0.8, "adj_high": (close + 0.5) * 0.8,
                    "adj_low": (close - 0.5) * 0.8, "adj_close": close * 0.8,
                    "adj_is_exact": True,
                })
        return pl.DataFrame(rows)

    def trading_calendar(self, start_date, end_date):
        return ["2024-01-02", "2024-01-03"]

    def point_in_time_universe(self, as_of_date):
        return self.universe

    def daily_bars(self, instruments, start_date, end_date):
        return self.bars.filter(pl.col("instrument").is_in(instruments))


def test_daily_scan_input_uses_point_in_time_universe_and_preserves_receipts():
    result = load_daily_scan_input(
        FakeAdapter(), start_date="2024-01-02", signal_date="2024-01-03"
    )
    assert result.signal_date == "2024-01-03"
    assert result.universe["instrument"].to_list() == [
        "300750.SZ", "600000.SH", "688001.SH"
    ]
    assert result.bars.height == 6
    assert result.missing_close_symbols == ()
    assert result.source_revisions == (("daily_bars", "synthetic-r1"),)


def test_daily_scan_input_reports_symbols_without_signal_day_bar():
    adapter = FakeAdapter()
    adapter.bars = adapter.bars.filter(
        ~((pl.col("instrument") == "688001.SH") & (pl.col("date") == "2024-01-03"))
    )
    result = load_daily_scan_input(
        adapter, start_date="2024-01-02", signal_date="2024-01-03"
    )
    assert result.missing_close_symbols == ("688001.SH",)
    assert "688001.SH" not in result.bars["instrument"].unique().to_list()


def test_daily_scan_input_rejects_non_session_and_non_exact_adjustment():
    adapter = FakeAdapter()
    with pytest.raises(ChanScanDataError, match="not a CNEquity trading session"):
        load_daily_scan_input(adapter, start_date="2024-01-02", signal_date="2024-01-04")

    bad = adapter.bars.with_columns(
        pl.when(pl.col("instrument") == "600000.SH")
        .then(pl.lit(False))
        .otherwise(pl.col("adj_is_exact"))
        .alias("adj_is_exact")
    )
    adapter = FakeAdapter(bars=bad)
    with pytest.raises(ChanScanDataError, match="exact HFQ"):
        load_daily_scan_input(adapter, start_date="2024-01-02", signal_date="2024-01-03")
