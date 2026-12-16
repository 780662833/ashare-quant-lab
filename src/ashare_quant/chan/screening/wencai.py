"""Low-frequency iWencai screening adapter based on the community pywencai package.

This module never treats the live query result as a historical point-in-time
universe. It intersects current query candidates with the caller-supplied
CNEquity PIT universe and fails closed on ambiguous or malformed responses.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import polars as pl


class WencaiScreeningError(RuntimeError):
    """Raised when a Wencai query cannot be trusted as a screening result."""


DEFAULT_CODE_COLUMNS = (
    "股票代码",
    "证券代码",
    "代码",
    "code",
    "股票代码(不复权)",
)
DEFAULT_NAME_COLUMNS = ("股票简称", "证券简称", "股票名称", "名称", "name")



@dataclass(frozen=True, slots=True)
class WencaiScreeningResult:
    query: str
    effective_query: str
    query_sha256: str
    fetched_at: str
    code_column: str
    returned_rows: int
    unique_returned_symbols: tuple[str, ...]
    matched_symbols: tuple[str, ...]
    unmatched_symbols: tuple[str, ...]
    name_column: str
    excluded_st_rows: int


def _canonical_symbol(value: Any) -> str | None:
    """Normalize common iWencai codes to CNEquity's six-digit.SZ/SH form."""
    if value is None:
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    raw = str(value).strip().upper().replace(" ", "")
    if not raw:
        return None
    raw = raw.removeprefix("'")
    match = re.fullmatch(r"(\d{6})(?:\.(SH|SZ|BJ))?", raw)
    if not match:
        return None
    code, exchange = match.groups()
    if exchange is None:
        if code.startswith(("600", "601", "603", "605", "688", "689")):
            exchange = "SH"
        elif code.startswith(("000", "001", "002", "003", "300", "301")):
            exchange = "SZ"
        else:
            return None
    return f"{code}.{exchange}"


def _resolve_code_column(columns: list[str], requested: str | None) -> str:
    if requested is not None:
        if requested not in columns:
            raise WencaiScreeningError(
                f"Configured Wencai code column {requested!r} is absent; "
                f"available columns: {columns}"
            )
        return requested
    matches = [name for name in DEFAULT_CODE_COLUMNS if name in columns]
    if len(matches) != 1:
        raise WencaiScreeningError(
            "Cannot uniquely identify the Wencai stock-code column. "
            f"Candidates found: {matches}; available columns: {columns}. "
            "Set code_column explicitly after inspecting the returned schema."
        )
    return matches[0]


def _resolve_name_column(columns: list[str]) -> str:
    """Require a returned security-name field so ST labels can be checked locally."""
    matches = [name for name in DEFAULT_NAME_COLUMNS if name in columns]
    if len(matches) != 1:
        raise WencaiScreeningError(
            "Cannot uniquely identify the Wencai stock-name column required for "
            f"ST/*ST exclusion. Candidates found: {matches}; available columns: {columns}."
        )
    return matches[0]


def _is_st_name(value: Any) -> bool:
    if value is None:
        return False
    name = str(value).strip().upper().replace(" ", "")
    return re.match(r"^(?:\*?ST|S\*?ST)", name) is not None


def _default_getter(**kwargs: Any) -> Any:
    try:
        import pywencai
    except ImportError as exc:
        raise WencaiScreeningError(
            "pywencai is not installed. Install the optional 'wencai' extra."
        ) from exc
    return pywencai.get(**kwargs)


