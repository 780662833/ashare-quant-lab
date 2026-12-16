"""CZSC-native daily buy-point signals; no local Chan rules are reimplemented."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

NATIVE_SIGNAL_VERSION = "czsc_native_buy_points_v1"
DEFAULT_WARMUP_BARS = 60

# These are CZSC's own registered signal functions. Their algorithms and
# versioned semantics remain owned by the upstream CZSC project.
NATIVE_SIGNALS: tuple[dict[str, Any], ...] = (
    {"name": "cxt_first_buy_V221126", "freq": "日线", "di": 1},
    {
        "name": "cxt_second_bs_V230320",
        "freq": "日线",
        "di": 1,
        "ma_type": "SMA",
        "timeperiod": 21,
    },
    {"name": "cxt_third_buy_V230228", "freq": "日线", "di": 1},
)

_POINT_LABELS = (("一买", "1B"), ("二买", "2B"), ("三买", "3B"))
_SIGNAL_FUNCTIONS = {
    "1B": "cxt_first_buy_V221126",
    "2B": "cxt_second_bs_V230320",
    "3B": "cxt_third_buy_V230228",
}
_METADATA_COLUMNS = {"dt", "date", "symbol", "instrument"}


def _as_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value)
    return text[:10] if len(text) >= 10 else text


def _point_type(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    if "其他" in text:
        return None
    for label, point_type in _POINT_LABELS:
        if label in text:
            return point_type
    return None


def _records(frame: Any) -> list[dict[str, Any]]:
    if hasattr(frame, "iter_rows"):
        return list(frame.iter_rows(named=True))
    if hasattr(frame, "to_dict"):
        try:
            return list(frame.to_dict(orient="records"))
        except TypeError:
            pass
    raise TypeError("CZSC generate_czsc_signals must return a DataFrame-like object")


def build_signal_lifecycle(
    daily_signal_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Summarize native signal state transitions across every emitted daily row.

    A lifecycle is a consecutive run of the same active native signal value.
    The close date is the first inactive or changed session; last_active_date
    remains the previous session. No trading rule or indicator is inferred.
    """
    if not daily_signal_rows:
        return [], {}

    keys = sorted(
        {
            key
            for row in daily_signal_rows
            for key in row.get("signal_values", {})
        }
    )
    episodes: list[dict[str, Any]] = []
    for key in keys:
        current: dict[str, Any] | None = None
        for row in daily_signal_rows:
            signal_date = row.get("signal_date")
            value = row.get("signal_values", {}).get(key)
            point_type = _point_type(value)
            active = point_type is not None
            if active:
                if current is None:
                    current = {
                        "point_type": point_type,
                        "signal_key": key,
                        "signal_function": _SIGNAL_FUNCTIONS[point_type],
                        "signal_value": str(value),
                        "first_date": signal_date,
                        "last_active_date": signal_date,
                        "active_session_count": 1,
                    }
                elif current["signal_value"] == str(value):
                    current["last_active_date"] = signal_date
                    current["active_session_count"] += 1
                else:
                    current.update(
                        {
                            "end_date": signal_date,
                            "end_reason": "signal_value_changed",
                        }
                    )
                    episodes.append(current)
                    current = {
                        "point_type": point_type,
                        "signal_key": key,
                        "signal_function": _SIGNAL_FUNCTIONS[point_type],
                        "signal_value": str(value),
                        "first_date": signal_date,
                        "last_active_date": signal_date,
                        "active_session_count": 1,
                    }
            elif current is not None:
                current.update(
                    {
                        "end_date": signal_date,
                        "end_reason": "signal_inactive",
                    }
                )
                episodes.append(current)
                current = None

        if current is not None:
            current.update({"end_date": None, "end_reason": "window_end"})
            episodes.append(current)

    episodes.sort(key=lambda item: (item["first_date"] or "", item["point_type"], item["signal_key"]))
    first_appearances: dict[str, dict[str, Any]] = {}
    for episode in episodes:
        point_type = episode["point_type"]
        if point_type not in first_appearances:
            first_appearances[point_type] = {
                "first_date": episode["first_date"],
                "signal_key": episode["signal_key"],
                "signal_value": episode["signal_value"],
            }
    return episodes, first_appearances


