from app.strategies.fibdiv.trend import (
    Candle,
    Direction,
    Extremum,
    TrendAutomaton,
    TrendState,
)
from app.strategies.fibdiv.trendlines import Ray, build_rays, daily_adjust
from app.strategies.fibdiv.zones import (
    EventType,
    ITEventTracker,
    TrendEvent,
    remove_stale_rays,
    zones_and_bias,
)


def bar(
    i: int, low: float, high: float, close: float | None = None, month: int | None = None
) -> Candle:
    close = (low + high) / 2 if close is None else close
    return Candle(i, close, high, low, close, month)


def test_three_candle_up_and_down_rules_and_ties() -> None:
    up = TrendAutomaton()
    for candle in (bar(0, 5, 8), bar(1, 5, 9), bar(2, 6, 10)):
        result = up.update(candle)
    assert result.state == TrendState.UP
    assert result.changed

    down = TrendAutomaton()
    for candle in (bar(0, 2, 10), bar(1, 3, 10), bar(2, 1, 9)):
        result = down.update(candle)
    assert result.state == TrendState.DOWN

    ties = TrendAutomaton()
    for candle in (bar(0, 5, 8), bar(1, 6, 9), bar(2, 6, 9)):
        result = ties.update(candle)
    assert result.state == TrendState.SEEKING_UP


def test_delayed_confirmation_and_extreme_recalculation() -> None:
    machine = TrendAutomaton()
    for candle in (bar(0, 5, 8), bar(1, 6, 9), bar(2, 5.5, 8.5), bar(3, 6, 9), bar(4, 7, 10)):
        result = machine.update(candle)
    assert result.state == TrendState.UP
    assert machine.extrema[0].index == 0
    assert machine.extrema[0].confirmation_index == 4

    reversal = TrendAutomaton()
    for candle in (bar(0, 1, 7), bar(1, 2, 8), bar(2, 1.5, 9)):
        reversal.update(candle)
    assert reversal.state == TrendState.UP
    update = reversal.update(bar(3, 2, 8))
    assert update.state == TrendState.SEEKING_DOWN
    update = reversal.update(bar(4, 1, 7))
    assert update.state == TrendState.DOWN
    assert update.changed and update.recalculated


def test_pending_uses_earliest_global_extreme_with_mirror_and_ties() -> None:
    up = TrendAutomaton()
    up_candles = (
        # The global low is tied at 0 and 2; the first occurrence must anchor.
        bar(0, 5, 8),
        bar(1, 6, 9),
        bar(2, 5, 8.5),
        bar(3, 6, 9),
        bar(4, 7, 10),
    )
    for candle in up_candles:
        result = up.update(candle)
    assert result.state == TrendState.UP
    assert [(point.index, point.confirmation_index) for point in up.extrema] == [(0, 4), (1, 4)]

    down = TrendAutomaton()
    down_candles = (
        # The global high is tied throughout the segment; keep index 0.
        bar(0, 2, 10),
        bar(1, 3, 10),
        bar(2, 3, 10),
        bar(3, 3, 9),
        bar(4, 1, 8),
    )
    for candle in down_candles:
        result = down.update(candle)
    assert result.state == TrendState.DOWN
    assert [(point.index, point.confirmation_index) for point in down.extrema] == [(0, 4), (1, 4)]


def test_convex_envelope_and_daily_adjustment_rules() -> None:
    monthly = [bar(0, 1, 7), bar(1, 3, 8), bar(2, 2, 9), bar(3, 5, 10)]
    pivots = [Extremum(0, 1, "low"), Extremum(2, 2, "low"), Extremum(3, 10, "high")]
    rays = build_rays(monthly, pivots, Direction.UP, as_of_index=3)
    assert rays and rays[0].a.index == 0

    daily = [bar(10, 2, 8, month=1), bar(11, 3, 9, month=1), bar(12, 5, 10, month=2)]
    first = Ray(Extremum(10, 2, "low"), Extremum(12, 5, "low"), Direction.UP, "outer")
    duplicate_b_month = Ray(Extremum(11, 3, "low"), Extremum(12, 5, "low"), Direction.UP, "inner")
    adjusted = daily_adjust([first, duplicate_b_month], daily, as_of_index=12)
    assert len(adjusted) == 1
    assert daily_adjust([first], daily, as_of_index=11) == []


