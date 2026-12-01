"""Trendline events, stale-ray filtering, and current-index zones/bias."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from .trend import Candle, Direction
from .trendlines import Ray


class EventType(StrEnum):
    BREAKOUT = "breakout"
    REJECTION = "rejection"
    BREAKOUT_CONFIRMED = "breakout_confirmed"
    BREAKOUT_CANCELLED = "breakout_cancelled"


EventDirection = Literal["up", "down"]
EventTimeframe = Literal["1M", "1D"]


@dataclass(frozen=True)
class TrendEvent:
    type: EventType
    ray: Ray
    index: int
    direction: EventDirection | None = None
    confirmed: bool = False
    timeframe: EventTimeframe = "1M"


@dataclass
class _PendingBreak:
    event: TrendEvent
    beyond_close: float


@dataclass
class ITEventTracker:
    pending: dict[tuple[int, int], _PendingBreak] = field(default_factory=dict)
    last_sides: dict[tuple[int, int], EventDirection] = field(default_factory=dict)

    def update(
        self, rays: Sequence[Ray], candle: Candle, timeframe: EventTimeframe, as_of_index: int
    ) -> list[TrendEvent]:
        if candle.index > as_of_index:
            return []
        effective_index = min(candle.index, as_of_index)
        rays = [
            ray
            for ray in rays
            if ray.a.index <= effective_index
            and ray.b.index <= effective_index
            and ray.a.confirmation_index is not None
            and ray.a.confirmation_index <= effective_index
            and ray.b.confirmation_index is not None
            and ray.b.confirmation_index <= effective_index
        ]
        events: list[TrendEvent] = []
        for ray in rays:
            key = ray.a.index, ray.b.index
            line = ray.value_at(candle.index)
            side: EventDirection | None = (
                "up" if candle.close > line else "down" if candle.close < line else None
            )
            crossed = candle.low <= line <= candle.high
            prior = self.pending.get(key)
            if prior:
                self.last_sides[key] = side or self.last_sides.get(
                    key, prior.event.direction or "down"
                )
                if crossed and side and side != prior.event.direction:
                    events.append(
                        TrendEvent(
                            EventType.BREAKOUT_CANCELLED, ray, candle.index, timeframe=timeframe
                        )
                    )
                    del self.pending[key]
                elif timeframe == "1M":
                    del self.pending[key]
                    continue
                elif side == prior.event.direction and (
                    (side == "up" and candle.close > prior.beyond_close)
                    or (side == "down" and candle.close < prior.beyond_close)
                ):
                    events.append(
                        TrendEvent(
                            EventType.BREAKOUT_CONFIRMED, ray, candle.index, side, True, timeframe
                        )
                    )
                    del self.pending[key]
                continue
            previous_side = self.last_sides.get(key)
            if crossed and side and previous_side and side != previous_side:
                event = TrendEvent(
                    EventType.BREAKOUT, ray, candle.index, side, timeframe == "1M", timeframe
                )
                events.append(event)
                if timeframe == "1D":
                    self.pending[key] = _PendingBreak(event, candle.close)
            elif crossed:
                events.append(
                    TrendEvent(EventType.REJECTION, ray, candle.index, side, timeframe=timeframe)
                )
            if side:
                self.last_sides[key] = side
        return events


def remove_stale_rays(
    rays: Sequence[Ray], candles: Sequence[Candle], current_price: float, as_of_index: int
) -> list[Ray]:
    """Drop a ray if reaching it requires first breaking its segment extreme.

    For an ascending lower ray, price must not first make a lower low; for a
    descending upper ray, it must not first make a higher high. Equality is valid.
    """
    candles = [c for c in candles if c.index <= as_of_index]
    rays = [
        ray
        for ray in rays
        if ray.a.index <= as_of_index
        and ray.b.index <= as_of_index
        and ray.a.confirmation_index is not None
        and ray.a.confirmation_index <= as_of_index
        and ray.b.confirmation_index is not None
        and ray.b.confirmation_index <= as_of_index
    ]
    kept = []
    for ray in rays:
        segment = [c for c in candles if ray.a.index <= c.index <= ray.b.index]
        if not segment:
            kept.append(ray)
            continue
        level = ray.value_at(as_of_index) if candles else ray.b.price
        if ray.direction == Direction.UP:
            extreme = min(c.low for c in segment)
            stale = current_price < extreme and level > extreme
        else:
            extreme = max(c.high for c in segment)
            stale = current_price > extreme and level < extreme
        if not stale:
            kept.append(ray)
    return kept


@dataclass(frozen=True)
class TrendZones:
    buy: Ray | None
    sell: Ray | None
    bias: Literal["Buy", "Sell"] | None
    bias_confirmed: bool


def zones_and_bias(
    rays: Sequence[Ray],
    price: float,
    as_of_index: int,
    last_event: TrendEvent | Sequence[TrendEvent] | None = None,
) -> TrendZones:
    current_index = as_of_index
    rays = [
        ray
        for ray in rays
        if ray.a.index <= as_of_index
        and ray.b.index <= as_of_index
        and ray.a.confirmation_index is not None
        and ray.a.confirmation_index <= as_of_index
        and ray.b.confirmation_index is not None
        and ray.b.confirmation_index <= as_of_index
    ]

    def level(ray: Ray) -> float:
        return ray.value_at(current_index if current_index is not None else ray.b.index)

    below = [(r, level(r)) for r in rays if level(r) <= price]
    above = [(r, level(r)) for r in rays if level(r) >= price]

    def ray_tie_key(
        ray: Ray,
    ) -> tuple[int, int, str, str, float, str, bool, int, float, str, bool, int]:
        return (
            ray.b.index,
            ray.a.index,
            ray.direction.value,
            ray.kind,
            ray.a.price,
            ray.a.kind,
            ray.a.confirmed,
            -1 if ray.a.confirmation_index is None else ray.a.confirmation_index,
            ray.b.price,
            ray.b.kind,
            ray.b.confirmed,
            -1 if ray.b.confirmation_index is None else ray.b.confirmation_index,
        )

    buy_level = max((item[1] for item in below), default=None)
    sell_level = min((item[1] for item in above), default=None)
    buy = max((ray for ray, value in below if value == buy_level), key=ray_tie_key, default=None)
    sell = max((ray for ray, value in above if value == sell_level), key=ray_tie_key, default=None)
    bias: Literal["Buy", "Sell"] | None = None
    confirmed = True
    if isinstance(last_event, Sequence) and not isinstance(last_event, (str, bytes)):
        last_event = [
            event
            for event in last_event
            if event.index <= as_of_index
            and event.ray.a.index <= as_of_index
            and event.ray.b.index <= as_of_index
            and event.ray.a.confirmation_index is not None
            and event.ray.a.confirmation_index <= as_of_index
            and event.ray.b.confirmation_index is not None
            and event.ray.b.confirmation_index <= as_of_index
        ]
        last_event = min(
            last_event,
            key=lambda event: (
                -event.index,
                abs(
                    event.ray.value_at(current_index if current_index is not None else event.index)
                    - price
                ),
                -event.ray.b.index,
                -event.ray.a.index,
                event.ray.direction.value,
                event.direction or "",
                event.type.value,
            ),
            default=None,
        )
    if (
        last_event
        and last_event.index <= as_of_index
        and last_event.ray.a.index <= as_of_index
        and last_event.ray.b.index <= as_of_index
        and last_event.ray.a.confirmation_index is not None
        and last_event.ray.a.confirmation_index <= as_of_index
        and last_event.ray.b.confirmation_index is not None
        and last_event.ray.b.confirmation_index <= as_of_index
    ):
        if last_event.type == EventType.REJECTION:
            bias = (
                "Buy"
                if last_event.direction == "up"
                else "Sell"
                if last_event.direction == "down"
                else None
            )
        elif last_event.type in (EventType.BREAKOUT, EventType.BREAKOUT_CONFIRMED):
            bias = (
                "Buy"
                if last_event.direction == "up"
                else "Sell"
                if last_event.direction == "down"
                else None
            )
            confirmed = last_event.type == EventType.BREAKOUT_CONFIRMED or last_event.confirmed
    return TrendZones(buy, sell, bias, confirmed)