def generate_native_buy_points(
    raw_bars: list[Any],
    *,
    instrument: str,
    start_date: str,
    warmup_bars: int = DEFAULT_WARMUP_BARS,
) -> dict[str, Any]:
    """Run CZSC's registered 1B/2B/3B signal functions sequentially.

    The native batch generator updates its signal engine bar by bar, so a
    signal is emitted only from information available at that row's date. The
    warmup bars are processed before output begins. No local pattern, divergence,
    stroke, pivot, or confirmation formula is applied here.
    """
    if not raw_bars:
        raise ValueError(f"No CZSC RawBar values supplied for {instrument}")
    if warmup_bars < 1:
        raise ValueError("warmup_bars must be >= 1")

    try:
        import czsc
    except ImportError as exc:
        raise RuntimeError(
            'Install the optional CZSC dependency with: python -m pip install -e ".[chan]"'
        ) from exc

    generate = getattr(czsc, "generate_czsc_signals", None)
    if generate is None:
        raise RuntimeError(
            f"Installed CZSC {getattr(czsc, '__version__', 'unknown')} "
            "does not expose generate_czsc_signals"
        )

    effective_warmup = min(warmup_bars, max(1, len(raw_bars) - 1))
    frame = generate(
        raw_bars,
        signals_config=[dict(item) for item in NATIVE_SIGNALS],
        sdt=start_date.replace("-", ""),
        init_n=effective_warmup,
        df=True,
    )
    rows = _records(frame)

    daily_signal_rows: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    for row in rows:
        signal_date = _as_date(row.get("dt", row.get("date")))
        signal_values = {
            str(key): None if value is None else str(value)
            for key, value in row.items()
            if key not in _METADATA_COLUMNS
        }
        daily_signal_rows.append(
            {"instrument": instrument, "signal_date": signal_date, "signal_values": signal_values}
        )
        for key, value in row.items():
            point_type = _point_type(value)
            if point_type is None:
                continue
            signals.append(
                {
                    "instrument": instrument,
                    "point_type": point_type,
                    "status": "CZSC_NATIVE_SIGNAL",
                    "signal_date": signal_date,
                    "confirmation_date": signal_date,
                    "signal_function": _SIGNAL_FUNCTIONS[point_type],
                    "signal_key": str(key),
                    "signal_value": str(value),
                    "evidence": {
                        "source": "czsc.generate_czsc_signals",
                        "native_signal_function": _SIGNAL_FUNCTIONS[point_type],
                        "native_signal_key": str(key),
                        "native_signal_value": str(value),
                    },
                }
            )

    daily_signal_rows.sort(key=lambda item: item["signal_date"] or "")
    signals.sort(
        key=lambda item: (
            item["signal_date"] or "",
            item["point_type"],
            item["signal_key"],
        )
    )
    counts = {"1B": 0, "2B": 0, "3B": 0}
    for item in signals:
        counts[item["point_type"]] += 1
    lifecycle, first_appearances = build_signal_lifecycle(daily_signal_rows)

    return {
        "instrument": instrument,
        "engine": "czsc.generate_czsc_signals",
        "signal_rule_version": NATIVE_SIGNAL_VERSION,
        "czsc_version": getattr(czsc, "__version__", None),
        "signal_config": [dict(item) for item in NATIVE_SIGNALS],
        "warmup_bars": effective_warmup,
        "output_rows": len(rows),
        "signals": signals,
        "daily_signal_rows": daily_signal_rows,
        "signal_lifecycle": lifecycle,
        "first_appearances": first_appearances,
        "signal_counts": counts,
        "limitations": [
            "Signal definitions are exactly those of the installed CZSC package.",
            "The 2B signal uses CZSC cxt_second_bs_V230320 with SMA(21) defaults explicitly set.",
            "Signals are daily-frequency outputs; no intraday confirmation is added.",
            "Lifecycle intervals describe native daily signal-value persistence, not trade holding periods.",
        ],
    }
