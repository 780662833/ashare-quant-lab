from __future__ import annotations

import sys
from types import SimpleNamespace

import polars as pl

from ashare_quant.chan.buy_points import (
    NATIVE_SIGNALS,
    build_signal_lifecycle,
    generate_native_buy_points,
)


def test_calls_only_czsc_native_signal_functions_and_retains_daily_rows(monkeypatch):
    captured = {}

    def fake_generate(raw_bars, **kwargs):
        captured["raw_bars"] = raw_bars
        captured.update(kwargs)
        return pl.DataFrame(
            {
                "dt": ["2026-04-01", "2026-04-02", "2026-04-03", "2026-04-06"],
                "symbol": ["600000.SH"] * 4,
                "日线_D1B_BUY1V221126": [
                    "其他_任意_任意_0", "一买_5笔_任意_0", "一买_5笔_任意_0", "其他_任意_任意_0"
                ],
                "日线_D1#SMA#21_BS2辅助V230320": [
                    "其他_任意_任意_0", "其他_任意_任意_0", "其他_任意_任意_0", "二买_任意_任意_0"
                ],
                "日线_D1_三买辅助V230228": [
                    "其他_任意_任意_0", "其他_任意_任意_0", "其他_任意_任意_0", "其他_任意_任意_0"
                ],
            }
        )

    monkeypatch.setitem(
        sys.modules,
        "czsc",
        SimpleNamespace(__version__="1.0.2", generate_czsc_signals=fake_generate),
    )
    bars = [object() for _ in range(100)]

    result = generate_native_buy_points(
        bars,
        instrument="600000.SH",
        start_date="2026-01-01",
        warmup_bars=60,
    )

    assert captured["raw_bars"] is bars
    assert captured["signals_config"] == [dict(item) for item in NATIVE_SIGNALS]
    assert captured["sdt"] == "20260101"
    assert captured["init_n"] == 60
    assert captured["df"] is True
    assert result["engine"] == "czsc.generate_czsc_signals"
    assert result["czsc_version"] == "1.0.2"
    assert result["signal_counts"] == {"1B": 2, "2B": 1, "3B": 0}
    assert len(result["daily_signal_rows"]) == 4
    assert result["signals"][0]["signal_date"] == "2026-04-02"
    assert result["signal_lifecycle"][0]["first_date"] == "2026-04-02"
    first_buy = next(x for x in result["signal_lifecycle"] if x["point_type"] == "1B")
    assert first_buy["last_active_date"] == "2026-04-03"
    assert first_buy["active_session_count"] == 2
    assert first_buy["end_date"] == "2026-04-06"
    assert first_buy["end_reason"] == "signal_inactive"
    assert result["first_appearances"]["1B"]["first_date"] == "2026-04-02"


def test_lifecycle_closes_and_reopens_when_native_value_changes():
    rows = [
        {"signal_date": "2026-04-01", "signal_values": {"k": "一买_5笔_任意_0"}},
        {"signal_date": "2026-04-02", "signal_values": {"k": "一买_7笔_任意_0"}},
        {"signal_date": "2026-04-03", "signal_values": {"k": "其他_任意_任意_0"}},
    ]
    episodes, first = build_signal_lifecycle(rows)
    assert len(episodes) == 2
    assert episodes[0]["end_reason"] == "signal_value_changed"
    assert episodes[0]["last_active_date"] == "2026-04-01"
    assert episodes[1]["first_date"] == "2026-04-02"
    assert episodes[1]["end_reason"] == "signal_inactive"
    assert first["1B"]["first_date"] == "2026-04-01"


def test_window_end_is_explicit():
    rows = [
        {"signal_date": "2026-04-01", "signal_values": {"k": "三买_6笔_任意_0"}},
        {"signal_date": "2026-04-02", "signal_values": {"k": "三买_6笔_任意_0"}},
    ]
    episodes, _ = build_signal_lifecycle(rows)
    assert episodes[0]["active_session_count"] == 2
    assert episodes[0]["end_date"] is None
    assert episodes[0]["end_reason"] == "window_end"


def test_warmup_is_bounded_by_available_history(monkeypatch):
    captured = {}

    def fake_generate(_raw_bars, **kwargs):
        captured.update(kwargs)
        return pl.DataFrame({"dt": ["2026-02-02"], "symbol": ["000001.SZ"]})

    monkeypatch.setitem(
        sys.modules,
        "czsc",
        SimpleNamespace(__version__="1.0.2", generate_czsc_signals=fake_generate),
    )
    generate_native_buy_points(
        [object(), object(), object()],
        instrument="000001.SZ",
        start_date="2026-01-01",
        warmup_bars=60,
    )
    assert captured["init_n"] == 2


def test_rejects_empty_input():
    try:
        generate_native_buy_points(
            [],
            instrument="600000.SH",
            start_date="2026-01-01",
        )
    except ValueError as exc:
        assert "No CZSC RawBar" in str(exc)
    else:
        raise AssertionError("empty input must fail closed")


def test_rejects_missing_native_batch_api(monkeypatch):
    monkeypatch.setitem(sys.modules, "czsc", SimpleNamespace(__version__="1.0.2"))
    try:
        generate_native_buy_points(
            [object(), object()],
            instrument="600000.SH",
            start_date="2026-01-01",
        )
    except RuntimeError as exc:
        assert "does not expose generate_czsc_signals" in str(exc)
    else:
        raise AssertionError("missing native API must fail closed")
