from app.strategies.fibdiv.abcd import (
    ABCDGrid,
    CorrectionType,
    GridState,
    choose_b,
    correction_type,
    map_d_level,
)
from app.strategies.fibdiv.trend import Candle, Direction, Extremum
from app.strategies.fibdiv.trendlines import Ray
from app.strategies.fibdiv.zones import EventType, TrendEvent, TrendZones


def candle(i: int, open_: float, high: float, low: float, close: float) -> Candle:
    return Candle(i, open_, high, low, close)


def test_d_mapping_depth_thresholds_and_exact_boundaries() -> None:
    assert map_d_level(0.235999) is None
    assert map_d_level(0.236).level == 0.618
    assert map_d_level(0.618).level == 0.618
    assert map_d_level(0.6180001).level == 0.786
    assert map_d_level(0.786).target_level == -0.27
    assert map_d_level(0.7860001).level == 0.86
    assert map_d_level(0.86).target_level == -0.18
    assert map_d_level(0.8600001).level == 1
    assert map_d_level(1).target_level == 0
    assert map_d_level(1.000001) is None


def test_b_selection_uses_body_condition_for_both_directions() -> None:
    assert choose_b("long", candle(0, 10, 15, 9, 14), candle(1, 13, 14, 11, 12)) == 15
    assert choose_b("long", candle(0, 10, 15, 9, 12), candle(1, 13, 16, 11, 12)) == 16
    assert choose_b("short", candle(0, 15, 16, 10, 11), candle(1, 12, 14, 11, 13)) == 10
    assert choose_b("short", candle(0, 15, 16, 10, 13), candle(1, 12, 14, 8, 13)) == 8


def test_three_candle_correction_rules_and_mirror() -> None:
    long_bars = [candle(1, 10, 11, 8, 9), candle(2, 9, 10, 7, 8), candle(3, 8.5, 9, 6, 7)]
    short_bars = [candle(1, 10, 12, 9, 11), candle(2, 11, 13, 10, 12), candle(3, 11.5, 14, 11, 13)]
    assert correction_type(long_bars, "long")
    assert correction_type(short_bars, "short")
    assert not correction_type(long_bars[:2], "long")
    assert not correction_type([long_bars[0], candle(2, 11, 12, 8, 9), long_bars[2]], "long")


def test_aggressive_c_confirms_on_intrabar_wick_and_rejects_shallow_depth() -> None:
    long = ABCDGrid("long", 100, 200)
    point = long.update_c(candle(1, 160, 165, 137, 155), [], aggressive=True)
    assert point is not None and point.correction_type == CorrectionType.AGGRESSIVE
    assert point.depth == 0.63
    shallow = ABCDGrid("long", 100, 200)
    assert shallow.update_c(candle(1, 185, 190, 180, 187), [], aggressive=True) is None

    short = ABCDGrid("short", 200, 100)
    point = short.update_c(candle(1, 140, 163, 135, 145), [], aggressive=True)
    assert point is not None and point.depth == 0.63


def test_level_one_wick_without_closed_break_keeps_grid_active() -> None:
    grid = ABCDGrid("long", 100, 200)
    assert grid.update_c(candle(1, 105, 106, 95, 104), [], aggressive=True) is None
    assert grid.state == GridState.ACTIVE and grid.c is None
    short = ABCDGrid("short", 200, 100)
    assert short.update_c(candle(1, 195, 205, 194, 196), [], aggressive=True) is None
    assert short.state == GridState.ACTIVE and short.c is None


def test_level_one_closed_break_suspends_grid_before_mapping() -> None:
    grid = ABCDGrid("long", 100, 200)
    assert grid.update_c(candle(1, 101, 102, 98, 99), [], aggressive=True) is None
    assert grid.state == GridState.SUSPENDED
    short = ABCDGrid("short", 200, 100)
    assert short.update_c(candle(1, 199, 205, 198, 201), [], aggressive=True) is None
    assert short.state == GridState.SUSPENDED


def test_forming_candle_cannot_break_level_one_or_form_three_candle_c() -> None:
    grid = ABCDGrid("long", 100, 200)
    assert grid.update_c(candle(1, 101, 102, 98, 99), [], aggressive=True, closed=False) is None
    assert grid.state == GridState.ACTIVE and grid.c is None
    bars = [
        candle(1, 170, 171, 160, 165),
        candle(2, 165, 166, 150, 155),
        candle(3, 160, 161, 140, 145),
    ]
    assert grid.update_c(bars[-1], bars, aggressive=False, closed=False) is None
    assert grid.c is None
    assert grid.update_c(bars[-1], bars, aggressive=False) is not None


