"""Deterministic causal FibDiv orchestration over closed OHLCV bars."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from app.config import settings
from app.risk.engine import evaluate_risk
from app.strategies.contracts import StrategySignal
from app.strategies.fibdiv.abcd import ABCDGrid, choose_b
from app.strategies.fibdiv.trend import Candle, Direction, Extremum, TrendAutomaton
from app.strategies.fibdiv.trendlines import Ray, build_rays, daily_adjust
from app.strategies.fibdiv.zones import (
    ITEventTracker,
    TrendEvent,
    TrendZones,
    remove_stale_rays,
    zones_and_bias,
)


def candle_index(timestamp: datetime) -> int:
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return int(timestamp.astimezone(UTC).timestamp() * 1000)


def month_index(timestamp: datetime) -> int:
    return timestamp.year * 12 + timestamp.month - 1


def candle_from_record(row: Mapping[str, Any], index: int | None = None) -> Candle:
    ts = row["timestamp"]
    return Candle(
        index if index is not None else candle_index(ts),
        float(row["open"]),
        float(row["high"]),
        float(row["low"]),
        float(row["close"]),
        month_index(ts),
    )


_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
    "1w": 604800,
}


def closed_candles(
    rows: Sequence[Mapping[str, Any]], timeframe: str, now: datetime | None = None
) -> list[Mapping[str, Any]]:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    tf = timeframe.lower()
    if timeframe in {"1M", "1mo"}:
        return [row for row in rows if _close_time(row["timestamp"], timeframe) <= now]
    seconds = _SECONDS.get(tf)
    if seconds is None:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    return [
        row for row in rows if int(row["timestamp"].timestamp()) + seconds <= int(now.timestamp())
    ]


def _close_time(timestamp: datetime, timeframe: str) -> datetime:
    tf = timeframe.lower()
    if timeframe in {"1M", "1mo"}:
        year = timestamp.year + (timestamp.month == 12)
        month = 1 if timestamp.month == 12 else timestamp.month + 1
        return timestamp.replace(year=year, month=month, day=1)
    seconds = _SECONDS.get(tf)
    if seconds is None:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    return timestamp + timedelta(seconds=seconds)


def _models(rows: Sequence[Mapping[str, Any]]) -> list[Candle]:
    return [candle_from_record(row, i) for i, row in enumerate(rows)]


def no_trade(
    reason: str, *, timeframe: str, metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "status": "no_trade",
        "reason": reason,
        "strategy": "fibdiv",
        "timeframe": timeframe,
        "trade": None,
        "risk": None,
        "signal": {
            "strategy": "fibdiv",
            "direction": "none",
            "entry": None,
            "sl": None,
            "tp": [],
            "confidence": 0,
            "reasons": [reason],
            "timeframe": timeframe,
            "metadata": metadata or {},
        },
        "disclaimer": "Not financial advice.",
    }


def serialize_signal(signal: StrategySignal, risk: Mapping[str, Any]) -> dict[str, Any]:
    trade = {
        "strategy": signal.strategy,
        "direction": signal.direction,
        "entry": signal.entry,
        "sl": signal.sl,
        "tp": signal.tp,
        "confidence": signal.confidence,
        "reasons": signal.reasons,
        "invalidation": signal.invalidation,
        "timeframe": signal.timeframe,
        "metadata": signal.metadata,
    }
    return {
        "status": "trade",
        "reason": None,
        "strategy": "fibdiv",
        "trade": trade,
        "signal": trade,
        "risk": dict(risk),
        "disclaimer": "Not financial advice.",
    }


def _map_ray(
    ray: Ray,
    source_rows: Sequence[Mapping[str, Any]],
    target_rows: Sequence[Mapping[str, Any]],
    source_timeframe: str = "1D",
    target_timeframe: str = "1D",
) -> Ray | None:
    """Map pivot geometry and confirmation availability independently."""
    source_times = [_close_time(row["timestamp"], source_timeframe) for row in source_rows]
    target_times = [_close_time(row["timestamp"], target_timeframe) for row in target_rows]
    if ray.a.confirmation_index is None or ray.b.confirmation_index is None:
        return None

    def mapped_anchor(anchor: Extremum) -> Extremum | None:
        confirm_index = anchor.confirmation_index
        if (
            confirm_index is None
            or not 0 <= anchor.index < len(source_rows)
            or not 0 <= confirm_index < len(source_rows)
        ):
            return None
        period_start = source_rows[anchor.index]["timestamp"]
        period_end = _close_time(period_start, source_timeframe)
        candidates = [
            i
            for i, row in enumerate(target_rows)
            if period_start <= row["timestamp"] < period_end
            and float(row[anchor.kind]) == anchor.price
        ]
        # Exact extreme matches retain the original pivot; earliest resolves ties.
        if not candidates:
            return None
        pivot_i = candidates[0]
        confirm_close = source_times[confirm_index]
        confirmation_i = bisect_left(target_times, confirm_close)
        if confirmation_i >= len(target_times):
            return None
        return Extremum(pivot_i, anchor.price, anchor.kind, True, confirmation_i)

    a, b = mapped_anchor(ray.a), mapped_anchor(ray.b)
    if a is None or b is None or b.index <= a.index:
        return None
    return Ray(a, b, ray.direction, ray.kind)


def _countertrend_ray(extrema: Sequence[Extremum], direction: str, as_of: int) -> Ray | None:
    """Latest valid pair of confirmed correction extremes for a trade direction."""
    kind = "high" if direction == "long" else "low"
    points = [
        p
        for p in extrema
        if p.confirmed
        and p.kind == kind
        and p.confirmation_index is not None
        and p.confirmation_index <= as_of
    ]
    if len(points) < 2:
        return None
    a, b = points[-2:]
    if (
        a.index >= b.index
        or (direction == "long" and a.price <= b.price)
        or (direction == "short" and a.price >= b.price)
    ):
        return None
    return Ray(a, b, Direction.DOWN if direction == "long" else Direction.UP, "outer")


def _confirmed_impulse_pair(
    extrema: Sequence[Extremum], direction: Direction, as_of: int
) -> tuple[Extremum, Extremum] | None:
    a_kind, b_kind = ("low", "high") if direction == Direction.UP else ("high", "low")
    pairs = [
        (a, b)
        for a, b in zip(extrema, extrema[1:], strict=False)
        if a.confirmed
        and b.confirmed
        and a.kind == a_kind
        and b.kind == b_kind
        and a.index < b.index
        and a.confirmation_index is not None
        and b.confirmation_index is not None
        and a.confirmation_index <= as_of
        and b.confirmation_index <= as_of
    ]
    return pairs[-1] if pairs else None


def _closed_countertrend_cross(ray: Ray, previous: Candle, current: Candle, direction: str) -> bool:
    prior_line, line = ray.value_at(previous.index), ray.value_at(current.index)
    return bool(
        (previous.close <= prior_line and current.close > line)
        if direction == "long"
        else (previous.close >= prior_line and current.close < line)
    )


_HIGHER_TIMEFRAME = {"1H": "1D", "2H": "1D", "4H": "1D", "6H": "1D", "12H": "1D", "1D": "1W"}

_FrameMarker = tuple[datetime, float, float, float, float]


def _frame_marker(rows: Sequence[Mapping[str, Any]], length: int) -> _FrameMarker | None:
    if length <= 0:
        return None
    row = rows[length - 1]
    return (
        row["timestamp"],
        float(row["open"]),
        float(row["high"]),
        float(row["low"]),
        float(row["close"]),
    )


@dataclass
class FibDivReplayCache:
    """Incremental daily/HTF replay reused across bar-by-bar backtest calls."""

    symbol: str | None = None
    timeframe: str | None = None
    trend_tf: str | None = None
    monthly_len: int = 0
    weekly_len: int = 0
    daily_len: int = 0
    trend_len: int = 0
    monthly_marker: _FrameMarker | None = None
    weekly_marker: _FrameMarker | None = None
    daily_marker: _FrameMarker | None = None
    trend_marker: _FrameMarker | None = None
    trend: TrendAutomaton = field(default_factory=TrendAutomaton)
    replay_cutoff: int = -1
    tracker: ITEventTracker = field(default_factory=ITEventTracker)
    events: list[TrendEvent] = field(default_factory=list)
    mapped: list[Ray] = field(default_factory=list)
    ray_cache: dict[int, list[Ray]] = field(default_factory=dict)
    final_len: int = -1
    final_state: TrendAutomaton | None = None
    final_impulses: dict[Direction, tuple[Extremum, Extremum]] = field(default_factory=dict)

    def reset(self, symbol: str, timeframe: str, trend_tf: str) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self.trend_tf = trend_tf
        self.monthly_len = self.weekly_len = self.daily_len = self.trend_len = 0
        self.monthly_marker = self.weekly_marker = None
        self.daily_marker = self.trend_marker = None
        self.trend = TrendAutomaton()
        self.replay_cutoff = -1
        self.tracker = ITEventTracker()
        self.events = []
        self.mapped = []
        self.ray_cache = {}
        self.final_len = -1
        self.final_state = None
        self.final_impulses = {}

    def accepts(
        self,
        *,
        symbol: str,
        timeframe: str,
        trend_tf: str,
        monthly_rows: Sequence[Mapping[str, Any]],
        weekly_rows: Sequence[Mapping[str, Any]],
        trend_rows: Sequence[Mapping[str, Any]],
        daily_rows: Sequence[Mapping[str, Any]],
    ) -> bool:
        if (
            self.symbol != symbol
            or self.timeframe != timeframe
            or self.trend_tf != trend_tf
        ):
            return False
        checks = (
            (monthly_rows, self.monthly_len, self.monthly_marker),
            (weekly_rows, self.weekly_len, self.weekly_marker),
            (trend_rows, self.trend_len, self.trend_marker),
            (daily_rows, self.daily_len, self.daily_marker),
        )
        return all(
            length <= len(rows) and _frame_marker(rows, length) == marker
            for rows, length, marker in checks
        )


@dataclass(frozen=True)
class _PreparedReplay:
    state: TrendAutomaton
    daily: list[Candle]
    impulses: dict[Direction, tuple[Extremum, Extremum]]
    active_events: list[TrendEvent]
    zones: TrendZones | None


def _prepare_replay(
    cache: FibDivReplayCache,
    *,
    symbol: str,
    timeframe: str,
    trend_tf: str,
    monthly_rows: Sequence[Mapping[str, Any]],
    weekly_rows: Sequence[Mapping[str, Any]],
    daily_rows: Sequence[Mapping[str, Any]],
) -> _PreparedReplay:
    trend_rows = weekly_rows if trend_tf == "1W" else monthly_rows
    if not cache.accepts(
        symbol=symbol,
        timeframe=timeframe,
        trend_tf=trend_tf,
        monthly_rows=monthly_rows,
        weekly_rows=weekly_rows,
        trend_rows=trend_rows,
        daily_rows=daily_rows,
    ):
        cache.reset(symbol, timeframe, trend_tf)
    processed_daily = cache.daily_len
    previous_trend_len = cache.trend_len
    if processed_daily >= len(daily_rows) and len(trend_rows) > previous_trend_len:
        # A newer HTF bar arrived without a new daily bar; rebuild the daily
        # event replay so the new cutoff is evaluated causally.
        cache.reset(symbol, timeframe, trend_tf)
        processed_daily = 0
    cache.monthly_len, cache.monthly_marker = len(monthly_rows), _frame_marker(
        monthly_rows, len(monthly_rows)
    )
    cache.weekly_len, cache.weekly_marker = len(weekly_rows), _frame_marker(
        weekly_rows, len(weekly_rows)
    )
    cache.daily_len, cache.daily_marker = len(daily_rows), _frame_marker(
        daily_rows, len(daily_rows)
    )
    cache.trend_len, cache.trend_marker = len(trend_rows), _frame_marker(
        trend_rows, len(trend_rows)
    )
    trend_bars = _models(trend_rows)
    trend_closes = [_close_time(row["timestamp"], trend_tf) for row in trend_rows]
    daily = _models(daily_rows)
    # Process only newly closed daily bars. The HTF automaton advances with the
    # daily cutoff and its rays are built once per trend bar, which keeps a long
    # bar-by-bar replay linear instead of rescanning the whole history every bar.
    for d_i in range(processed_daily, len(daily)):
        daily_close = _close_time(daily_rows[d_i]["timestamp"], "1D")
        cutoff = bisect_right(trend_closes, daily_close) - 1
        while cache.replay_cutoff < cutoff:
            cache.replay_cutoff += 1
            cache.trend.update(trend_bars[cache.replay_cutoff])
        if cache.trend.direction is None:
            continue
        rays = cache.ray_cache.get(cutoff)
        if rays is None:
            move_start = cache.trend.move_start
            rays = build_rays(
                trend_bars,
                cache.trend.extrema,
                cache.trend.direction,
                cutoff,
                move_start.index if move_start is not None else None,
            )
            cache.ray_cache[cutoff] = rays
        causal: list[Ray] = []
        for ray in rays:
            mapped_ray = _map_ray(
                ray, trend_rows, daily_rows[: d_i + 1], trend_tf, "1D"
            )
            if mapped_ray is not None:
                causal.append(mapped_ray)
        adjusted = daily_adjust(causal, daily[: d_i + 1], daily[d_i].index)
        # Reset to the current replay: a direction change or the end of the
        # visible envelope must not keep rays from an earlier HTF state.
        cache.mapped = remove_stale_rays(
            adjusted, daily[: d_i + 1], daily[d_i].close, daily[d_i].index
        )
        if cache.mapped:
            cache.events.extend(
                cache.tracker.update(cache.mapped, daily[d_i], "1D", daily[d_i].index)
            )
    if cache.final_state is None or cache.final_len != len(trend_bars):
        state = TrendAutomaton()
        impulses: dict[Direction, tuple[Extremum, Extremum]] = {}
        for bar in trend_bars:
            state.update(bar)
            if state.direction is not None:
                pair = _confirmed_impulse_pair(state.extrema, state.direction, bar.index)
                if pair is not None:
                    impulses[state.direction] = pair
        cache.final_state = state
        cache.final_impulses = impulses
        cache.final_len = len(trend_bars)
    state = cache.final_state
    current_ray_keys = {(ray.a.index, ray.b.index) for ray in cache.mapped}
    active_events = [
        event
        for event in cache.events
        if (event.ray.a.index, event.ray.b.index) in current_ray_keys
    ]
    zones = (
        zones_and_bias(cache.mapped, daily[-1].close, daily[-1].index, active_events)
        if daily and cache.mapped
        else None
    )
    return _PreparedReplay(state, daily, cache.final_impulses, active_events, zones)


def _resume_after_break(
    *,
    direction: Literal["long", "short"],
    timeframe: str,
    break_index: int,
    work_rows: Sequence[Mapping[str, Any]],
    htf_rows: Sequence[Mapping[str, Any]],
) -> tuple[ABCDGrid, int, datetime] | None:
    """Rebuild the grid after a level-1 break, once a higher-timeframe countertrend breaks.

    Returns the new grid, the working index where its warm-up starts, and the close time of the
    higher-timeframe breakout, after which a trigger may fire.
    """
    htf = _HIGHER_TIMEFRAME.get(timeframe)
    if htf is None or not htf_rows:
        return None
    htf_times = [row["timestamp"] for row in htf_rows]
    containing = bisect_right(htf_times, work_rows[break_index]["timestamp"]) - 1
    if containing < 0:
        return None
    htf_bars = _models(htf_rows)
    replay = TrendAutomaton()
    previous: Candle | None = None
    ray: Ray | None = None
    trigger: int | None = None
    for j, bar in enumerate(htf_bars):
        replay.update(bar)
        if previous is not None and j > containing:
            candidate = _countertrend_ray(replay.extrema, direction, j)
            if (
                candidate is not None
                and candidate.b.index >= containing
                and j > candidate.b.index
                and _closed_countertrend_cross(candidate, previous, bar, direction)
            ):
                ray, trigger = candidate, j
                break
        previous = bar
    if ray is None or trigger is None:
        return None
    correction = range(ray.a.index + 1, trigger)
    if not correction:
        return None
    # Long: the deepest correction low becomes A. Short: the highest correction high does.
    if direction == "long":
        deepest = max(correction, key=lambda k: -htf_bars[k].low)
        a_price = htf_bars[deepest].low
    else:
        deepest = max(correction, key=lambda k: htf_bars[k].high)
        a_price = htf_bars[deepest].high
    resume_at = _close_time(htf_rows[trigger]["timestamp"], htf)
    work_times = [row["timestamp"] for row in work_rows]
    best: int | None = None
    for k in range(bisect_left(work_times, htf_rows[deepest]["timestamp"]), len(work_rows)):
        if _close_time(work_rows[k]["timestamp"], timeframe) > resume_at:
            break
        if best is None or _impulse_key(work_rows[k], direction) > _impulse_key(
            work_rows[best], direction
        ):
            best = k
    if best is None:
        return None
    b_price = float(work_rows[best]["high" if direction == "long" else "low"])
    try:
        grid = ABCDGrid(direction, a_price, b_price)
    except ValueError:
        return None
    return grid, best + 1, resume_at


def _impulse_key(row: Mapping[str, Any], direction: str) -> float:
    """Larger key means a more extreme impulse top: highest high for long, lowest low for short."""
    return float(row["high"]) if direction == "long" else -float(row["low"])


def analyze(
    *,
    symbol: str,
    timeframe: str,
    candles: Mapping[str, Sequence[Mapping[str, Any]]],
    deposit: float | None,
    risk_pct: float,
    save: bool = False,
    now: datetime | None = None,
    min_rr: float | None = None,
    fee_rate: float | None = None,
    slippage_rate: float | None = None,
    cache: FibDivReplayCache | None = None,
) -> dict[str, Any]:
    risk_min_rr = settings.default_min_rr if min_rr is None else min_rr
    risk_fee_rate = settings.default_fee_rate if fee_rate is None else fee_rate
    risk_slippage_rate = (
        settings.default_slippage_rate if slippage_rate is None else slippage_rate
    )
    tf = timeframe.upper()
    if tf not in {"1H", "2H", "4H", "6H", "12H", "1D", "1W"}:
        return no_trade("worker_timeframe_below_1h", timeframe=timeframe)
    if deposit is None or deposit <= 0:
        return no_trade("deposit_required", timeframe=timeframe)
    selected = {
        key: closed_candles(candles.get(key, ()), key, now)
        for key in dict.fromkeys((timeframe, "1M", "1D", "1W"))
    }
    open_working = [row for row in candles.get(timeframe, ()) if row not in selected[timeframe]]
    work_rows = selected[timeframe]
    work = _models(work_rows)
    monthly_rows, daily_rows = selected["1M"], selected["1D"]
    fallback = len(monthly_rows) < 3
    trend_tf = "1W" if fallback else "1M"
    trend_rows = selected[trend_tf]
    replay_cache = cache if cache is not None else FibDivReplayCache()
    prepared = _prepare_replay(
        replay_cache,
        symbol=symbol,
        timeframe=timeframe,
        trend_tf=trend_tf,
        monthly_rows=monthly_rows,
        weekly_rows=selected["1W"],
        daily_rows=daily_rows,
    )
    state = prepared.state
    if state.direction is None or not state.extrema:
        return no_trade(
            "impulse_not_confirmed", timeframe=timeframe, metadata={"trend_timeframe": trend_tf}
        )
    direction: Literal["long", "short"] = "long" if state.direction == Direction.UP else "short"
    expected_bias = "Buy" if direction == "long" else "Sell"
    daily = prepared.daily
    active_events = prepared.active_events
    zones = prepared.zones
    if zones is None:
        return no_trade(
            "ray_unavailable",
            timeframe=timeframe,
            metadata={
                "trend_timeframe": trend_tf,
                "trend_direction": state.direction.value,
                "closed_candles": {key: len(value) for key, value in selected.items()},
                "confirmed_extrema": sum(1 for point in state.extrema if point.confirmed),
            },
        )
    if zones.bias != expected_bias or not zones.bias_confirmed:
        return no_trade(
            "confirmed_bias_unavailable",
            timeframe=timeframe,
            metadata={"trend_timeframe": trend_tf, "bias": zones.bias},
        )

    # The selected bias is available only once its causal daily event's candle
    # has closed. Working-timeframe bars closing before that point cannot trigger.
    bias_events = [
        event
        for event in active_events
        if event.index < len(daily_rows)
        and event.direction == ("up" if expected_bias == "Buy" else "down")
        and event.type.value in {"rejection", "breakout", "breakout_confirmed"}
        and (
            event.type.value == "rejection"
            or event.type.value == "breakout_confirmed"
            or event.confirmed
        )
    ]
    selected_bias_event = max(bias_events, key=lambda event: event.index, default=None)
    bias_available_at = (
        _close_time(daily_rows[selected_bias_event.index]["timestamp"], "1D")
        if selected_bias_event is not None
        else None
    )

    # Bootstrap the latest confirmed impulse extrema in the selected direction.
    impulse_pair = prepared.impulses.get(state.direction)
    if impulse_pair is None:
        return no_trade("impulse_not_confirmed", timeframe=timeframe)
    a_point, b_point = impulse_pair
    # Convert impulse boundaries to work timeframe by timestamp, preserving causality.
    trend_times = [row["timestamp"] for row in trend_rows]
    work_times = [row["timestamp"] for row in work_rows]
    start_ts, end_ts = trend_times[a_point.index], trend_times[b_point.index]
    start_i, end_i = bisect_right(work_times, start_ts) - 1, bisect_right(work_times, end_ts) - 1
    if start_i < 0 or end_i <= start_i or end_i >= len(work):
        return no_trade("working_impulse_unavailable", timeframe=timeframe)
    a_price = a_point.price
    impulse_candles = work[start_i : end_i + 1]
    if direction == "long":
        last_trend = next(
            (c for c in reversed(impulse_candles) if c.close > c.open), impulse_candles[-1]
        )
        first_corr_i = end_i + 1
    else:
        last_trend = next(
            (c for c in reversed(impulse_candles) if c.close < c.open), impulse_candles[-1]
        )
        first_corr_i = end_i + 1
    if first_corr_i >= len(work):
        return no_trade("correction_unavailable", timeframe=timeframe)
    b_price = choose_b(direction, last_trend, work[first_corr_i])
    try:
        grid = ABCDGrid(direction, a_price, b_price)
    except ValueError:
        return no_trade("impulse_invalid", timeframe=timeframe)
    gate_at = bias_available_at
    cycle_start = first_corr_i
    signal_bar: Candle | None = None
    while True:
        correction_state = TrendAutomaton()
        broke_at: int | None = None
        for i in range(cycle_start, len(work)):
            bar = work[i]
            correction_state.update(bar)
            # The three-candle C rule only needs the current closed bar's
            # neighbours; passing the full prefix made a bar-by-bar backtest cubic.
            grid.update_c(bar, work[max(0, i - 2) : i + 1], aggressive=True)
            if grid.state.value != "active":
                broke_at = i
                break
            if grid.c is None:
                continue
            grid.on_target(bar.high if direction == "long" else bar.low)
            if grid.state.value == "complete":
                return no_trade("grid_complete", timeframe=timeframe)
            # Bars closing before the bias or a higher-timeframe resumption cannot trigger.
            if gate_at is not None and _close_time(work_rows[i]["timestamp"], timeframe) < gate_at:
                continue
            # Long corrections form descending high/high resistance; short corrections
            # form ascending low/low support. C is tracked separately from pivot anchors.
            countertrend_ray = _countertrend_ray(correction_state.extrema, direction, i)
            if countertrend_ray is None:
                continue
            if i <= countertrend_ray.b.index:
                continue
            previous = work[i - 1]
            if _closed_countertrend_cross(countertrend_ray, previous, bar, direction):
                signal_bar = bar
                break
        if signal_bar is not None or broke_at is None:
            break
        resumed = _resume_after_break(
            direction=direction,
            timeframe=tf,
            break_index=broke_at,
            work_rows=work_rows,
            htf_rows=selected.get(_HIGHER_TIMEFRAME.get(tf, ""), ()),
        )
        if resumed is None:
            return no_trade("grid_invalidated", timeframe=timeframe)
        grid, cycle_start, resume_at = resumed
        gate_at = resume_at if bias_available_at is None else max(resume_at, bias_available_at)
    # The still-forming working candle can establish only an aggressive 0.618 C.
    # It is never considered by the closed-bar breakout loop above.
    if grid.c is None and open_working:
        grid.update_c(
            candle_from_record(open_working[-1], len(work)), work, aggressive=True, closed=False
        )
    if signal_bar is None:
        return no_trade(
            "countertrend_ray_breakout_unavailable",
            timeframe=timeframe,
            metadata={
                "trend_timeframe": trend_tf,
                "bias": zones.bias,
                "closed_candles": {key: len(value) for key, value in selected.items()},
                "symbol": symbol,
            },
        )
    atr = _atr(work)
    # Specification places the stop beyond level 1 with an ATR buffer.
    stop = grid.price_at(1) - 0.1 * atr if direction == "long" else grid.price_at(1) + 0.1 * atr
    target = grid.target()
    if target is None:
        return no_trade("target_unavailable", timeframe=timeframe)
    nearest = zones.buy if direction == "long" else zones.sell
    if nearest is not None and abs(signal_bar.close - nearest.value_at(daily[-1].index)) < atr:
        return no_trade("entry_near_active_it", timeframe=timeframe)
    risk_result = evaluate_risk(
        direction=direction,
        entry=signal_bar.close,
        stop=stop,
        final_target=target,
        deposit=float(deposit),
        risk_pct=risk_pct,
        min_rr=risk_min_rr,
        fee_rate=risk_fee_rate,
        slippage_rate=risk_slippage_rate,
    )
    risk = {
        "accepted": risk_result.accepted,
        "rr": risk_result.rr,
        "position_size": risk_result.position_size,
        "risk_amount": risk_result.risk_amount,
        "reason": risk_result.reason,
        "fee_rate": risk_fee_rate,
        "slippage_rate": risk_slippage_rate,
    }
    if not risk_result.accepted:
        return no_trade(
            risk_result.reason or "risk_rejected", timeframe=timeframe, metadata={"risk": risk}
        )
    signal = grid.signal(
        entry=signal_bar.close,
        stop=stop,
        zones=zones,
        timeframe=timeframe,
        deposit=float(deposit),
        risk_pct=risk_pct,
        min_rr=risk_min_rr,
        fee_rate=risk_fee_rate,
        slippage_rate=risk_slippage_rate,
        save=save,
    )
    if signal is None:
        return no_trade("risk_rejected", timeframe=timeframe, metadata={"risk": risk})
    signal.metadata.update(
        {
            "trigger_index": signal_bar.index,
            "trend_timeframe": trend_tf,
            "bias": zones.bias,
            "save": save,
            "sl_buffer_atr": 0.1,
        }
    )
    return serialize_signal(signal, risk)


def _atr(bars: Sequence[Candle], period: int = 14) -> float:
    ranges = [
        max(bar.high - bar.low, abs(bar.high - prev.close), abs(bar.low - prev.close))
        for prev, bar in zip(bars, bars[1:], strict=False)
    ]
    return sum(ranges[-period:]) / min(period, len(ranges)) if ranges else 0.0
