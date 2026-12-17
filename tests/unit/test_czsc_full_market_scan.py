from __future__ import annotations

from types import SimpleNamespace

import polars as pl

from scripts import run_czsc_full_market_scan as scanner


class FakeAdapter:
    def __init__(self):
        self.calls = []
        self.source_receipts = [
            {"dataset": "daily_bars", "receipt": {"replayable": True, "dependencies": {"daily_bars": {"revision_id": 1}}}}
        ]
        self.source_revision_map = {"daily_bars": 1}
        self.source_contract_fingerprints = {"daily_bars": "test"}

    def trading_calendar(self, start, end):
        return ["2026-12-16", "2026-12-17"]

    def point_in_time_universe(self, as_of):
        return pl.DataFrame({"instrument": ["600000.SH", "300001.SZ"]})

    def daily_bars(self, symbols, start, end):
        self.calls.append(list(symbols))
        rows = []
        for symbol in symbols:
            rows.append({
                "instrument": symbol, "date": "2026-12-17",
                "adj_open": 10.0, "adj_high": 11.0, "adj_low": 9.0,
                "adj_close": 10.5, "volume": 1000.0, "amount": None,
                "adj_is_exact": True,
            })
        return pl.DataFrame(rows)


def test_full_market_scan_uses_all_pit_symbols_in_sequential_batches(monkeypatch):
    adapter = FakeAdapter()
    monkeypatch.setattr(
        scanner, "build_czsc_daily_analyzer",
        lambda bars, instrument: SimpleNamespace(bars_raw=[object(), object(), object()]),
    )
    monkeypatch.setattr(
        scanner, "generate_native_buy_points",
        lambda *args, **kwargs: {
            "czsc_version": "1.0.2",
            "output_rows": 1,
            "signal_counts": {"1B": 1, "2B": 0, "3B": 0},
            "signal_lifecycle": [{
                "point_type": "1B", "first_date": "2026-12-17",
                "last_active_date": "2026-12-17", "active_session_count": 1,
                "end_reason": "window_end", "signal_function": "cxt_first_buy_V221126",
                "signal_key": "native-1b", "signal_value": "一买_5笔_任意_0",
            }],
        },
    )

    result = scanner.run_full_market_scan(
        data_root="unused", start_date="2026-12-01", as_of_date="2026-12-17",
        batch_size=1, adapter=adapter,
    )

    assert adapter.calls == [["300001.SZ"], ["600000.SH"]]
    assert result["summary"]["requested_symbols"] == 2
    assert result["summary"]["passed_symbols"] == 2
    assert result["summary"]["status"] == "PASS"
    assert len(result["signal_events"]) == 2
    assert {row["event_status"] for row in result["signal_events"]} == {"当日新出现"}
    assert all(row["source_receipts_replayable"] for row in result["signal_events"])


def test_full_market_scan_keeps_symbol_failures_visible(monkeypatch):
    adapter = FakeAdapter()

    def fail_analyzer(_bars, instrument):
        if instrument == "600000.SH":
            raise ValueError("bad symbol fixture")
        return SimpleNamespace(bars_raw=[object(), object(), object()])

    monkeypatch.setattr(scanner, "build_czsc_daily_analyzer", fail_analyzer)
    monkeypatch.setattr(
        scanner, "generate_native_buy_points",
        lambda *args, **kwargs: {
            "czsc_version": "1.0.2", "output_rows": 1,
            "signal_counts": {"1B": 0, "2B": 0, "3B": 0},
            "signal_lifecycle": [],
        },
    )

    result = scanner.run_full_market_scan(
        data_root="unused", start_date="2026-12-01", as_of_date="2026-12-17",
        batch_size=2, adapter=adapter,
    )

    by_symbol = {row["instrument"]: row for row in result["symbol_results"]}
    assert by_symbol["300001.SZ"]["status"] == "PASS"
    assert by_symbol["600000.SH"]["status"] == "SCAN_FAIL"
    assert result["summary"]["status"] == "PARTIAL"
    assert result["summary"]["not_completed_symbols"] == 1


def test_symbol_limit_is_board_balanced_and_deterministic():
    symbols = ["000001.SZ", "000002.SZ", "300001.SZ", "300002.SZ", "600000.SH", "600001.SH", "688001.SH"]
    selected = scanner._select_symbols(symbols, 4)
    assert selected == ["600000.SH", "688001.SH", "000001.SZ", "300001.SZ"]


def test_batch_read_isolation_keeps_good_symbols_when_one_symbol_fails():
    class PartiallyFailingAdapter(FakeAdapter):
        def daily_bars(self, symbols, start, end):
            self.calls.append(list(symbols))
            if len(symbols) > 1 or symbols[0] == "600000.SH":
                raise ValueError("HFQ unavailable for one symbol")
            return pl.DataFrame([{
                "instrument": symbols[0], "date": "2026-12-17",
                "adj_open": 10.0, "adj_high": 11.0, "adj_low": 9.0,
                "adj_close": 10.5, "volume": 1000.0, "amount": None,
                "adj_is_exact": True,
            }])

    adapter = PartiallyFailingAdapter()
    bars, errors = scanner._read_batch_with_isolation(
        adapter, ["300001.SZ", "600000.SH"], "2026-12-01", "2026-12-17",
        minimum_isolation_batch=1,
    )
    assert bars["instrument"].to_list() == ["300001.SZ"]
    assert set(errors) == {"600000.SH"}
    assert adapter.calls == [["300001.SZ", "600000.SH"], ["300001.SZ"], ["600000.SH"]]