def test_daily_adjust_moves_a_across_months_deterministically_and_respects_as_of() -> None:
    ray = Ray(Extremum(10, 5, "low"), Extremum(14, 6, "low"), Direction.UP, "outer")
    daily = [
        bar(10, 5, 8, month=1),
        bar(11, 4, 8, month=1),
        bar(12, 2, 8, month=2),
        bar(13, 4, 8, month=2),
        bar(14, 6, 9, month=3),
        # This would be an attractive future anchor, but is beyond as_of_index.
        bar(15, 0, 10, month=3),
    ]

    expected = [Ray(Extremum(12, 2, "low"), ray.b, ray.direction, ray.kind)]
    assert daily_adjust([ray], daily, as_of_index=14) == expected
    assert daily_adjust([ray], daily, as_of_index=14) == expected
    assert daily_adjust([ray], daily, as_of_index=11) == []


def test_daily_adjust_preserves_clear_source_ray_for_event_continuity() -> None:
    ray = Ray(Extremum(10, 5, "low"), Extremum(14, 7, "low"), Direction.UP, "outer")
    daily = [bar(10, 5, 8), bar(11, 6, 9), bar(12, 7, 10), bar(13, 8, 11), bar(14, 9, 12)]

    assert daily_adjust([ray], daily, as_of_index=14) == [ray]


def test_daily_adjust_drops_ray_when_only_clear_candidate_is_b() -> None:
    ray = Ray(Extremum(8, 4, "low"), Extremum(10, 6, "low"), Direction.UP, "outer")
    # The original A-to-B ray crosses this wick. Anchoring at B itself would
    # clear it, but would create a degenerate ray and must be rejected.
    daily = [bar(10, 5, 9, month=2)]

    assert daily_adjust([ray], daily, as_of_index=10) == []


def test_breakout_rejection_cancellation_and_delayed_daily_confirmation() -> None:
    ray = Ray(Extremum(0, 5, "low"), Extremum(2, 7, "low"), Direction.UP, "outer")
    tracker = ITEventTracker()
    tracker.update([ray], bar(2, 5, 6.5, close=6), "1D", as_of_index=2)
    assert (
        tracker.update([ray], bar(3, 6, 9, close=8.5), "1D", as_of_index=3)[0].type
        == EventType.BREAKOUT
    )
    events = tracker.update([ray], bar(4, 7, 10, close=9.5), "1D", as_of_index=4)
    assert events[0].type == EventType.BREAKOUT_CONFIRMED

    tracker = ITEventTracker()
    tracker.update([ray], bar(2, 5, 6.5, close=6), "1D", as_of_index=2)
    tracker.update([ray], bar(3, 6, 9, close=8.5), "1D", as_of_index=3)
    events = tracker.update([ray], bar(4, 6, 10, close=7), "1D", as_of_index=4)
    assert events[0].type == EventType.BREAKOUT_CANCELLED

    tracker = ITEventTracker()
    tracker.update([ray], bar(2, 5, 6.5, close=6), "1M", as_of_index=2)
    events = tracker.update([ray], bar(3, 7.5, 9, close=7.8), "1M", as_of_index=3)
    assert events[0].type == EventType.REJECTION


def test_daily_pending_breakout_survives_gap_then_cancels_on_reverse_crossing() -> None:
    ray = Ray(Extremum(0, 5, "low"), Extremum(2, 7, "low"), Direction.UP, "outer")
    tracker = ITEventTracker()
    tracker.update([ray], bar(2, 5, 6.5, close=6), "1D", as_of_index=2)
    breakout = tracker.update([ray], bar(3, 6, 9, close=8.5), "1D", as_of_index=3)
    assert breakout[0].type == EventType.BREAKOUT

    # Entire candle is below the line at index 3 (8); a gap alone must not cancel.
    assert tracker.update([ray], bar(4, 6, 7.5, close=7), "1D", as_of_index=4) == []
    assert tracker.pending[(0, 2)].event == breakout[0]

    # The next candle crosses the line and closes back below it.
    events = tracker.update([ray], bar(5, 7, 11, close=9.5), "1D", as_of_index=5)
    assert len(events) == 1
    assert events[0].type == EventType.BREAKOUT_CANCELLED
    assert tracker.pending == {}


