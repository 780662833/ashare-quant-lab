"""Versioned, evidence-first daily Chan buy-point candidate rules.

Rules are intentionally conservative and expose structural candidates separately
from confirmed signals. They are research heuristics, not a claim of canonical
Chan-theory interpretation or a trading recommendation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any

RULE_VERSION = "czsc_daily_buy_points_v0.1.0"


@dataclass(frozen=True, slots=True)
class BuyPointEvidence:
    instrument: str
    point_type: str
    rule_version: str
    status: str
    signal_date: str | None
    confirmation_date: str | None
    reference_ids: tuple[str, ...]
    evidence: dict[str, Any]
    limitations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["reference_ids"] = list(self.reference_ids)
        value["limitations"] = list(self.limitations)
        return value


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if value is not None:
            return value
    return default


def _date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return str(value)[:10]


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _direction(bi: Any) -> str | None:
    raw = _get(bi, "direction")
    text = str(_get(raw, "value", default=raw)).lower()
    if "up" in text or "向上" in text:
        return "up"
    if "down" in text or "向下" in text:
        return "down"
    return None


def _bi_record(bi: Any, index: int) -> dict[str, Any] | None:
    start_fx = _get(bi, "fx_a")
    end_fx = _get(bi, "fx_b")
    start = _date(_get(bi, "sdt", default=_get(start_fx, "dt")))
    end = _date(_get(bi, "edt", default=_get(end_fx, "dt")))
    high = _number(_get(bi, "high"))
    low = _number(_get(bi, "low"))
    direction = _direction(bi)
    if not all((start, end, direction, high is not None, low is not None)):
        return None
    return {
        "id": str(_get(bi, "id", default=f"bi-{index}")),
        "index": index,
        "direction": direction,
        "sdt": start,
        "edt": end,
        "high": high,
        "low": low,
        "power": _number(_get(bi, "power", "power_price")),
    }


def _extract_bis(analyzer: Any) -> list[dict[str, Any]]:
    raw = _get(analyzer, "finished_bis", "bi_list", default=[])
    records = [_bi_record(item, i) for i, item in enumerate(raw or [])]
    return [item for item in records if item is not None]


def _extract_zones(analyzer: Any) -> list[dict[str, Any]]:
    raw = _get(analyzer, "zs_list", default=[]) or []
    zones = []
    for i, zone in enumerate(raw):
        zd = _number(_get(zone, "zd"))
        zg = _number(_get(zone, "zg"))
        bis = _get(zone, "bis", default=[]) or []
        if zd is None or zg is None or zd > zg:
            continue
        start = _date(_get(zone, "sdt", default=_get(bis[0], "sdt") if bis else None))
        end = _date(_get(zone, "edt", default=_get(bis[-1], "edt") if bis else None))
        zones.append({"id": str(_get(zone, "id", default=f"zs-{i}")),
                      "zd": zd, "zg": zg, "sdt": start, "edt": end})
    return zones


def detect_buy_points(analyzer: Any, *, instrument: str) -> dict[str, Any]:
    """Evaluate daily structural rules on completed CZSC strokes and zones.

    1B: three-stroke down/up/down sequence, lower second trough, and a weaker
        third-stroke price power when CZSC exposes comparable power values.
    2B: after a 1B structural setup, an upstroke followed by a higher-low
        completed downstroke.
    3B: completed upstroke closes structurally above a pivot high (stroke high),
        followed by a completed pullback whose low remains above pivot zg.

    If required momentum or structure fields are absent, the rule reports an
    explicit candidate/insufficient-evidence state rather than fabricating it.
    """
    bis = _extract_bis(analyzer)
    zones = _extract_zones(analyzer)
    signals: list[BuyPointEvidence] = []
    limitations: list[str] = []
    if len(bis) < 3:
        limitations.append("fewer_than_three_parseable_finished_strokes")

    # First buy point: a three-stroke down/up/down reversal structure.
    for i in range(2, len(bis)):
        a, b, c = bis[i - 2:i + 1]
        if [a["direction"], b["direction"], c["direction"]] != ["down", "up", "down"]:
            continue
        lower_low = c["low"] < a["low"]
        if not lower_low:
            continue
        power_comparable = a["power"] is not None and c["power"] is not None
        weaker = power_comparable and c["power"] < a["power"]
        status = "STRUCTURAL_CANDIDATE" if weaker else "INSUFFICIENT_DIVERGENCE_EVIDENCE"
        signals.append(BuyPointEvidence(
            instrument, "1B", RULE_VERSION, status, c["edt"] if weaker else None,
            c["edt"] if weaker else None, (a["id"], b["id"], c["id"]),
            {"pattern": "down_up_down", "first_down_low": a["low"],
             "third_down_low": c["low"], "lower_low": lower_low,
             "first_down_power": a["power"], "third_down_power": c["power"],
             "weaker_price_power": weaker},
            () if weaker else ("CZSC stroke power unavailable or not weaker; divergence not confirmed",),
        ))

    # Second buy point: rebound then higher-low pullback after a qualifying 1B.
    one_buy_indices = []
    for item in signals:
        if item.point_type == "1B" and item.status == "STRUCTURAL_CANDIDATE":
            one_buy_indices.append(int(item.reference_ids[-1].split("-")[-1])
                                   if item.reference_ids[-1].startswith("bi-") else -1)
    # Use stroke sequence directly so reference IDs do not control rule behavior.
    for i in range(2, len(bis)):
        a, b, c = bis[i - 2:i + 1]
        if [a["direction"], b["direction"], c["direction"]] != ["down", "up", "down"]:
            continue
        prior_one = any(
            x["direction"] == "down" and x["low"] < a["low"]
            for x in bis[:i - 2]
        )
        if prior_one and c["low"] > a["low"]:
            signals.append(BuyPointEvidence(
                instrument, "2B", RULE_VERSION, "STRUCTURAL_CANDIDATE",
                c["edt"], c["edt"], (a["id"], b["id"], c["id"]),
                {"pattern": "down_up_higher_low_down", "pullback_low": c["low"],
                 "reference_low": a["low"], "higher_low": True},
                ("Requires manual validation of preceding 1B and trend context",),
            ))

    # Third buy point: a completed breakout and a completed retest above pivot top.
    for zone in zones:
        later = [x for x in bis if zone["edt"] and x["sdt"] >= zone["edt"]]
        for j in range(len(later) - 1):
            breakout, retest = later[j], later[j + 1]
            if (breakout["direction"] == "up" and breakout["high"] > zone["zg"]
                    and retest["direction"] == "down" and retest["low"] > zone["zg"]):
                signals.append(BuyPointEvidence(
                    instrument, "3B", RULE_VERSION, "STRUCTURAL_CANDIDATE",
                    retest["edt"], retest["edt"], (zone["id"], breakout["id"], retest["id"]),
                    {"pivot_zd": zone["zd"], "pivot_zg": zone["zg"],
                     "breakout_high": breakout["high"], "retest_low": retest["low"],
                     "breakout_above_pivot": True, "retest_holds_above_pivot": True},
                    ("Uses completed daily strokes; no lower-timeframe confirmation",),
                ))
                break

    signals.sort(key=lambda x: (x.signal_date or "", x.point_type, x.reference_ids))
    return {
        "instrument": instrument,
        "rule_version": RULE_VERSION,
        "finished_stroke_count": len(bis),
        "pivot_zone_count": len(zones),
        "parseable_stroke_count": len(bis),
        "signals": [item.to_dict() for item in signals],
        "structure_summary": {"strokes": bis, "pivot_zones": zones},
        "limitations": limitations,
    }
