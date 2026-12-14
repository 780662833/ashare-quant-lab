from __future__ import annotations
import polars as pl
import pytest
from ashare_quant.chan.universe import ChanUniverseError, filter_target_board_universe

def test_filter_keeps_requested_sh_sz_boards_only():
    frame = pl.DataFrame({"instrument": [
        "600000.SH", "601398.SH", "603259.SH", "605099.SH",
        "688001.SH", "689009.SH", "000001.SZ", "001979.SZ",
        "002594.SZ", "003816.SZ", "300750.SZ", "301001.SZ",
        "430047.BJ", "920000.BJ",
    ]})
    result = filter_target_board_universe(frame)
    assert result["instrument"].to_list() == sorted([
        "600000.SH", "601398.SH", "603259.SH", "605099.SH",
        "688001.SH", "689009.SH", "000001.SZ", "001979.SZ",
        "002594.SZ", "003816.SZ", "300750.SZ", "301001.SZ",
    ])

def test_filter_rejects_missing_or_malformed_symbol_column():
    with pytest.raises(ChanUniverseError, match="missing"):
        filter_target_board_universe(pl.DataFrame({"symbol": ["600000.SH"]}))
    with pytest.raises(ChanUniverseError, match="non-canonical"):
        filter_target_board_universe(pl.DataFrame({"instrument": ["600000", "000001.SZ"]}))

def test_filter_rejects_null_symbol():
    with pytest.raises(ChanUniverseError, match="null"):
        filter_target_board_universe(pl.DataFrame({"instrument": ["600000.SH", None]}))

def test_filter_deduplicates_and_returns_empty_for_no_target_boards():
    duplicates = pl.DataFrame({"instrument": ["600000.SH", "600000.SH", "430047.BJ"]})
    assert filter_target_board_universe(duplicates)["instrument"].to_list() == ["600000.SH"]
    bse_only = pl.DataFrame({"instrument": ["430047.BJ", "920000.BJ"]})
    assert filter_target_board_universe(bse_only).is_empty()