def test_zones_and_bias_confirmation() -> None:
    lower = Ray(Extremum(0, 4, "low"), Extremum(2, 5, "low"), Direction.UP, "outer")
    upper = Ray(Extremum(0, 7, "high"), Extremum(2, 8, "high"), Direction.DOWN, "outer")
    event = ITEventTracker().update([lower], bar(2, 5, 7, close=6), "1D", as_of_index=2)[0]
    zones = zones_and_bias([lower, upper], 6, 2, event)
    assert zones.buy == lower and zones.sell == upper
    assert zones.bias == "Buy" and zones.bias_confirmed


def test_equal_buy_and_sell_levels_choose_rays_independent_of_input_order() -> None:
    buy_older_b = Ray(Extremum(0, 4, "low"), Extremum(2, 6, "low"), Direction.UP, "outer")
    buy_newer_b_inner = Ray(Extremum(1, 2, "low"), Extremum(3, 6, "low"), Direction.UP, "inner")
    buy_newer_b_outer = Ray(Extremum(1, 2, "low"), Extremum(3, 6, "low"), Direction.UP, "outer")
    sell_older_b = Ray(Extremum(0, 16, "high"), Extremum(2, 14, "high"), Direction.DOWN, "outer")
    sell_newer_b_inner = Ray(
        Extremum(1, 18, "high"), Extremum(3, 14, "high"), Direction.DOWN, "inner"
    )
    sell_newer_b_outer = Ray(
        Extremum(1, 18, "high"), Extremum(3, 14, "high"), Direction.DOWN, "outer"
    )

    rays = [
        buy_older_b,
        buy_newer_b_inner,
        buy_newer_b_outer,
        sell_older_b,
        sell_newer_b_inner,
        sell_newer_b_outer,
    ]
    forward = zones_and_bias(rays, 10, 4)
    reversed_order = zones_and_bias(list(reversed(rays)), 10, 4)

    assert forward.buy == reversed_order.buy == buy_newer_b_outer
    assert forward.sell == reversed_order.sell == sell_newer_b_outer


def test_wick_touch_rejects_and_keeps_close_side_for_bias() -> None:
    ray = Ray(Extremum(0, 5, "low"), Extremum(2, 7, "low"), Direction.UP, "outer")
    tracker = ITEventTracker()
    tracker.update([ray], bar(2, 5, 6.5, close=6), "1M", as_of_index=2)
    event = tracker.update([ray], bar(3, 6.5, 8, close=6.8), "1M", as_of_index=3)[0]
    assert event.type == EventType.REJECTION
    assert event.direction == "down"
    # Current price may have moved above the line; the event's close side controls bias.
    assert zones_and_bias([ray], 9, 3, event).bias == "Sell"


def test_crossing_close_is_immediate_monthly_breakout_without_pending() -> None:
    ray = Ray(Extremum(0, 5, "low"), Extremum(2, 7, "low"), Direction.UP, "outer")
    tracker = ITEventTracker()
    tracker.update([ray], bar(2, 5, 6.5, close=6), "1M", as_of_index=2)
    events = tracker.update([ray], bar(3, 6, 9, close=8.5), "1M", as_of_index=3)
    assert events[0].type == EventType.BREAKOUT and events[0].confirmed
    assert tracker.pending == {}


def test_gap_across_line_updates_side_without_breakout_or_pending() -> None:
    ray = Ray(Extremum(0, 5, "low"), Extremum(2, 7, "low"), Direction.UP, "outer")
    tracker = ITEventTracker()
    tracker.update([ray], bar(1, 4, 5.8, close=5), "1D", as_of_index=1)

    # The close changes sides, but the candle range stays entirely above the line.
    events = tracker.update([ray], bar(2, 7.1, 8, close=7.5), "1D", as_of_index=2)
    assert events == []
    assert tracker.pending == {}
    assert tracker.last_sides[(0, 2)] == "up"

    crossing_tracker = ITEventTracker()
    crossing_tracker.update([ray], bar(2, 5, 6.5, close=6), "1D", as_of_index=2)
    events = crossing_tracker.update([ray], bar(3, 6, 9, close=8.5), "1D", as_of_index=3)
    assert len(events) == 1
    assert events[0].type == EventType.BREAKOUT
    assert crossing_tracker.pending[(0, 2)].event == events[0]


