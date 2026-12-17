from __future__ import annotations

from types import SimpleNamespace

import polars as pl
import pytest

from scripts.run_wencai_czsc_screen import run_screen


class FakeSeries(list):
    def tolist(self):
        return list(self)


class FakeFrame:
    def __init__(self, columns):
        self._columns = columns
        self.columns = list(columns)
        self._length = len(next(iter(columns.values()))) if columns else 0

    def __len__(self):
        return self._length

    def __getitem__(self, name):
        return FakeSeries(self._columns[name])


class FakeAdapter:
    source_receipts = [
        {"dataset": "daily_bars", "receipt": {"replayable": True}},
        {"dataset": "trading_status", "receipt": {"replayable": True}},
        {"dataset": "trading_calendar", "receipt": {"replayable": True}},
    ]
    source_revision_map = {"daily_bars": 23, "trading_status": 78}

    def trading_calendar(self, start, end):
        return [end]

    def point_in_time_universe(self, as_of):
        return pl.DataFrame({"instrument": ["600000.SH", "300750.SZ", "688001.SH"]})

    def daily_bars(self, symbols, start, end):
        rows = []
        for symbol in symbols:
            rows.append({
                "instrument": symbol, "date": end, "adj_open": 10.0,
                "adj_high": 11.0, "adj_low": 9.0, "adj_close": 10.5,
                "volume": 1000.0, "amount": None, "adj_is_exact": True,
            })
        return pl.DataFrame(rows)


def test_wencai_candidates_are_the_only_symbols_passed_to_czsc(monkeypatch):
    monkeypatch.setenv("WENCAI_COOKIE", "test-cookie")
    seen = []

    def getter(**kwargs):
        return FakeFrame({
            "股票代码": ["600000", "300750", "688001"],
            "股票简称": ["浦发银行", "宁德时代", "示例科创"],
        })

    def analyzer_builder(bars, *, instrument):
        seen.append(instrument)
        return SimpleNamespace(bars_raw=[object(), object(), object()])

    def signal_generator(raw_bars, *, instrument, start_date, warmup_bars):
        return {
            "czsc_version": "1.0.2",
            "signal_counts": {"1B": 1, "2B": 0, "3B": 0},
            "signal_lifecycle": [{
                "point_type": "1B",
                "end_reason": "window_end",
                "last_active_date": "2026-12-17",
                "first_date": "2026-12-17",
                "active_session_count": 1,
                "signal_function": "cxt_first_buy_V221126",
                "signal_key": "日线_D1B_BUY1V221126",
                "signal_value": "一买_5笔_任意_0",
            }],
        }

    report = run_screen(
        data_root=r"F:\\cnequity",
        query="今日涨幅大于0%的股票",
        start_date="2026-12-01",
        as_of_date="2026-12-17",
        adapter=FakeAdapter(),
        wencai_getter=getter,
        analyzer_builder=analyzer_builder,
        signal_generator=signal_generator,
    )

    assert seen == ["600000.SH", "300750.SZ", "688001.SH"]
    assert report["summary"]["status"] == "PASS"
    assert report["summary"]["requested_symbols"] == 3
    assert report["summary"]["candidate_rows"] == 3
    assert all(row["candidate_status"] == "当日新出现" for row in report["candidates"])
    assert report["limits"]["wencai_adapter_reused"] is True