def query_wencai_candidates(
    query: str,
    pit_universe: pl.DataFrame,
    *,
    cookie: str | None = None,
    code_column: str | None = None,
    universe_column: str = "instrument",
    max_pages: int = 1,
    retry: int = 2,
    page_sleep_seconds: float = 1.0,
    request_params: Mapping[str, Any] | None = None,
    getter: Callable[..., Any] | None = None,
    allow_empty: bool = False,
) -> WencaiScreeningResult:
    """Query iWencai and intersect its current results with a CNEquity PIT universe.

    Cookie is read from WENCAI_COOKIE unless explicitly supplied. It is never
    logged, serialized, or included in the result. Network access occurs only
    when this function is explicitly called by the application.
    """
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty Wencai natural-language condition")
    if universe_column not in pit_universe.columns:
        raise ValueError(f"PIT universe is missing column {universe_column!r}")
    if max_pages != 1:
        raise ValueError(
            "The pinned pywencai-fix API does not expose a reliable pagination receipt; "
            "multi-page mode is disabled to prevent silently accepting partial results. "
            "Narrow the Wencai query so it returns fewer than 100 rows."
        )
    if retry < 0:
        raise ValueError("retry must be >= 0")
    if page_sleep_seconds < 0:
        raise ValueError("page_sleep_seconds must be >= 0")

    effective_cookie = cookie or os.getenv("WENCAI_COOKIE")
    if not effective_cookie:
        raise WencaiScreeningError(
            "Missing iWencai cookie. Set WENCAI_COOKIE in the process environment "
            "or pass cookie explicitly; never commit it to the repository."
        )

    universe_values = pit_universe[universe_column].cast(pl.String).to_list()
    universe_symbols = {
        symbol for value in universe_values
        if (symbol := _canonical_symbol(value)) is not None
    }
    if not universe_symbols:
        raise WencaiScreeningError("The supplied CNEquity PIT universe has no supported SH/SZ symbols")

    effective_query = f"{query.strip()} 股票简称不包含ST"
    call_getter = getter or _default_getter
    try:
        frame = call_getter(
            query=effective_query,
            query_type="stock",
            cookie=effective_cookie,
            loop=1,
            perpage=100,
            retry=retry,
            sleep=page_sleep_seconds,
            log=False,
            request_params=dict(request_params or {}),
        )
    except WencaiScreeningError:
        raise
    except Exception as exc:
        # Do not include exception repr: third-party errors may contain request
        # headers or credential-bearing URLs.
        raise WencaiScreeningError(
            f"pywencai query failed ({type(exc).__name__}); no local fallback was used"
        ) from exc

    if frame is None or not hasattr(frame, "columns") or not hasattr(frame, "__len__"):
        raise WencaiScreeningError(
            "pywencai returned an unsupported result type; expected a tabular DataFrame"
        )
    columns = [str(column) for column in frame.columns]
    if len(frame) >= 100:
        raise WencaiScreeningError(
            "pywencai reached the 100-row single-page limit; result completeness is unknown. "
            "Narrow the Wencai query. Multi-page mode is intentionally disabled because "
            "pywencai-fix can return a partial DataFrame when a later page fails."
        )
    if len(frame) == 0:
        if not allow_empty:
            raise WencaiScreeningError(
                "pywencai returned an empty result. Treating it as an upstream/query "
                "failure by default; set allow_empty=True only after validating the query."
            )
        returned_values: list[Any] = []
        resolved_column = code_column or ""
        name_column = ""
        excluded_st_rows = 0
    else:
        resolved_column = _resolve_code_column(columns, code_column)
        name_column = _resolve_name_column(columns)
        try:
            raw_codes = frame[resolved_column].tolist()
            raw_names = frame[name_column].tolist()
            if len(raw_codes) != len(raw_names):
                raise WencaiScreeningError("Wencai code/name columns have different row counts")
            if any(
                name is None or not str(name).strip()
                or str(name).strip().lower() in {"nan", "none"}
                for name in raw_names
            ):
                raise WencaiScreeningError(
                    "Wencai stock-name column contains missing values; ST status cannot be verified"
                )
            excluded_st_rows = sum(1 for name in raw_names if _is_st_name(name))
            returned_values = [
                code for code, name in zip(raw_codes, raw_names, strict=True)
                if not _is_st_name(name)
            ]
        except WencaiScreeningError:
            raise
        except Exception as exc:
            raise WencaiScreeningError(
                f"Cannot read Wencai code/name columns {resolved_column!r}/{name_column!r}"
            ) from exc
        if len(frame) and not returned_values:
            raise WencaiScreeningError(
                "All returned Wencai rows were excluded by the mandatory ST/*ST name filter"
            )

    normalized: list[str] = []
    malformed_count = 0
    for value in returned_values:
        symbol = _canonical_symbol(value)
        if symbol is None:
            malformed_count += 1
        else:
            normalized.append(symbol)
    if malformed_count:
        raise WencaiScreeningError(
            f"{malformed_count} of {len(returned_values)} values in Wencai code column "
            f"{resolved_column!r} were malformed or outside the supported SH/SZ code formats"
        )

    unique_symbols = tuple(dict.fromkeys(normalized))
    matched = tuple(symbol for symbol in unique_symbols if symbol in universe_symbols)
    unmatched = tuple(symbol for symbol in unique_symbols if symbol not in universe_symbols)
    if unique_symbols and not matched:
        raise WencaiScreeningError(
            "Wencai returned symbols, but none matched the supplied CNEquity PIT universe; "
            "check query scope, code normalization, and as-of date."
        )

    return WencaiScreeningResult(
        query=query.strip(),
        effective_query=effective_query,
        query_sha256=hashlib.sha256(effective_query.encode("utf-8")).hexdigest(),
        fetched_at=datetime.now(timezone.utc).isoformat(),
        code_column=resolved_column,
        returned_rows=len(frame),
        unique_returned_symbols=unique_symbols,
        matched_symbols=matched,
        unmatched_symbols=unmatched,
        name_column=name_column,
        excluded_st_rows=excluded_st_rows,
    )