def test_first_line_touch_without_prior_side_is_rejection() -> None:
    ray = Ray(Extremum(0, 5, "low"), Extremum(2, 7, "low"), Direction.UP, "outer")
    tracker = ITEventTracker()
    event = tracker.update([ray], bar(2, 6, 8, close=7.5), "1D", as_of_index=2)[0]
    assert event.type == EventType.REJECTION
    assert event.direction == "up"
    assert tracker.pending == {}


def test_tracker_waits_for_ray_b_confirmation_before_events_or_state() -> None:
    ray = Ray(
        Extremum(0, 5, "low", confirmation_index=0),
        Extremum(2, 7, "low", confirmation_index=4),
        Direction.UP,
        "outer",
    )
    tracker = ITEventTracker()

    # B exists at index 2, but the ray is unavailable until confirmation at 4.
    events = tracker.update([ray], bar(3, 8, 10, close=9), "1D", as_of_index=4)
    assert events == []
    assert tracker.pending == {}
    assert tracker.last_sides == {}

    # The first eligible touch has no prior side and is therefore a rejection.
    rejection = tracker.update([ray], bar(4, 8, 10.5, close=10), "1D", as_of_index=4)
    assert len(rejection) == 1
    assert rejection[0].type == EventType.REJECTION
    assert rejection[0].direction == "up"
    assert tracker.pending == {}
    assert tracker.last_sides == {(0, 2): "up"}

    breakout = tracker.update([ray], bar(5, 9, 11, close=9.5), "1D", as_of_index=5)
    assert len(breakout) == 1
    assert breakout[0].type == EventType.BREAKOUT
    assert breakout[0].direction == "down"
    assert tracker.pending[(0, 2)].event == breakout[0]


def test_upper_and_lower_envelopes_use_matching_pivots_for_both_directions() -> None:
    lower_candles = [
        bar(i, lo, hi)
        for i, (lo, hi) in enumerate([(5, 10), (6, 9), (4, 11), (6, 8), (9, 10), (11, 12)])
    ]
    upper_candles = [
        bar(i, lo, hi)
        for i, (lo, hi) in enumerate(
            [(5, 10), (6, 9), (4, 11), (5, 9), (6, 10.5), (7, 8), (5, 8.5)]
        )
    ]
    lower = build_rays(lower_candles, [], Direction.UP, as_of_index=5)
    upper = build_rays(upper_candles, [], Direction.DOWN, as_of_index=6)
    assert lower and upper
    assert all(ray.a.kind == ray.b.kind == "low" for ray in lower)
    assert all(ray.a.kind == ray.b.kind == "high" for ray in upper)
    assert lower[0].a.index == upper[0].a.index == 2
    assert lower[0].b.confirmation_index == 5
    assert upper[0].b.confirmation_index == 6
    assert all(
        ray.value_at(i) <= lower_candles[i].low
        for ray in lower
        for i in range(ray.a.index, ray.b.index + 1)
    )
    assert all(
        ray.value_at(i) >= upper_candles[i].high
        for ray in upper
        for i in range(ray.a.index, ray.b.index + 1)
    )


def test_zones_use_current_index_and_empty_events_have_no_bias() -> None:
    ray = Ray(Extremum(0, 2, "low"), Extremum(2, 6, "low"), Direction.UP, "outer")
    assert zones_and_bias([ray], 6, as_of_index=0).buy is None
    assert zones_and_bias([ray], 6, as_of_index=0).bias is None


def test_equal_time_events_choose_nearest_line() -> None:
    near = Ray(Extremum(0, 4, "low"), Extremum(2, 5, "low"), Direction.UP, "outer")
    far = Ray(Extremum(0, 0, "low"), Extremum(2, 1, "low"), Direction.UP, "inner")
    events = [
        # Both events have the same timestamp; the closest tested line wins.
        TrendEvent(EventType.BREAKOUT, far, 2, "down"),
        TrendEvent(EventType.BREAKOUT, near, 2, "up"),
    ]
    assert zones_and_bias([near, far], 5, 2, events).bias == "Buy"


