"""Closed-candle trend state machine for FibDiv."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


@dataclass(frozen=True)
class Candle:
    index: int
    open: float
    high: float
    low: float
    close: float
    month: int | None = None

    def __post_init__(self) -> None:
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("candle high/low must contain its body")
        if self.low > self.high:
            raise ValueError("candle low must not exceed high")


class Direction(StrEnum):
    UP = "UP"
    DOWN = "DOWN"


class TrendState(StrEnum):
    SEEKING_UP = "SEEKING_UP"
    UP = "UP"
    SEEKING_DOWN = "SEEKING_DOWN"
    DOWN = "DOWN"


@dataclass(frozen=True)
class Extremum:
    index: int
    price: float
    kind: Literal["low", "high"]
    confirmed: bool = True
    confirmation_index: int | None = None

    def __post_init__(self) -> None:
        if self.confirmed and self.confirmation_index is None:
            object.__setattr__(self, "confirmation_index", self.index)


@dataclass(frozen=True)
class TrendUpdate:
    state: TrendState
    extrema: tuple[Extremum, ...]
    changed: bool = False
    recalculated: bool = False


@dataclass
class TrendAutomaton:
    """Three-candle machine; delayed pivots live until their anchor is broken."""

    direction: Direction | None = None
    candles: list[Candle] = field(default_factory=list)
    extrema: list[Extremum] = field(default_factory=list)
    state: TrendState = TrendState.SEEKING_UP
    move_start: Extremum | None = None

    def update(self, candle: Candle) -> TrendUpdate:
        if self.candles and candle.index <= self.candles[-1].index:
            raise ValueError("candles must be supplied once, in increasing index order")
        self.candles.append(candle)
        changed = recalculated = False
        if len(self.candles) < 3:
            return TrendUpdate(self.state, tuple(self.extrema))

        up_pair = self._pending("up")
        down_pair = self._pending("down")
        if up_pair:
            first, second = up_pair
            prior = self.extrema[-1] if self.extrema else None
            low = Extremum(first.index, first.low, "low", confirmation_index=candle.index)
            self._confirm(low)
            self._confirm(
                Extremum(second.index, second.high, "high", confirmation_index=candle.index)
            )
            changed, recalculated = self.direction != Direction.UP, self.direction == Direction.DOWN
            self.direction, self.state = Direction.UP, TrendState.UP
            if changed or self.move_start is None or self.move_start.kind != "low":
                # The prior low may be a deeper extension of the completed down
                # move; it is the current up move's A even when its pivot was
                # never separately confirmed.
                self.move_start = (
                    prior
                    if prior is not None
                    and prior.kind == "low"
                    and prior.price < low.price
                    else low
                )
            elif low.price < self.move_start.price:
                self.move_start = low
        elif down_pair:
            first, second = down_pair
            prior = self.extrema[-1] if self.extrema else None
            high = Extremum(first.index, first.high, "high", confirmation_index=candle.index)
            self._confirm(high)
            self._confirm(
                Extremum(second.index, second.low, "low", confirmation_index=candle.index)
            )
            changed, recalculated = self.direction != Direction.DOWN, self.direction == Direction.UP
            self.direction, self.state = Direction.DOWN, TrendState.DOWN
            if changed or self.move_start is None or self.move_start.kind != "high":
                self.move_start = (
                    prior
                    if prior is not None
                    and prior.kind == "high"
                    and prior.price > high.price
                    else high
                )
            elif high.price > self.move_start.price:
                self.move_start = high
        elif self.direction == Direction.UP:
            self.state = TrendState.SEEKING_DOWN
            self._extend("high", candle)
        elif self.direction == Direction.DOWN:
            self.state = TrendState.SEEKING_UP
            self._extend("low", candle)
        else:
            self.state = TrendState.SEEKING_UP
        return TrendUpdate(self.state, tuple(self.extrema), changed, recalculated)

    def _pending(self, side: Literal["up", "down"]) -> tuple[Candle, Candle] | None:
        last_confirmed_index = self.extrema[-1].index if self.extrema else None
        segment = [
            candle
            for candle in self.candles
            if last_confirmed_index is None or candle.index > last_confirmed_index
        ]
        if len(segment) < 3:
            return None

        # The anchor is the first global extreme in the open segment. Using min/max
        # preserves the earlier candle when the extreme is tied.
        if side == "up":
            extreme = min(candle.low for candle in segment)
            pos = next(i for i, candle in enumerate(segment) if candle.low == extreme)
        else:
            extreme = max(candle.high for candle in segment)
            pos = next(i for i, candle in enumerate(segment) if candle.high == extreme)

        if pos + 2 >= len(segment):
            return None
        first, second = segment[pos : pos + 2]
        later = segment[pos + 2 :]
        if side == "up":
            broken = any(candle.high > second.high for candle in later)
        else:
            broken = any(candle.low < second.low for candle in later)
        return (first, second) if broken else None

    def _extend(self, kind: Literal["high", "low"], candle: Candle) -> None:
        if not self.extrema or self.extrema[-1].kind != kind:
            return
        price = candle.high if kind == "high" else candle.low
        old = self.extrema[-1]
        if (kind == "high" and price > old.price) or (kind == "low" and price < old.price):
            self.extrema[-1] = Extremum(candle.index, price, kind, False, None)

    def _confirm(self, point: Extremum) -> None:
        if self.extrema and self.extrema[-1].kind == point.kind:
            old = self.extrema[-1]
            better = point.price > old.price if point.kind == "high" else point.price < old.price
            # Ties preserve the earlier extremum.
            if better:
                self.extrema[-1] = point
        elif not self.extrema or point.index > self.extrema[-1].index:
            self.extrema.append(point)
