from __future__ import annotations

import sys
from types import SimpleNamespace

import polars as pl

from ashare_quant.chan.buy_points import (
    NATIVE_SIGNALS,
    generate_native_buy_points,
)


def test_calls_only_czsc_native_signal_functions(monkeypatch):
    captured = {}

    def fake_generate(raw_bars, **kwargs):
        captured["raw_bars"] = raw_bars
        captured.update(kwargs)
        return pl.DataFrame(
            {
                "dt": ["2026-04-01", "2026-04-02", "2026-04-03"],
                "symbol": ["600000.SH"] * 3,
                "日线_D1B_BUY1V221126": ["其他_任意_任意_0", "一买_5笔_任意_0", "其他_任意_任意_0"],
                "日线_D1#SMA#21_BS2辅助V230320": ["其他_任意_任意_0", "其他_任意_任意_0", "二买_任意_任意_0"],
                "日线_D1_三买辅助V230228": ["其他_任意_任意_0", "其他_任意_任意_0", "三买_6笔_任意_0"],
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
    assert result["signal_counts"] == {"1B": 1, "2B": 1, "3B": 1}
    assert [x["point_type"] for x in result["signals"]] == ["1B", "2B", "3B"]
    assert all(x["status"] == "CZSC_NATIVE_SIGNAL" for x in result["signals"])
    assert result["signals"][0]["signal_date"] == "2026-04-02"
    assert result["signals"][1]["signal_function"] == "cxt_second_bs_V230320"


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