def test_equal_time_and_distance_events_use_stable_ray_tie_break() -> None:
    earlier_b = Ray(Extremum(0, 4, "low"), Extremum(2, 4, "low"), Direction.UP, "outer")
    later_b = Ray(Extremum(1, 6, "high"), Extremum(3, 6, "high"), Direction.DOWN, "outer")
    earlier_event = TrendEvent(EventType.BREAKOUT, earlier_b, 3, "up")
    later_event = TrendEvent(EventType.BREAKOUT, later_b, 3, "down")

    first_order = zones_and_bias([earlier_b, later_b], 5, 3, [earlier_event, later_event])
    reversed_order = zones_and_bias([earlier_b, later_b], 5, 3, [later_event, earlier_event])

    assert first_order.bias == reversed_order.bias == "Sell"


def test_equal_level_rays_use_confirmation_metadata_independent_of_order() -> None:
    def pair(price: float, direction: Direction) -> tuple[Ray, Ray]:
        pivot_kind = "low" if direction == Direction.UP else "high"
        early = Ray(
            Extremum(0, price, pivot_kind, confirmation_index=1),
            Extremum(2, price, pivot_kind, confirmation_index=1),
            direction,
            "outer",
        )
        late = Ray(
            Extremum(0, price, pivot_kind, confirmation_index=2),
            Extremum(2, price, pivot_kind, confirmation_index=2),
            direction,
            "outer",
        )
        return early, late

    buy_early, buy_late = pair(4, Direction.UP)
    sell_early, sell_late = pair(6, Direction.DOWN)
    rays = [buy_early, buy_late, sell_early, sell_late]

    first_order = zones_and_bias(rays, 5, as_of_index=3)
    reversed_order = zones_and_bias(list(reversed(rays)), 5, as_of_index=3)

    assert first_order.buy is reversed_order.buy is buy_late
    assert first_order.sell is reversed_order.sell is sell_late


def test_stale_ray_is_removed_when_segment_extreme_must_be_broken_first() -> None:
    ray = Ray(Extremum(0, 5, "low"), Extremum(2, 7, "low"), Direction.UP, "outer")
    candles = [bar(0, 5, 8), bar(1, 6, 9), bar(2, 7, 10)]
    assert remove_stale_rays([ray], candles, current_price=4, as_of_index=2) == []
    assert remove_stale_rays([ray], candles, current_price=6, as_of_index=2) == [ray]
    future_ray = Ray(Extremum(2, 7, "low"), Extremum(3, 8, "low"), Direction.UP, "inner")
    assert remove_stale_rays(
        [ray, future_ray], candles + [bar(3, 0, 9)], current_price=6, as_of_index=2
    ) == [ray]


def test_future_extrema_and_candles_do_not_affect_rays_and_results_are_deterministic() -> None:
    candles = [bar(0, 2, 8), bar(1, 3, 9), bar(2, 4, 10)]
    extrema = [Extremum(0, 2, "low"), Extremum(2, 4, "low")]
    baseline = build_rays(candles, extrema, Direction.UP, as_of_index=2)
    with_future = build_rays(
        candles + [bar(3, 0, 20)],
        extrema + [Extremum(3, 0, "low")],
        Direction.UP,
        as_of_index=2,
    )
    repeated = build_rays(candles, extrema, Direction.UP, as_of_index=2)
    assert baseline == with_future == repeated


def test_timeframe_matching_contract_is_documented_in_trend_code() -> None:
    source = __import__("inspect").getsource(daily_adjust)
    assert "Anchor lookup is exact" in source
    assert "month IDs come from the matching daily candle" in source


def test_all_wick_envelope_ignores_late_confirmed_pivot_metadata() -> None:
    candles = [
        bar(i, lo, hi)
        for i, (lo, hi) in enumerate([(4, 10), (5, 9), (6, 8), (7.5, 8), (8, 8), (9, 11)])
    ]
    # The old pivot price is not a wick, so the all-wick envelope never anchors on it.
    old_late = Extremum(0, 1, "low", confirmation_index=5)
    assert build_rays(candles, [old_late], Direction.UP, 2) == []
    assert build_rays(candles, [old_late], Direction.UP, 4) == []
    rays = build_rays(candles, [old_late], Direction.UP, 5)
    assert rays
    assert (rays[0].a.index, rays[0].a.price) == (0, 4)
    assert (rays[0].b.index, rays[0].b.price, rays[0].b.confirmation_index) == (1, 5, 5)


