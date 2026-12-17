from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest

from ashare_quant.chan.engine import (
    CZSCUnavailableError,
    ChanStructureError,
    build_czsc_daily_analyzer,
)


def _bars():
    return pl.DataFrame({
        "instrument": ["600000.SH"] * 4,
        "date": [date(2024, 1, day) for day in (2, 3, 4, 5)],
        "adj_open": [8.0, 8.1, 8.2, 8.3],
        "adj_high": [8.2, 8.3, 8.4, 8.5],
        "adj_low": [7.9, 8.0, 8.1, 8.2],
        "adj_close": [8.1, 8.2, 8.3, 8.4],
        "volume": [1000.0] * 4,
        "amount": [8000.0] * 4,
        "adj_is_exact": [True] * 4,
    })


def _fake_czsc(monkeypatch, captured):
    class FakeRawBar:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeCZSC:
        def __init__(self, bars, **kwargs):
            captured["bars"] = bars
            captured["kwargs"] = kwargs

    fake = SimpleNamespace(
        RawBar=FakeRawBar,
        Freq=SimpleNamespace(D="daily"),
        CZSC=FakeCZSC,
    )
    monkeypatch.setattr("ashare_quant.chan.engine.import_module", lambda name: fake)
    return FakeCZSC


def test_engine_builds_native_czsc_analyzer_from_hfq_prices(monkeypatch):
    captured = {}
    fake_czsc = _fake_czsc(monkeypatch, captured)

    result = build_czsc_daily_analyzer(_bars(), instrument="600000.SH")
    assert isinstance(result, fake_czsc)
    assert len(captured["bars"]) == 4
    assert captured["bars"][0].kwargs["open"] == 8.0
    assert captured["bars"][0].kwargs["close"] == 8.1
    assert captured["bars"][0].kwargs["freq"] == "daily"
    assert captured["kwargs"] == {"max_bi_num": 0, "min_bi_len": 0}


def test_engine_maps_missing_amount_to_zero_without_mutating_source(monkeypatch):
    captured = {}
    _fake_czsc(monkeypatch, captured)
    bars = _bars().with_columns(
        pl.Series("amount", [8000.0, None, 8200.0, None])
    )

    build_czsc_daily_analyzer(bars, instrument="600000.SH")

    assert [bar.kwargs["amount"] for bar in captured["bars"]] == [
        8000.0, 0.0, 8200.0, 0.0
    ]
    assert bars["amount"].null_count() == 2


@pytest.mark.parametrize("column", ["adj_open", "adj_high", "adj_low", "adj_close", "volume"])
def test_engine_rejects_missing_required_market_values(monkeypatch, column):
    captured = {}
    _fake_czsc(monkeypatch, captured)
    bad = _bars().with_columns(
        pl.when(pl.int_range(pl.len()) == 1)
        .then(None)
        .otherwise(pl.col(column))
        .alias(column)
    )
    with pytest.raises(ChanStructureError, match="null required OHLC/volume"):
        build_czsc_daily_analyzer(bad, instrument="600000.SH")


def test_engine_rejects_unadjusted_or_mixed_symbol_input():
    bad = _bars().with_columns(pl.lit(False).alias("adj_is_exact"))
    with pytest.raises(ChanStructureError, match="exact HFQ"):
        build_czsc_daily_analyzer(bad, instrument="600000.SH")

    mixed = pl.concat([_bars(), _bars().with_columns(pl.lit("000001.SZ").alias("instrument"))])
    with pytest.raises(ChanStructureError, match="exactly one"):
        build_czsc_daily_analyzer(mixed, instrument="600000.SH")


def test_engine_reports_missing_optional_dependency(monkeypatch):
    def fail_import(name):
        raise ImportError("native module unavailable")
    monkeypatch.setattr("ashare_quant.chan.engine.import_module", fail_import)
    with pytest.raises(CZSCUnavailableError, match="\\[chan\\]"):
        build_czsc_daily_analyzer(_bars(), instrument="600000.SH")
