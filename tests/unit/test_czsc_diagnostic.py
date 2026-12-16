from __future__ import annotations

import polars as pl

from scripts.diagnose_czsc_sample import select_stratified_symbols


def test_czsc_diagnostic_selects_target_boards_and_excludes_bse():
    universe = pl.DataFrame({
        "instrument": [
            "600000.SH", "601000.SH", "688001.SH", "689001.SH",
            "000001.SZ", "002001.SZ", "300001.SZ", "301001.SZ",
            "430047.BJ",
        ]
    })
    selected = select_stratified_symbols(universe, per_board=1)

    assert set(selected) == {"sh_main", "star", "sz_main", "chinext"}
    assert all(len(symbols) == 1 for symbols in selected.values())
    assert "430047.BJ" not in {
        symbol for symbols in selected.values() for symbol in symbols
    }


def test_czsc_diagnostic_sample_is_stable_and_respects_board_count():
    symbols = [f"600{i:03d}.SH" for i in range(20)]
    universe = pl.DataFrame({"instrument": symbols + ["300001.SZ"]})

    first = select_stratified_symbols(universe, per_board=5)
    second = select_stratified_symbols(universe.reverse(), per_board=5)

    assert first == second
    assert len(first["sh_main"]) == 5
    assert len(first["chinext"]) == 1