def test_all_wick_envelope_keeps_trending_series_with_shallow_interior_lows() -> None:
    # The old confirmed-extrema hull (0,10)->(6,12) cut the wick at index 3.
    # The all-wick envelope must keep that low as a confirmed B instead of
    # discarding every ray on a normal trending series.
    candles = [
        bar(i, lo, hi)
        for i, (lo, hi) in enumerate(
            [(10, 11.5), (11, 12.5), (12, 13.5), (10.5, 13), (11.5, 14), (13, 15),
             (12, 14), (13, 15), (14, 16)]
        )
    ]
    machine = TrendAutomaton()
    for candle in candles:
        machine.update(candle)
    assert machine.direction == Direction.UP
    assert machine.move_start is not None and machine.move_start.index == 0
    rays = build_rays(
        candles,
        machine.extrema,
        machine.direction,
        len(candles) - 1,
        machine.move_start.index,
    )
    assert rays
    assert (rays[0].a.index, rays[0].a.price) == (0, 10)
    assert (rays[0].b.index, rays[0].b.price) == (3, 10.5)
    assert rays[0].b.confirmation_index == 5


def test_move_start_keeps_original_a_across_same_direction_pullback() -> None:
    # The trend never flips DOWN; the later confirmed higher low is a pullback,
    # so A stays at the start of the move and the external support ray survives.
    values = [
        (10, 11.5), (11, 12.5), (12, 13.5), (10.5, 13), (11.5, 14),
        (13, 15), (12, 14), (13, 15), (14, 16),
    ]
    candles = [bar(i, low, high) for i, (low, high) in enumerate(values)]
    machine = TrendAutomaton()
    for candle in candles:
        machine.update(candle)
    assert machine.direction == Direction.UP
    assert machine.move_start is not None
    assert (machine.move_start.index, machine.move_start.price) == (0, 10)
    rays = build_rays(
        candles, machine.extrema, machine.direction, len(candles) - 1,
        machine.move_start.index,
    )
    assert [(ray.a.index, ray.b.index) for ray in rays] == [(0, 3), (3, 6)]
    assert rays[0].b.confirmation_index == 5


def test_move_start_resets_after_confirmed_direction_flip() -> None:
    # The deep pullback confirms DOWN, then the reclaim confirms UP. The new
    # move starts at the reversal low, so the old A-to-B ray must not reappear.
    values = [
        (5, 20), (15.5, 27), (16.5, 28), (17.5, 36), (16.5, 29),
        (15.5, 27), (14, 26), (17.5, 30), (18.5, 31),
    ]
    candles = [bar(i, low, high) for i, (low, high) in enumerate(values)]
    machine = TrendAutomaton()
    for candle in candles:
        machine.update(candle)
    assert machine.direction == Direction.UP
    assert machine.move_start is not None
    assert machine.move_start.confirmed
    assert (machine.move_start.index, machine.move_start.price) == (6, 14)
    assert build_rays(
        candles, machine.extrema, machine.direction, len(candles) - 1,
        machine.move_start.index,
    ) == []


def test_move_start_uses_deeper_prior_low_extension() -> None:
    # The down move's last low (index 7, 6.0) is deeper than the up pair's
    # first low. It is the new move's A even though the automaton kept it as
    # an unconfirmed extension; using the pair low would skip the real wick.
    values = [
        (12, 15), (14, 15.5), (12, 14), (10.5, 13.5), (8.5, 9.5), (7, 10),
        (9, 11), (6, 9), (7.5, 8.5), (8, 10), (10, 12), (11, 13),
    ]
    candles = [bar(i, low, high) for i, (low, high) in enumerate(values)]
    machine = TrendAutomaton()
    for candle in candles:
        machine.update(candle)
    assert machine.direction == Direction.UP
    assert machine.move_start is not None
    assert (machine.move_start.index, machine.move_start.price) == (7, 6)
    assert any(
        point.kind == "low" and point.index == 7 and not point.confirmed
        for point in machine.extrema
    )


