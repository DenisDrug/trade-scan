from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import app.strategies.fibdiv.orchestrator as orchestrator
from app.backtest.engine import BacktestConfig, evaluate_bar
from app.strategies.contracts import StrategySignal
from app.strategies.fibdiv.abcd import ABCDGrid
from app.strategies.fibdiv.orchestrator import (
    FibDivReplayCache,
    _closed_countertrend_cross,
    _confirmed_impulse_pair,
    _countertrend_ray,
    _map_ray,
    analyze,
    candle_index,
    closed_candles,
    month_index,
    no_trade,
    serialize_signal,
)
from app.strategies.fibdiv.trend import Candle, Direction, Extremum
from app.strategies.fibdiv.trendlines import Ray, build_rays, daily_adjust
from app.strategies.fibdiv.zones import EventType, ITEventTracker, TrendZones, zones_and_bias


def row(timestamp: datetime) -> dict[str, object]:
    return {"timestamp": timestamp, "open": 10, "high": 12, "low": 9, "close": 11, "volume": 1}


def aggregate_weekly(daily_rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Aggregate Monday-based daily OHLCV bars without losing any information."""
    weeks: dict[datetime, list[dict[str, object]]] = {}
    for daily_row in daily_rows:
        timestamp = daily_row["timestamp"]
        assert isinstance(timestamp, datetime)
        monday = (timestamp - timedelta(days=timestamp.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        weeks.setdefault(monday, []).append(daily_row)
    return [
        {
            "timestamp": monday,
            "open": bars[0]["open"],
            "high": max(bar["high"] for bar in bars),
            "low": min(bar["low"] for bar in bars),
            "close": bars[-1]["close"],
            "volume": sum(bar["volume"] for bar in bars),
        }
        for monday, bars in sorted(weeks.items())
    ]


def aggregate_hourly(hourly_rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Aggregate UTC hourly OHLCV bars into exact daily bars."""
    days: dict[datetime, list[dict[str, object]]] = {}
    for hourly_row in hourly_rows:
        timestamp = hourly_row["timestamp"]
        assert isinstance(timestamp, datetime)
        day = timestamp.replace(hour=0, minute=0, second=0, microsecond=0)
        days.setdefault(day, []).append(hourly_row)
    return [
        {
            "timestamp": day,
            "open": bars[0]["open"],
            "high": max(bar["high"] for bar in bars),
            "low": min(bar["low"] for bar in bars),
            "close": bars[-1]["close"],
            "volume": sum(bar["volume"] for bar in bars),
        }
        for day, bars in sorted(days.items())
    ]


def test_timestamp_indices_and_month_ids_are_stable() -> None:
    timestamp = datetime(2024, 2, 1, tzinfo=UTC)
    assert candle_index(timestamp) == 1706745600000
    assert month_index(timestamp) == 2024 * 12 + 1
    assert month_index(datetime(2025, 1, 1, tzinfo=UTC)) == 2025 * 12


def test_closed_candle_cutoff_excludes_current_bar() -> None:
    now = datetime(2024, 2, 1, 1, 30, tzinfo=UTC)
    bars = [row(datetime(2024, 2, 1, 0, tzinfo=UTC)), row(datetime(2024, 2, 1, 1, tzinfo=UTC))]
    assert closed_candles(bars, "1h", now) == bars[:1]
    assert closed_candles(bars, "1M", now) == []


def test_daily_and_weekly_cutoff_uses_local_bar_boundaries() -> None:
    now = datetime(2024, 2, 7, 12, tzinfo=UTC)
    daily = [row(datetime(2024, 2, 6, tzinfo=UTC)), row(datetime(2024, 2, 7, tzinfo=UTC))]
    weekly = [row(datetime(2024, 1, 29, tzinfo=UTC)), row(datetime(2024, 2, 5, tzinfo=UTC))]
    assert closed_candles(daily, "1D", now) == daily[:1]
    # The Jan 29 weekly candle closes at the following Monday boundary (Feb 5).
    assert closed_candles(weekly, "1W", now) == weekly[:1]


def test_weekly_and_monthly_cutoff_use_full_close_time() -> None:
    weekly = [row(datetime(2024, 1, 29, tzinfo=UTC))]
    assert closed_candles(weekly, "1W", datetime(2024, 2, 4, 23, 59, tzinfo=UTC)) == []
    assert closed_candles(weekly, "1W", datetime(2024, 2, 5, tzinfo=UTC)) == weekly
    monthly = [row(datetime(2024, 1, 1, tzinfo=UTC))]
    assert closed_candles(monthly, "1M", datetime(2024, 1, 31, 23, 59, tzinfo=UTC)) == []
    assert closed_candles(monthly, "1M", datetime(2024, 2, 1, tzinfo=UTC)) == monthly


def test_refusals_return_stable_no_trade_shape() -> None:
    assert (
        analyze(symbol="BTC/USDT", timeframe="30m", candles={}, deposit=1000, risk_pct=0.01)[
            "reason"
        ]
        == "worker_timeframe_below_1h"
    )
    assert (
        analyze(symbol="BTC/USDT", timeframe="1h", candles={}, deposit=None, risk_pct=0.01)[
            "reason"
        ]
        == "deposit_required"
    )
    result = no_trade("trigger_missing", timeframe="1h")
    assert result["status"] == "no_trade" and result["trade"] is None
    assert result["signal"]["direction"] == "none"


def test_trade_serialization_preserves_open_json_signal_and_risk() -> None:
    signal = StrategySignal(
        "fibdiv",
        "long",
        100,
        90,
        [130],
        confidence=1,
        reasons=["countertrend breakout"],
        timeframe="1h",
        metadata={"grid_a": 80},
    )
    result = serialize_signal(signal, {"rr": 3.0, "position_size": 1.0})
    assert result["status"] == "trade"
    assert result["trade"]["metadata"] == {"grid_a": 80}
    assert result["risk"]["rr"] == 3.0


def test_ray_preserves_pivot_and_waits_for_confirmation_close() -> None:
    source = [row(datetime(2024, 1, i, tzinfo=UTC)) for i in range(1, 5)]
    target = [
        dict(row(datetime(2024, 1, i, tzinfo=UTC)), low=10 if i == 1 else 12) for i in range(1, 5)
    ]
    ray = Ray(
        Extremum(0, 10, "low", True, 2), Extremum(1, 12, "low", True, 3), Direction.UP, "outer"
    )
    mapped = _map_ray(ray, source, target[:2])
    assert mapped is None
    mapped = _map_ray(ray, source, target)
    assert mapped is not None
    assert (mapped.a.index, mapped.b.index) == (0, 1)
    assert (mapped.a.confirmation_index, mapped.b.confirmation_index) == (2, 3)
    assert mapped.a.index < mapped.a.confirmation_index


def test_ray_mapping_waits_for_weekly_and_monthly_confirmation_close() -> None:
    weekly = [row(datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=7 * i)) for i in range(3)]
    daily = [
        dict(
            row(datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i)),
            low=10 if i < 7 else 12 if i < 14 else 9,
        )
        for i in range(60)
    ]
    ray = Ray(
        Extremum(0, 10, "low", True, 0), Extremum(1, 12, "low", True, 1), Direction.UP, "outer"
    )
    # Jan 14 daily closes exactly Jan 15, so that candle exposes confirmation.
    assert _map_ray(ray, weekly, daily[:13], "1W", "1D") is None
    mapped_weekly = _map_ray(ray, weekly, daily[:14], "1W", "1D")
    assert mapped_weekly is not None
    assert mapped_weekly.b.index == 7
    assert mapped_weekly.b.confirmation_index == 13

    monthly = [row(datetime(2024, 1, 1, tzinfo=UTC)), row(datetime(2024, 2, 1, tzinfo=UTC))]
    monthly_ray = Ray(
        Extremum(0, 10, "low", True, 0), Extremum(1, 12, "low", True, 1), Direction.UP, "outer"
    )
    assert _map_ray(monthly_ray, monthly, daily[:59], "1M", "1D") is None
    # Daily rows through Feb 29 contain the Feb 1 monthly close at Mar 1.
    daily_through_february = [
        dict(
            row(datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i)),
            low=10 if i < 31 else 12 if i < 60 else 9,
        )
        for i in range(60)
    ]
    mapped_monthly = _map_ray(monthly_ray, monthly, daily_through_february, "1M", "1D")
    assert mapped_monthly is not None and mapped_monthly.b.index == 31
    assert mapped_monthly.b.confirmation_index == 59