def test_countertrend_bias_save_signal_and_target_lifecycle() -> None:
    grid = ABCDGrid("long", 100, 200)
    grid.update_c(candle(1, 160, 165, 137, 155), [], aggressive=True)
    zones = TrendZones(None, None, "Buy", True)
    assert grid.signal(entry=140, stop=100, zones=TrendZones(None, None, "Sell", True),
                       countertrend=True) is None
    assert grid.signal(entry=140, stop=100) is None
    assert grid.signal(entry=140, stop=100, zones=TrendZones(None, None, "Buy", False)) is None
    assert grid.signal(entry=140, stop=100, zones=TrendZones(None, None, "Sell", True)) is None
    ordinary = grid.signal(entry=140, stop=100, zones=zones, min_rr=2)
    assert ordinary is not None
    signal = grid.signal(entry=140, stop=100, zones=zones, countertrend=True, save=True, min_rr=2)
    assert signal is not None
    assert signal.metadata["countertrend"] is True
    assert "countertrend mode" in signal.reasons
    assert signal.tp == [180, 227]
    assert signal.metadata["tp1_fraction"] == 0.5
    assert signal.metadata["tp_fractions"] == [0.5, 0.5]
    assert signal.metadata["move_remaining_sl_to_entry_after_tp1"]
    assert grid.stop_after_tp1(signal.entry) == 140
    grid.on_target(227)
    assert grid.state == GridState.COMPLETE
    assert grid.next_a == 137
    next_grid = grid.start_next_grid(250)
    assert next_grid.direction == "long" and next_grid.a == 137 and next_grid.b == 250
    assert next_grid.state == GridState.ACTIVE and next_grid.c is None
    try:
        grid.start_next_grid(130)
    except ValueError:
        pass
    else:
        raise AssertionError("wrong-direction B must be rejected")


def test_next_grid_requires_target_hit_and_suspended_grid_cannot_start() -> None:
    long = ABCDGrid("long", 100, 200)
    long.update_c(candle(1, 160, 165, 137, 155), [], aggressive=True)
    long.on_target(226.99)
    assert long.state == GridState.ACTIVE and long.next_a is None
    try:
        long.start_next_grid(250)
    except ValueError:
        pass
    else:
        raise AssertionError("next grid must be rejected before target")

    short = ABCDGrid("short", 200, 100)
    short.update_c(candle(1, 140, 163, 135, 145), [], aggressive=True)
    short.on_target(73)
    assert short.state == GridState.COMPLETE and short.next_a == 163
    next_grid = short.start_next_grid(80)
    assert next_grid.direction == "short" and next_grid.a == 163 and next_grid.b == 80
    assert next_grid.state == GridState.ACTIVE and next_grid.c is None

    suspended = ABCDGrid("short", 200, 100)
    suspended.update_c(candle(1, 301, 302, 299, 301), [], aggressive=True)
    assert suspended.state == GridState.SUSPENDED
    try:
        suspended.start_next_grid(80)
    except ValueError:
        pass
    else:
        raise AssertionError("suspended grid must not start a successor")


def test_suspended_grid_resumes_only_on_confirmed_htf_breakout_in_direction() -> None:
    grid = ABCDGrid("long", 100, 200)
    grid.update_c(candle(1, 99, 100, 98, 99), [], aggressive=True)
    ray = Ray(Extremum(0, 80, "high"), Extremum(1, 90, "high"), Direction.DOWN, "outer")
    unconfirmed = TrendEvent(EventType.BREAKOUT, ray, 2, "up", False)
    stale = TrendEvent(EventType.BREAKOUT_CONFIRMED, ray, 1, "up", True, "1D")
    same_index = TrendEvent(
        EventType.BREAKOUT_CONFIRMED, ray, grid.suspended_at_index, "up", True, "1D"
    )
    confirmed = TrendEvent(EventType.BREAKOUT_CONFIRMED, ray, 3, "up", True, "1D")
    assert not grid.resume_after_htf_breakout(unconfirmed, new_a=95, new_b=150)
    assert not grid.resume_after_htf_breakout(stale, new_a=95, new_b=150)
    assert not grid.resume_after_htf_breakout(same_index, new_a=95, new_b=150)
    assert grid.resume_after_htf_breakout(confirmed, new_a=95, new_b=150)
    assert grid.state == GridState.ACTIVE and grid.a == 95 and grid.b == 150 and grid.c is None


