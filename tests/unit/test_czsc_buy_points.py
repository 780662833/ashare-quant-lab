from __future__ import annotations

from types import SimpleNamespace

from ashare_quant.chan.buy_points import detect_buy_points


def bi(direction, low, high, start, end, power, ident):
    return SimpleNamespace(direction=direction, low=low, high=high, sdt=start,
                           edt=end, power=power, id=ident)


def test_first_buy_requires_lower_low_and_weaker_price_power():
    analyzer = SimpleNamespace(finished_bis=[
        bi("向下", 90, 110, "2026-01-01", "2026-01-03", 20, "a"),
        bi("向上", 90, 105, "2026-01-03", "2026-01-05", 15, "b"),
        bi("向下", 85, 105, "2026-01-05", "2026-01-08", 12, "c"),
    ], zs_list=[])
    result = detect_buy_points(analyzer, instrument="600000.SH")
    one = [x for x in result["signals"] if x["point_type"] == "1B"]
    assert len(one) == 1
    assert one[0]["status"] == "STRUCTURAL_CANDIDATE"
    assert one[0]["confirmation_date"] == "2026-01-08"
    assert one[0]["evidence"]["weaker_price_power"] is True


def test_first_buy_does_not_claim_confirmation_without_power_evidence():
    analyzer = SimpleNamespace(finished_bis=[
        bi("down", 90, 110, "2026-01-01", "2026-01-03", None, "a"),
        bi("up", 90, 105, "2026-01-03", "2026-01-05", None, "b"),
        bi("down", 85, 105, "2026-01-05", "2026-01-08", None, "c"),
    ], zs_list=[])
    result = detect_buy_points(analyzer, instrument="600000.SH")
    one = [x for x in result["signals"] if x["point_type"] == "1B"]
    assert one[0]["status"] == "INSUFFICIENT_DIVERGENCE_EVIDENCE"
    assert one[0]["signal_date"] is None


def test_third_buy_requires_breakout_and_completed_retest_above_pivot():
    zone = SimpleNamespace(zd=100.0, zg=105.0, sdt="2026-01-01",
                           edt="2026-01-10", id="z1")
    analyzer = SimpleNamespace(finished_bis=[
        bi("up", 103, 108, "2026-01-11", "2026-01-15", 4, "b1"),
        bi("down", 106, 108, "2026-01-15", "2026-01-18", 2, "b2"),
    ], zs_list=[zone])
    result = detect_buy_points(analyzer, instrument="600000.SH")
    three = [x for x in result["signals"] if x["point_type"] == "3B"]
    assert len(three) == 1
    assert three[0]["status"] == "STRUCTURAL_CANDIDATE"
    assert three[0]["evidence"]["retest_low"] > three[0]["evidence"]["pivot_zg"]


def test_third_buy_rejected_when_retest_falls_into_pivot():
    zone = SimpleNamespace(zd=100.0, zg=105.0, sdt="2026-01-01",
                           edt="2026-01-10", id="z1")
    analyzer = SimpleNamespace(finished_bis=[
        bi("up", 103, 108, "2026-01-11", "2026-01-15", 4, "b1"),
        bi("down", 103, 108, "2026-01-15", "2026-01-18", 2, "b2"),
    ], zs_list=[zone])
    result = detect_buy_points(analyzer, instrument="600000.SH")
    assert not [x for x in result["signals"] if x["point_type"] == "3B"]


def test_second_buy_is_next_higher_low_pullback_after_first_buy():
    analyzer = SimpleNamespace(finished_bis=[
        bi("down", 90, 110, "2026-01-01", "2026-01-03", 20, "a"),
        bi("up", 90, 105, "2026-01-03", "2026-01-05", 15, "b"),
        bi("down", 85, 105, "2026-01-05", "2026-01-08", 12, "c"),
        bi("up", 85, 100, "2026-01-08", "2026-01-10", 10, "d"),
        bi("down", 88, 100, "2026-01-10", "2026-01-13", 8, "e"),
    ], zs_list=[])
    result = detect_buy_points(analyzer, instrument="600000.SH")
    two = [x for x in result["signals"] if x["point_type"] == "2B"]
    assert len(two) == 1
    assert two[0]["reference_ids"] == ["c", "d", "e"]
    assert two[0]["confirmation_date"] == "2026-01-13"