def test_weekly_fallback_long_pipeline_with_exact_ohlcv_aggregation() -> None:
    """Trace one unmocked long path using exactly aggregated HTF bars."""
    direction = Direction.UP
    # A steady weekly uptrend: wick lows sit on the A->B support line and the
    # support ray stays visible while weekly bars extend it. The daily tape
    # rejects A at day 28, breaks down through the ray in week 5 (without
    # undercutting A), then reclaims and confirms the ray by day 43.
    start = datetime(2024, 1, 1, tzinfo=UTC)
    daily_rows = []
    for week in range(15):
        week_low, week_high = 10 + week, 12 + week
        for offset in range(7):
            day = week * 7 + offset
            line = 10 + day / 7
            if week == 5:
                low = 15.0
                high = 18.0
                open_, close_ = (
                    (15.0, 15.1) if offset == 0
                    else (15.1, 15.05) if offset == 1
                    else (15.05, 15.0) if offset == 2
                    else (15.0, 15.2)
                )
            elif week == 6 and offset == 0:
                low, high, open_, close_ = 16.0, 18.5, 16.0, 16.5
            elif week == 6 and offset == 1:
                low, high, open_, close_ = 16.1, 18.5, 16.5, 16.6
            else:
                low = week_low if offset == 0 else max(week_low, line + 0.05)
                high = week_high
                open_ = low
                close_ = max(low + 0.4, line + 0.4)
            daily_rows.append(dict(
                timestamp=start + timedelta(days=day), open=open_, high=high,
                low=low, close=close_, volume=1,
            ))
    weekly_rows = aggregate_weekly(daily_rows)
    assert len(weekly_rows) == 15
    assert weekly_rows == aggregate_weekly(daily_rows)
    for weekly_row in weekly_rows:
        start = weekly_row["timestamp"]
        assert isinstance(start, datetime)
        constituent = [r for r in daily_rows if start <= r["timestamp"] < start + timedelta(days=7)]
        assert weekly_row["open"] == constituent[0]["open"]
        assert weekly_row["high"] == max(r["high"] for r in constituent)
        assert weekly_row["low"] == min(r["low"] for r in constituent)
        assert weekly_row["close"] == constituent[-1]["close"]
        assert weekly_row["volume"] == sum(r["volume"] for r in constituent)
    weekly = [orchestrator.candle_from_record(r, i) for i, r in enumerate(weekly_rows)]
    daily = [orchestrator.candle_from_record(row, i) for i, row in enumerate(daily_rows)]
    tracker = ITEventTracker()
    all_events = []
    previous_key = None
    causal_ray = None
    for day, candle in enumerate(daily):
        daily_close = orchestrator._close_time(daily_rows[day]["timestamp"], "1D")
        visible = [i for i, row in enumerate(weekly_rows)
                   if orchestrator._close_time(row["timestamp"], "1W") <= daily_close]
        if not visible:
            continue
        cutoff = visible[-1]
        replay = orchestrator.TrendAutomaton()
        for source_bar in weekly[:cutoff + 1]:
            replay.update(source_bar)
        if replay.direction is None:
            continue
        candidates = build_rays(
            weekly[: cutoff + 1],
            replay.extrema,
            replay.direction,
            cutoff,
            replay.move_start.index if replay.move_start is not None else None,
        )
        mapped = [ray for source in candidates
                  if (ray := _map_ray(source, weekly_rows, daily_rows[:day + 1], "1W", "1D"))]
        adjusted = daily_adjust(mapped, daily[:day + 1], candle.index)
        if adjusted:
            causal_ray = adjusted[0]
            key = (causal_ray.a.index, causal_ray.b.index)
            if previous_key is not None:
                assert key == previous_key
            previous_key = key
            all_events.extend(tracker.update(adjusted, candle, "1D", candle.index))
    assert causal_ray is not None
    assert previous_key == (causal_ray.a.index, causal_ray.b.index) == (0, 7)
    confirmed = [event for event in all_events
                 if event.type == EventType.BREAKOUT_CONFIRMED]
    assert any(event.direction == "up" for event in confirmed), (
        direction,
        causal_ray,
        [(e.type, e.index, e.direction) for e in all_events],
    )
    expected = "Buy" if direction == Direction.UP else "Sell"
    zones = zones_and_bias([causal_ray], daily[-1].close, daily[-1].index, all_events)
    assert zones.bias == expected and zones.bias_confirmed

    result = analyze(
        symbol="BTC/USDT",
        timeframe="1D",
        candles={"1D": daily_rows, "1W": weekly_rows},
        deposit=1000,
        risk_pct=0.01,
        now=start + timedelta(days=len(daily_rows) + 1),
    )
    # The weekly fallback resolves the Buy bias; the working-timeframe
    # correction has no qualifying countertrend breakout in this tape.
    assert result["reason"] == "countertrend_ray_breakout_unavailable", result
    assert result["signal"]["metadata"]["bias"] == "Buy"