def test_closed_new_extreme_before_c_moves_top_and_c_uses_new_b() -> None:
    grid = ABCDGrid("long", 100, 200)
    assert grid.update_c(candle(1, 180, 210, 178, 205), [], aggressive=True) is None
    assert grid.b == 210 and grid.c is None and grid.state == GridState.ACTIVE
    point = grid.update_c(candle(2, 170, 172, 140, 150), [], aggressive=True)
    assert point is not None and point.price == 140
    assert abs(point.depth - 70 / 110) < 1e-9
    assert grid.target() is not None and abs(grid.target() - 239.7) < 1e-9


def test_rally_past_b_after_c_keeps_top_and_c_for_the_trade() -> None:
    grid = ABCDGrid("long", 100, 200)
    grid.update_c(candle(1, 160, 165, 137, 155), [], aggressive=True)
    c_before = grid.c
    assert grid.update_c(candle(2, 180, 210, 178, 205), [], aggressive=True) == c_before
    assert grid.b == 200 and grid.c == c_before and grid.state == GridState.ACTIVE


def test_forming_new_extreme_does_not_move_top() -> None:
    grid = ABCDGrid("long", 100, 200)
    assert grid.update_c(candle(1, 180, 210, 178, 205), [], aggressive=True, closed=False) is None
    assert grid.b == 200 and grid.state == GridState.ACTIVE


def test_short_new_low_moves_top_for_mirrored_grid() -> None:
    grid = ABCDGrid("short", 200, 100)
    assert grid.update_c(candle(1, 110, 112, 90, 95), [], aggressive=True) is None
    assert grid.b == 90 and grid.c is None and grid.state == GridState.ACTIVE


def test_risk_acceptance_and_rejection_for_both_directions() -> None:
    long_zones = TrendZones(None, None, "Buy", True)
    long = ABCDGrid("long", 100, 200)
    long.update_c(candle(1, 160, 165, 137, 155), [], aggressive=True)
    assert long.signal(entry=140, stop=100, zones=long_zones, min_rr=2) is not None
    assert long.signal(entry=140, stop=100, zones=long_zones, min_rr=3) is None

    short_zones = TrendZones(None, None, "Sell", True)
    short = ABCDGrid("short", 200, 100)
    short.update_c(candle(1, 140, 163, 135, 145), [], aggressive=True)
    assert short.signal(entry=140, stop=180, zones=short_zones, min_rr=1.5) is not None
    assert short.signal(entry=140, stop=180, zones=short_zones, min_rr=2) is None


def test_grid_can_repeat_break_resume_and_break_cycle() -> None:
    grid = ABCDGrid("long", 100, 200)
    grid.update_c(candle(1, 99, 100, 98, 99), [], aggressive=True)
    ray = Ray(Extremum(0, 80, "high"), Extremum(1, 90, "high"), Direction.DOWN, "outer")
    confirmed = TrendEvent(EventType.BREAKOUT_CONFIRMED, ray, 3, "up", True, "1D")
    assert grid.resume_after_htf_breakout(confirmed, new_a=95, new_b=150)
    grid.update_c(candle(4, 94, 95, 93, 94), [], aggressive=True)
    assert grid.state == GridState.SUSPENDED
    assert not grid.resume_after_htf_breakout(confirmed, new_a=90, new_b=140)
    next_confirmed = TrendEvent(EventType.BREAKOUT_CONFIRMED, ray, 5, "up", True, "1D")
    assert grid.resume_after_htf_breakout(next_confirmed, new_a=90, new_b=140)
    assert grid.state == GridState.ACTIVE and grid.a == 90 and grid.b == 140 and grid.c is None

    short = ABCDGrid("short", 200, 100)
    short.update_c(candle(1, 301, 302, 299, 301), [], aggressive=True)
    short_ray = Ray(Extremum(0, 220, "low"), Extremum(1, 210, "low"), Direction.UP, "outer")
    short_confirmed = TrendEvent(EventType.BREAKOUT_CONFIRMED, short_ray, 3, "down", True, "1D")
    assert not short.resume_after_htf_breakout(
        TrendEvent(EventType.BREAKOUT_CONFIRMED, short_ray, 1, "down", True, "1D"),
        new_a=205, new_b=120,
    )
    assert short.resume_after_htf_breakout(short_confirmed, new_a=205, new_b=120)
    assert short.state == GridState.ACTIVE and short.a == 205 and short.b == 120