def test_move_start_ignores_unconfirmed_low_left_in_extrema() -> None:
    # The down move leaves an unconfirmed low at index 5. The reclaim confirms
    # the low at index 7; the old fallback kept the unconfirmed extremum as A.
    values = [
        (12, 15), (14, 14.5), (12, 14), (10.5, 13.5), (8.5, 9.5), (7, 10),
        (9, 11), (7, 9), (7.5, 8.5), (7, 8), (8, 11), (10, 11),
    ]
    candles = [bar(i, low, high) for i, (low, high) in enumerate(values)]
    machine = TrendAutomaton()
    for candle in candles:
        machine.update(candle)
    assert machine.direction == Direction.UP
    assert machine.move_start is not None
    assert machine.move_start.confirmed
    assert (machine.move_start.index, machine.move_start.price) == (7, 7)
    assert any(
        point.kind == "low" and point.index == 5 and not point.confirmed
        for point in machine.extrema
    )


def test_collinear_wick_extension_keeps_confirmed_b_ray() -> None:
    # Later wicks continue the same support line; the earliest collinear point
    # remains the confirmed B rather than being replaced by the unconfirmed
    # last candle.
    candles = [bar(i, 5 + 2 * i, 10 if i < 3 else 12) for i in range(4)]
    rays = build_rays(candles, [], Direction.UP, 3)
    assert len(rays) == 1
    assert (rays[0].a.index, rays[0].a.price) == (0, 5)
    assert (rays[0].b.index, rays[0].b.price) == (1, 7)
    assert rays[0].b.confirmation_index == 3


def test_future_daily_events_and_bias_inputs_are_ignored() -> None:
    ray = Ray(Extremum(0, 3, "low"), Extremum(2, 5, "low"), Direction.UP, "outer")
    daily = [bar(0, 3, 8, month=1), bar(1, 4, 8, month=1), bar(2, 5, 9, month=2)]
    expected = daily_adjust([ray], daily, 2)
    assert daily_adjust([ray], daily + [bar(3, 0, 30, month=3)], 2) == expected
    assert ITEventTracker().update([ray], bar(3, 0, 10), "1D", as_of_index=2) == []
    future_event = TrendEvent(EventType.BREAKOUT, ray, 3, "up")
    baseline = zones_and_bias([ray], 6, 2)
    assert zones_and_bias([ray], 6, 2, [future_event]) == baseline
    future_ray = Ray(Extremum(2, 5, "low"), Extremum(3, 100, "low"), Direction.UP, "inner")
    assert zones_and_bias([ray, future_ray], 6, 2) == baseline
    assert ITEventTracker().update([future_ray], bar(2, 5, 8), "1D", as_of_index=2) == []


def test_rays_confirmed_after_as_of_are_excluded_from_time_aware_apis() -> None:
    late = Ray(
        Extremum(0, 3, "low"),
        Extremum(2, 5, "low", confirmation_index=3),
        Direction.UP,
        "outer",
    )
    candles = [bar(i, 3 + i, 8 + i, month=1) for i in range(3)]
    assert daily_adjust([late], candles, 2) == []
    assert remove_stale_rays([late], candles, current_price=6, as_of_index=2) == []
    assert ITEventTracker().update([late], bar(2, 4, 7), "1D", as_of_index=2) == []
    assert zones_and_bias([late], 6, 2).buy is None


def test_event_tracker_uses_candle_index_as_confirmation_cutoff() -> None:
    late = Ray(
        Extremum(0, 3, "low"),
        Extremum(2, 5, "low", confirmation_index=4),
        Direction.UP,
        "outer",
    )
    candle = bar(3, 4, 7, close=6)
    tracker = ITEventTracker()

    assert tracker.update([late], candle, "1D", as_of_index=5) == []
    assert tracker.pending == {}
    assert tracker.last_sides == {}


def test_event_tracker_accepts_ray_confirmed_by_candle_index() -> None:
    visible = Ray(
        Extremum(0, 3, "low"),
        Extremum(2, 5, "low", confirmation_index=3),
        Direction.UP,
        "outer",
    )

    events = ITEventTracker().update([visible], bar(3, 4, 7, close=6), "1D", as_of_index=5)

    assert len(events) == 1
    assert events[0].ray == visible
    assert events[0].type == EventType.REJECTION
