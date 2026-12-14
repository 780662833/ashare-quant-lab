"""Point-in-time SH/SZ board universe filters for the CZSC scanner."""
from __future__ import annotations
import polars as pl

# Apply only after CNEquity supplied the date-specific eligible universe.
BOARD_PREFIXES: dict[str, tuple[str, ...]] = {
    "sh_main": ("600", "601", "603", "605"),
    "star": ("688", "689"),
    "sz_main": ("000", "001", "002", "003"),
    "chinext": ("300", "301"),
}
TARGET_PREFIXES = tuple(p for values in BOARD_PREFIXES.values() for p in values)

class ChanUniverseError(ValueError):
    """Raised when the supplied point-in-time universe is malformed."""

def filter_target_board_universe(
    universe: pl.DataFrame, *, symbol_column: str = "instrument"
) -> pl.DataFrame:
    """Filter an already-admitted CNEquity universe by target board code.

    This function does not infer historical membership, ST state, suspension
    state, or tradability. Those remain separate point-in-time evidence checks.
    """
    if symbol_column not in universe.columns:
        raise ChanUniverseError(f"Universe is missing required column: {symbol_column}")
    if universe.is_empty():
        return universe.clone()
    if universe[symbol_column].null_count():
        raise ChanUniverseError("Universe contains null instrument identifiers")
    symbols = universe[symbol_column].cast(pl.String, strict=True)
    malformed = universe.filter(~symbols.str.contains(r"^\d{6}\.(SH|SZ|BJ)$"))
    if malformed.height:
        raise ChanUniverseError(
            "Universe contains non-canonical exchange symbols: "
            f"{malformed[symbol_column].head(5).to_list()}"
        )
    return (
        universe.filter(
            pl.col(symbol_column).cast(pl.String).str.slice(0, 3).is_in(list(TARGET_PREFIXES))
        )
        .unique(subset=[symbol_column], maintain_order=False)
        .sort(symbol_column)
    )
