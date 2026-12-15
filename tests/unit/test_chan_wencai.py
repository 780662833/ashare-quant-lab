from __future__ import annotations

import polars as pl
import pytest

from ashare_quant.chan.screening.wencai import (
    WencaiScreeningError,
    query_wencai_candidates,
)


class FakeSeries(list):
    def tolist(self):
        return list(self)


class FakeFrame:
    def __init__(self, columns: dict[str, list[object]]) -> None:
        self._columns = columns
        self.columns = list(columns)
        self._length = len(next(iter(columns.values()))) if columns else 0

    def __len__(self) -> int:
        return self._length

    def __getitem__(self, name: str):
        return FakeSeries(self._columns[name])


@pytest.fixture
def pit_universe() -> pl.DataFrame:
    return pl.DataFrame(
        {"instrument": ["600000.SH", "000001.SZ", "300750.SZ", "688001.SH"]}
    )


def test_wencai_results_are_intersected_with_pit_universe(pit_universe):
    calls = {}

    def getter(**kwargs):
        calls.update(kwargs)
        return FakeFrame({"股票代码": ["600000", "000001.SZ", "430047.BJ", "600000"]})

    result = query_wencai_candidates(
        "非ST股票", pit_universe, cookie="test-cookie", getter=getter
    )

    assert result.matched_symbols == ("600000.SH", "000001.SZ")
    assert result.unmatched_symbols == ("430047.BJ",)
    assert result.returned_rows == 4
    assert calls["query"] == "非ST股票"
    assert calls["query_type"] == "stock"
    assert calls["loop"] == 1
    assert calls["perpage"] == 100
    assert calls["cookie"] == "test-cookie"


def test_missing_cookie_fails_before_network(pit_universe, monkeypatch):
    monkeypatch.delenv("WENCAI_COOKIE", raising=False)
    called = False

    def getter(**kwargs):
        nonlocal called
        called = True
        return FakeFrame({"股票代码": ["600000"]})

    with pytest.raises(WencaiScreeningError, match="Missing iWencai cookie"):
        query_wencai_candidates("非ST股票", pit_universe, getter=getter)
    assert called is False


def test_empty_result_fails_closed_by_default(pit_universe):
    def getter(**kwargs):
        return FakeFrame({"股票代码": []})

    with pytest.raises(WencaiScreeningError, match="empty result"):
        query_wencai_candidates("不存在的条件", pit_universe, cookie="x", getter=getter)


def test_ambiguous_code_columns_require_explicit_selection(pit_universe):
    def getter(**kwargs):
        return FakeFrame({"股票代码": ["600000"], "证券代码": ["600000"]})

    with pytest.raises(WencaiScreeningError, match="uniquely identify"):
        query_wencai_candidates("条件", pit_universe, cookie="x", getter=getter)


def test_unmatched_results_fail_closed(pit_universe):
    def getter(**kwargs):
        return FakeFrame({"股票代码": ["430047.BJ"]})

    with pytest.raises(WencaiScreeningError, match="none matched"):
        query_wencai_candidates("条件", pit_universe, cookie="x", getter=getter)


def test_query_exception_does_not_expose_exception_text(pit_universe):
    def getter(**kwargs):
        raise RuntimeError("cookie=secret-value")

    with pytest.raises(WencaiScreeningError) as error:
        query_wencai_candidates("条件", pit_universe, cookie="x", getter=getter)
    assert "secret-value" not in str(error.value)



def test_single_page_limit_fails_closed(pit_universe):
    def getter(**kwargs):
        return FakeFrame({"股票代码": [f"{600000 + i:06d}" for i in range(100)]})

    with pytest.raises(WencaiScreeningError, match="100-row single-page limit"):
        query_wencai_candidates("条件", pit_universe, cookie="x", getter=getter)


def test_multi_page_mode_is_rejected(pit_universe):
    with pytest.raises(ValueError, match="multi-page mode is disabled"):
        query_wencai_candidates(
            "条件", pit_universe, cookie="x", getter=lambda **kwargs: None, max_pages=2
        )
