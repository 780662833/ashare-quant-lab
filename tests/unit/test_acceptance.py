import sys
from datetime import date
from pathlib import Path
from types import ModuleType, SimpleNamespace

import polars as pl

from ashare_quant.data.acceptance import (
    _gate,
    _historical_universe_without_st,
    _pit_coverage,
    render_markdown,
)


def test_gate_fails_closed():
    gate = _gate("pit", False, {"reason": "missing evidence"})
    assert gate["status"] == "FAIL"


def test_markdown_report_shows_fail_and_never_unlocks_training():
    report = {
        "overall_status": "FAIL",
        "data_root": r"F:\\cnEquity",
        "window": {"start": "2018-01-01", "end": "2025-12-31"},
        "profile": "cn_a_sh_sz_wencai_screened_v1",
        "scope": {"symbols": 100},
        "gates": [
            {"name": "historical_universe", "status": "PASS"},
            {"name": "hfq_adjustment", "status": "FAIL"},
        ],
        "training_dataset_unlocked": False,
    }
    markdown = render_markdown(report)
    assert "**FAIL**" in markdown
    assert "| hfq_adjustment | **FAIL** |" in markdown
    assert "训练数据集开放：否" in markdown


def test_pit_coverage_uses_cnequity_item_code_and_checks_every_pair():
    frame = pl.DataFrame({
        "symbol": ["600000.SH", "600000.SH", "000001.SZ"],
        "item_code": ["roe", "net_profit", "roe"],
        "pit_is_exact": [True, True, True],
        "pit_quality": ["strict", "strict", "strict"],
    })
    quality_ok, missing = _pit_coverage(
        frame, ["600000.SH", "000001.SZ"], ["roe", "net_profit"]
    )
    assert quality_ok is True
    assert missing == [{"symbol": "000001.SZ", "item": "net_profit"}]


def test_pit_coverage_rejects_noncanonical_item_alias():
    frame = pl.DataFrame({
        "symbol": ["600000.SH"],
        "item": ["roe"],
        "pit_is_exact": [True],
        "pit_quality": ["strict"],
    })
    quality_ok, missing = _pit_coverage(frame, ["600000.SH"], ["roe"])
    assert quality_ok is False
    assert missing == []


def test_pit_coverage_rejects_reconstructed_or_unknown_rows():
    frame = pl.DataFrame({
        "symbol": ["600000.SH", "000001.SZ"],
        "item_code": ["roe", "roe"],
        "pit_is_exact": [True, False],
        "pit_quality": ["strict", "reconstructed"],
    })
    quality_ok, missing = _pit_coverage(frame, ["600000.SH", "000001.SZ"], ["roe"])
    assert quality_ok is False
    assert missing == []



def test_historical_universe_gate_skips_st_evidence_and_keeps_delisting_checks(monkeypatch, tmp_path):
    monkeypatch.delitem(sys.modules, "cnequity.quality.st_coverage", raising=False)
    day = date(2024, 1, 2)
    package = ModuleType("cnequity")
    package.__path__ = []
    quality = ModuleType("cnequity.quality")
    quality.__path__ = []
    query = ModuleType("cnequity.query")
    query.__path__ = []
    delisted = ModuleType("cnequity.quality.delisted_coverage")
    delisted.delisted_coverage_report = lambda *args, **kwargs: {"verified": True}
    calendar = ModuleType("cnequity.query.calendar")
    calendar.list_trading_dates = lambda config, start, end: [day]
    parquet_scan = ModuleType("cnequity.query.parquet_scan")
    parquet_scan.scan_parquet_root = lambda *args, **kwargs: pl.DataFrame(
        {"trade_date": [day]}
    ).lazy()
    universe = ModuleType("cnequity.query.universe")
    universe.coverage_start_date = lambda config, dataset: day
    universe.coverage_end_date = lambda config, dataset: day

    for name, module in {
        "cnequity": package,
        "cnequity.quality": quality,
        "cnequity.query": query,
        "cnequity.quality.delisted_coverage": delisted,
        "cnequity.query.calendar": calendar,
        "cnequity.query.parquet_scan": parquet_scan,
        "cnequity.query.universe": universe,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    config = SimpleNamespace(curated_root=Path(tmp_path), meta_root=Path(tmp_path))
    result = _historical_universe_without_st(config, day, day)

    assert result["universe_ready"] is True
    assert result["checks"]["historical_st_labels"]["required"] is False
    assert result["checks"]["historical_st_labels"]["checked"] is False
    assert result["checks"]["delisted_universe"]["passed"] is True
    assert "cnequity.quality.st_coverage" not in sys.modules