def test_deep_break_below_global_low_clears_old_ray_state() -> None:
    """A crash below the current A must reset the HTF hull instead of reusing old rays."""
    start = datetime(2024, 1, 1, tzinfo=UTC)
    values = [
        (5, 8), (6, 9), (7, 10), (6, 11), (7, 10),
        (6, 9), (4, 8), (6, 9), (7, 10), (8, 11),
    ]
    daily_rows = []
    for day in range(100):
        low, high = values[min(day // 7, len(values) - 1)]
        daily_rows.append(dict(
            timestamp=start + timedelta(days=day), open=low, high=high, low=low,
            close=(low + high) / 2, volume=1,
        ))
    daily_rows[63].update(open=0.5, high=1, low=0, close=0.5)
    daily_rows[64].update(open=1, high=8, low=0, close=7)
    daily_rows[65].update(open=7, high=9, low=6, close=8)
    weekly_rows = aggregate_weekly(daily_rows)
    result = analyze(
        symbol="BTC/USDT",
        timeframe="1D",
        candles={"1D": daily_rows, "1W": weekly_rows},
        deposit=1000,
        risk_pct=0.01,
        now=start + timedelta(days=101),
    )
    assert result["reason"] == "ray_unavailable", result
    assert result["signal"]["metadata"]["trend_direction"] == "UP"
    assert result["signal"]["metadata"]["closed_candles"]["1W"] == 14


def test_stage_three_candidate_geometry_is_valid_and_has_rr_above_three() -> None:
    """Lock the read-only candidate's grid math independently of HTF discovery."""
    grid = ABCDGrid("long", 14, 30)
    c_bar = Candle(index=40, open=20, high=21, low=18, close=19)
    point = grid.update_c(c_bar, [c_bar], aggressive=True)
    assert point is not None
    assert point.price == 18
    assert point.depth == 0.75
    assert grid.state.value == "active"
    assert grid.price_at(1) == 14
    assert grid.target() == 34.32
    entry = 19
    stop = grid.price_at(1)
    rr = (grid.target() - entry) / (entry - stop)  # type: ignore[operator]
    assert rr >= 3


_HOURLY_WEEKLY_SHAPE = [
    (5, 20), (15, 27), (16, 28), (17, 36), (16, 29),
    (15, 27), (14, 26), (16, 30), (18, 31), (19, 32), (19, 32),
]


def _hourly_candidate_rows() -> tuple[list[dict[str, object]], list[dict[str, object]], datetime]:
    weekly_shape = _HOURLY_WEEKLY_SHAPE
    desired_daily: list[dict[str, object]] = []
    start = datetime(2024, 1, 1, tzinfo=UTC)
    for day in range(len(weekly_shape) * 7):
        week = day // 7
        low, high = weekly_shape[week]
        ts = start + timedelta(days=day)
        daily_low = max(low + 0.5, 5 + 9 * day / 42) if day <= 42 else low + (
            1.5 if 49 <= day < 56 else 0.5
        )
        desired_daily.append({
            "timestamp": ts, "open": daily_low + 0.5, "high": high,
            "low": daily_low, "close": high - 1, "volume": 1,
        })
    # The lower ray geometry reaches 18.5 at day 63, where the candle rejects it.
    desired_daily[0].update(open=5.5, low=5)
    desired_daily[42].update(open=14.5, low=14)
    desired_daily[49].update(high=30)
    desired_daily[63].update(open=19, high=22, low=18.5, close=20)

    hourly_rows: list[dict[str, object]] = []
    for daily_row in desired_daily:
        timestamp = daily_row["timestamp"]
        assert isinstance(timestamp, datetime)
        close = daily_row["close"]
        for hour in range(24):
            hourly_rows.append({
                "timestamp": timestamp + timedelta(hours=hour),
                "open": daily_row["open"] if hour == 0 else close,
                "high": daily_row["high"] if hour == 0 else close,
                "low": daily_row["low"] if hour == 0 else close,
                "close": close,
                "volume": 1 if hour == 0 else 0,
            })
    # Keep the first post-impulse working candle below the final trend close;
    # choose_b then retains the last trend high (30) for B.
    first_correction_index = 7 * 7 * 24 + 1
    hourly_rows[first_correction_index]["open"] = 28.5
    # Replace the flat post-impulse tape with a deterministic, closed hourly
    # correction. These bars make local lows/highs, followed by descending
    # resistance pivots; daily and weekly bars below are still derived from it.
    correction = [
        (29.5, 30.0, 28.3, 28.4), (28.4, 28.6, 28.1, 28.2),
        (28.2, 28.4, 27.9, 28.0), (28.0, 28.2, 27.7, 27.8),
        (27.8, 28.0, 27.5, 27.6), (27.6, 27.8, 27.3, 27.4),
        (27.4, 27.6, 27.1, 27.2), (27.2, 27.4, 26.9, 27.0),
        (27.0, 27.2, 26.7, 26.8), (26.8, 27.0, 26.5, 26.6),
        (26.6, 26.8, 26.3, 26.4), (26.4, 26.6, 26.1, 26.2),
        (26.2, 26.4, 25.9, 26.0), (26.0, 26.2, 25.7, 25.8),
        (25.8, 26.0, 25.5, 25.6), (25.6, 25.8, 25.3, 25.4),
        (25.4, 25.6, 25.1, 25.2), (25.2, 25.4, 24.9, 25.0),
        (25.0, 25.2, 24.7, 24.8), (24.8, 25.0, 24.5, 24.6),
        (24.6, 24.8, 24.3, 24.4), (24.4, 24.6, 24.1, 24.2),
        (24.2, 24.4, 23.9, 24.0), (24.0, 24.2, 23.7, 23.8),
    ]
    # Continue the gentle retracement, then form confirmed lower resistance
    # pivots and a closed reclaim below 19 with sub-half-point ATR.
    correction += [
        (23.8, 24.0, 23.5, 23.6), (23.6, 23.8, 23.3, 23.4),
        (23.4, 23.6, 23.1, 23.2), (23.2, 23.4, 22.9, 23.0),
        (23.0, 23.2, 22.7, 22.8), (22.8, 23.0, 22.5, 22.6),
        (22.6, 22.8, 22.3, 22.4), (22.4, 22.6, 22.1, 22.2),
        (22.2, 22.4, 21.9, 22.0), (22.0, 22.2, 21.7, 21.8),
        (21.8, 22.0, 21.5, 21.6), (21.6, 21.8, 21.3, 21.4),
        (21.4, 21.6, 21.1, 21.2), (21.2, 21.4, 20.9, 21.0),
        (21.0, 21.2, 20.7, 20.8), (20.8, 21.0, 20.5, 20.6),
        (20.6, 20.8, 20.3, 20.4), (20.4, 20.6, 20.1, 20.2),
        (20.2, 20.4, 19.9, 20.0), (20.0, 20.2, 19.7, 19.8),
        (19.8, 20.0, 19.5, 19.6), (19.6, 19.8, 19.3, 19.4),
            (19.4, 19.6, 19.1, 19.2), (19.2, 19.4, 18.5, 18.8),
    ]
    correction += [
        (18.8, 19.4, 18.7, 19.3), (19.3, 20.0, 19.2, 19.8),
        (19.8, 19.9, 19.1, 19.2), (19.2, 19.3, 18.9, 19.0),
        (19.0, 19.2, 18.8, 18.9), (18.9, 19.6, 18.8, 19.4),
        (19.4, 19.5, 19.1, 19.2), (19.2, 19.3, 18.7, 18.8),
        (18.8, 18.9, 18.6, 18.7), (18.7, 19.1, 18.6, 19.0),
    ]
    for offset, (open_, high, low, close_) in enumerate(correction):
        index = first_correction_index + offset
        timestamp = start + timedelta(hours=index)
        hourly_rows[index] = {
            "timestamp": timestamp, "open": open_, "high": high, "low": low,
            "close": close_, "volume": 1,
        }
    # The daily bias becomes available at the close of day 63 (index 1536).
    # From that point form a fresh pair of descending confirmed H1 highs, then
    # cross the ray on a closed candle near 19. Keep the rest of day 64 at 19
    # so its daily close stays above the rising IT ray.
    post_bias = [
        (19.0, 19.1, 18.6, 18.8),  # first segment low
        (18.8, 20.0, 18.7, 19.4),  # first high
        (19.4, 19.4, 19.1, 19.2),
        (19.0, 19.0, 18.9, 19.0),
        (19.0, 19.1, 18.7, 18.8),
        (18.8, 19.0, 18.5, 18.6),  # confirms first high/low
        (18.6, 18.85, 18.5, 18.8),  # lower high candidate
        (18.3, 19.2, 18.3, 18.3),
        (19.0, 19.1, 18.6, 18.8),
        (18.8, 19.0, 18.4, 18.6),
        (18.3, 19.25, 18.3, 18.3),  # confirms lower high and crosses its ray
        (19.2, 19.25, 18.9, 19.0),
        (19.0, 19.15, 18.8, 19.0),
        (19.0, 19.2, 18.9, 19.05),  # closed upward ray cross
    ]
    post_bias_start = 64 * 24
    for offset, (open_, high, low, close_) in enumerate(post_bias):
        index = post_bias_start + offset
        hourly_rows[index] = {
            "timestamp": start + timedelta(hours=index), "open": max(open_, 18.8),
            "high": max(high, 18.8), "low": max(low, 18.8),
            "close": max(close_, 18.8), "volume": 1,
        }
    for index in range(post_bias_start + len(post_bias), post_bias_start + 24):
        hourly_rows[index].update(open=19.0, high=19.1, low=18.9, close=19.0)
    desired_daily[64].update(open=19.0, high=19.5, low=18.8, close=19.0)
    # Keep later daily candles flat and above the IT ray. This allows the
    # day 63 rejection to remain the latest bias event without adding a
    # second hourly trigger pattern later in the fixture.
    for day in range(65, len(desired_daily)):
        level = 5 + 9 * day / 42 + 0.2
        for hour in range(day * 24, (day + 1) * 24):
            hourly_rows[hour].update(open=level, high=level, low=level, close=level)
    return hourly_rows, desired_daily, start


def test_hourly_candidate_without_confirmed_move_b_returns_ray_unavailable() -> None:
    """A confirmed DOWN/UP flip starts a new move whose B is not confirmed yet."""
    hourly_rows, desired_daily, start = _hourly_candidate_rows()
    daily_rows = aggregate_hourly(hourly_rows)
    assert len(daily_rows) == len(desired_daily)
    for day, daily_bar in enumerate(daily_rows):
        constituent = hourly_rows[day * 24 : (day + 1) * 24]
        assert daily_bar["timestamp"] == constituent[0]["timestamp"].replace(hour=0)
        assert daily_bar["open"] == constituent[0]["open"]
        assert daily_bar["high"] == max(bar["high"] for bar in constituent)
        assert daily_bar["low"] == min(bar["low"] for bar in constituent)
        assert daily_bar["close"] == constituent[-1]["close"]
        assert daily_bar["volume"] == sum(bar["volume"] for bar in constituent)
    weekly_rows = aggregate_weekly(daily_rows)
    assert len(weekly_rows) == 11
    assert weekly_rows[0]["low"] == 5
    assert weekly_rows[6]["low"] == 14
    assert weekly_rows[7]["high"] == 30
    assert daily_rows[63]["low"] == 18.5

    weekly_candles = [
        orchestrator.candle_from_record(bar, i) for i, bar in enumerate(weekly_rows)
    ]
    machine = orchestrator.TrendAutomaton()
    for bar in weekly_candles:
        machine.update(bar)
    assert machine.direction == Direction.UP
    assert machine.move_start is not None
    assert (machine.move_start.index, machine.move_start.price) == (6, 14)
    # The old external ray anchored at the previous move's low (0, 5) is stale:
    # the move that starts at (6, 14) has no confirmed B yet.
    assert build_rays(
        weekly_candles,
        machine.extrema,
        machine.direction,
        len(weekly_candles) - 1,
        machine.move_start.index,
    ) == []

    result = analyze(
        symbol="BTC/USDT",
        timeframe="1H",
        candles={"1H": hourly_rows, "1D": daily_rows, "1W": weekly_rows},
        deposit=1000,
        risk_pct=0.01,
        now=start + timedelta(days=len(daily_rows) + 1),
    )
    assert result["status"] == "no_trade"
    assert result["reason"] == "ray_unavailable"
    assert result["signal"]["metadata"]["trend_timeframe"] == "1W"
    assert result["signal"]["metadata"]["trend_direction"] == "UP"
    assert result["signal"]["metadata"]["closed_candles"]["1W"] == 11


def _mirror_hourly_rows(rows: list[dict[str, object]], pivot: float) -> list[dict[str, object]]:
    """Reflect OHLC around a pivot price; highs and lows swap, so a long path becomes a short."""
    return [
        {
            "timestamp": row["timestamp"],
            "open": pivot - float(row["open"]),
            "high": pivot - float(row["low"]),
            "low": pivot - float(row["high"]),
            "close": pivot - float(row["close"]),
            "volume": row["volume"],
        }
        for row in rows
    ]


def _hourly_candles(hourly: list[dict[str, object]]) -> dict[str, list[dict[str, object]]]:
    daily = aggregate_hourly(hourly)
    return {"1H": hourly, "1D": daily, "1W": aggregate_weekly(daily)}


def test_replay_cache_matches_fresh_run_on_growing_frames() -> None:
    hourly, _, _ = _hourly_candidate_rows()
    frames = _hourly_candles(hourly)
    config = BacktestConfig(
        symbol="BTC/USDT", timeframe="1H", strategy="fibdiv", deposit=1000
    )
    cache = FibDivReplayCache()
    indices = list(range(config.warmup_bars, len(hourly), 17)) + [len(hourly) - 1]
    for index in indices:
        cached = evaluate_bar(config, frames, index, cache)
        fresh = evaluate_bar(config, frames, index)
        assert cached == fresh, index
    assert cache.symbol == "BTC/USDT" and cache.timeframe == "1H"


def test_mirrored_hourly_candidate_waits_for_confirmed_move_b() -> None:
    """Mirroring the fixture flips the trend but not the missing-B gate."""
    hourly, _, start = _hourly_candidate_rows()
    now = start + timedelta(days=len(hourly) // 24 + 1)
    pivot = 40.0
    long_result = analyze(
        symbol="BTC/USDT",
        timeframe="1H",
        candles=_hourly_candles(hourly),
        deposit=1000,
        risk_pct=0.01,
        now=now,
    )
    short_result = analyze(
        symbol="BTC/USDT",
        timeframe="1H",
        candles=_hourly_candles(_mirror_hourly_rows(hourly, pivot)),
        deposit=1000,
        risk_pct=0.01,
        now=now,
    )
    assert long_result["reason"] == "ray_unavailable"
    assert short_result["reason"] == "ray_unavailable"
    assert long_result["signal"]["metadata"]["trend_direction"] == "UP"
    assert short_result["signal"]["metadata"]["trend_direction"] == "DOWN"


def test_confirmed_impulse_pair_survives_unconfirmed_extension() -> None:
    sequences = {
        Direction.UP: [(5, 8), (6, 9), (7, 10), (6, 11), (7, 10), (6, 9),
                       (4, 8), (6, 9), (7, 10), (8, 11)],
        Direction.DOWN: [(17, 20), (16, 19), (15, 18), (14, 19), (15, 18), (16, 19),
                         (17, 21), (16, 19), (15, 18), (14, 17)],
    }
    for direction, values in sequences.items():
        state = orchestrator.TrendAutomaton()
        saved_pair = None
        for index, (low, high) in enumerate(values):
            state.update(Candle(index, low, high, low, high))
            if state.direction is not None:
                pair = _confirmed_impulse_pair(state.extrema, direction, index)
                if pair is not None:
                    saved_pair = pair
        assert state.direction == direction
        assert saved_pair is not None
        a, b = saved_pair
        assert (a.index, b.index) == (6, 7)
        assert (a.confirmation_index, b.confirmation_index) == (8, 8)
        assert state.extrema[-1].index == 9 and not state.extrema[-1].confirmed


def test_confirmed_correction_extremes_make_directional_cross_triggers() -> None:
    long_ray = _countertrend_ray(
        [
            Extremum(0, 15, "high", True, 1),
            Extremum(2, 13, "high", True, 3),
            Extremum(4, 14, "high", True, 4),
        ],
        "long",
        3,
    )
    assert long_ray is not None and long_ray.direction == Direction.DOWN
    assert long_ray.a.price == 15 and long_ray.b.price == 13
    assert (
        _countertrend_ray(
            [Extremum(0, 10, "high", True, 9), Extremum(2, 11, "high", True, 2)], "long", 3
        )
        is None
    )
    assert _closed_countertrend_cross(
        long_ray, Candle(3, 10, 12, 9, 10), Candle(4, 10, 15, 10, 14), "long"
    )
    assert not _closed_countertrend_cross(
        long_ray, Candle(3, 10, 12, 9, 10), Candle(4, 10, 15, 9, 11), "long"
    )

    short_ray = _countertrend_ray(
        [
            Extremum(0, 5, "low", True, 1),
            Extremum(2, 7, "low", True, 3),
            Extremum(4, 6, "low", True, 4),
        ],
        "short",
        3,
    )
    assert short_ray is not None and short_ray.direction == Direction.UP
    assert short_ray.a.price == 5 and short_ray.b.price == 7
    assert _closed_countertrend_cross(
        short_ray, Candle(3, 10, 11, 9, 10), Candle(4, 10, 11, 5, 6), "short"
    )


def test_public_analyze_accepts_long_and_short_and_ignores_open_trigger() -> None:
    now = datetime(2024, 2, 1, 12, tzinfo=UTC)
    dummy_ray = Ray(
        Extremum(0, 90, "low", True, 0), Extremum(1, 91, "low", True, 1), Direction.UP, "outer"
    )

    class FixedTrend:
        def __init__(self) -> None:
            self.direction = None
            self.extrema = []
            self.move_start = None

        def update(self, _bar):
            self.direction = Direction.UP if side == "long" else Direction.DOWN
            self.extrema = (
                [Extremum(0, 95, "low", True, 0), Extremum(1, 120, "high", True, 1)]
                if side == "long"
                else [Extremum(0, 100, "high", True, 0), Extremum(1, 80, "low", True, 1)]
            )
            self.move_start = self.extrema[0]

    for side in ("long", "short"):
        timestamps = [datetime(2024, 1, 1, tzinfo=UTC) + timedelta(hours=i) for i in range(169)]
        bars = [
            dict(timestamp=ts, open=100, high=101, low=99, close=100, volume=1) for ts in timestamps
        ]
        if side == "long":
            bars[0].update(open=96, high=105, low=95, close=100)
            bars[168].update(open=110, high=120, low=105, close=115)
            correction = dict(open=100, high=101, low=95, close=96, volume=1)
            trigger = dict(open=96, high=99, low=95, close=98, volume=1)
            ray = Ray(
                Extremum(168, 97, "high", True, 168),
                Extremum(169, 97, "high", True, 169),
                Direction.DOWN,
                "outer",
            )
        else:
            bars[0].update(open=99, high=100, low=95, close=99)
            bars[168].update(open=90, high=95, low=80, close=85)
            correction = dict(open=99, high=100, low=95, close=99, volume=1)
            trigger = dict(open=99, high=100, low=95, close=96, volume=1)
            ray = Ray(
                Extremum(168, 99, "low", True, 168),
                Extremum(169, 99, "low", True, 169),
                Direction.UP,
                "outer",
            )
        bars.extend([dict(timestamp=datetime(2024, 1, 8, 1, tzinfo=UTC), **correction)])
        bars.append(dict(timestamp=datetime(2024, 1, 8, 2, tzinfo=UTC), **trigger))
        common = [
            patch.object(orchestrator, "TrendAutomaton", FixedTrend),
            patch.object(orchestrator, "build_rays", return_value=[dummy_ray]),
            patch.object(orchestrator, "_map_ray", return_value=dummy_ray),
            patch.object(orchestrator, "daily_adjust", side_effect=lambda rays, *_: rays),
            patch.object(
                orchestrator,
                "zones_and_bias",
                return_value=TrendZones(None, None, "Buy" if side == "long" else "Sell", True),
            ),
            patch.object(orchestrator, "_countertrend_ray", return_value=ray),
        ]
        from contextlib import ExitStack

        with ExitStack() as stack:
            for item in common:
                stack.enter_context(item)
            candles = {
                "1h": bars,
                "1D": [row(datetime(2024, 1, d, tzinfo=UTC)) for d in (29, 30, 31)],
                "1W": [row(datetime(2024, 1, d, tzinfo=UTC)) for d in (1, 8)],
            }
            result = analyze(
                symbol="BTC/USDT",
                timeframe="1h",
                candles=candles,
                deposit=1000,
                risk_pct=0.01,
                save=True,
                now=now,
            )
            assert result["status"] == "trade" and result["trade"]["direction"] == side, result
            assert result["trade"]["tp"] == [
                result["trade"]["entry"]
                + abs(result["trade"]["entry"] - result["trade"]["sl"])
                * (1 if side == "long" else -1),
                result["trade"]["metadata"]["d"],
            ]
            assert result["trade"]["metadata"]["tp_fractions"] == [0.5, 0.5]
            assert result["trade"]["metadata"]["move_remaining_sl_to_entry_after_tp1"] is True
            assert result["trade"]["metadata"]["save"] is True
            sl_level = result["trade"]["metadata"]["grid_a"]
            buffer = (
                sl_level - result["trade"]["sl"]
                if side == "long"
                else result["trade"]["sl"] - sl_level
            )
            assert 0.4 < buffer < 0.6 and result["trade"]["metadata"]["sl_buffer_atr"] == 0.1
            # A bar can hit D without closing through the correction ray. Once
            # D is reached, a later ray breakout cannot trigger this grid.
            d_hit = dict(correction)
            d_hit.update(
                high=150 if side == "long" else 100,
                low=95 if side == "long" else 60,
                close=96 if side == "long" else 99,
            )
            candles["1h"] = [
                *bars[:169],
                dict(timestamp=datetime(2024, 1, 8, 1, tzinfo=UTC), **d_hit),
                dict(timestamp=datetime(2024, 1, 8, 2, tzinfo=UTC), **trigger),
            ]
            completed = analyze(
                symbol="BTC/USDT",
                timeframe="1h",
                candles=candles,
                deposit=1000,
                risk_pct=0.01,
                now=now,
            )
            assert completed["status"] == "no_trade" and completed["reason"] == "grid_complete", (
                completed
            )
            open_bar = dict(timestamp=now, **trigger)
            # Keep the closed correction bar, remove the closed trigger, then add
            # only its still-open replacement.
            candles["1h"] = [
                *bars[:169],
                dict(timestamp=datetime(2024, 1, 8, 1, tzinfo=UTC), **correction),
                open_bar,
            ]
            refused = analyze(
                symbol="BTC/USDT",
                timeframe="1h",
                candles=candles,
                deposit=1000,
                risk_pct=0.01,
                now=now,
            )
            assert refused["status"] == "no_trade"
