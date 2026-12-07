"""ABCD correction grids and FibDiv signal construction."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from app.risk.engine import evaluate_risk
from app.strategies.contracts import StrategySignal

from .trend import Candle, Direction
from .zones import EventType, TrendEvent, TrendZones

TradeDirection = Literal["long", "short"]


class CorrectionType(StrEnum):
    THREE_CANDLE = "three_candle"
    AGGRESSIVE = "aggressive"


class GridState(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    COMPLETE = "complete"


@dataclass(frozen=True)
class CPoint:
    index: int
    price: float
    depth: float
    correction_type: CorrectionType


@dataclass(frozen=True)
class DMapping:
    depth: float
    level: float
    target_level: float


def map_d_level(depth: float) -> DMapping | None:
    """Map a valid retracement to D, rejecting broken and too-shallow grids."""
    if depth < 0.236 or depth > 1:
        return None
    if depth <= 0.618:
        return DMapping(depth, 0.618, -0.618)
    if depth <= 0.786:
        return DMapping(depth, 0.786, -0.27)
    if depth <= 0.86:
        return DMapping(depth, 0.86, -0.18)
    return DMapping(depth, 1.0, 0.0)


def choose_b(direction: TradeDirection, last_trend: Candle, first_correction: Candle) -> float:
    """Choose B from the last trend or first correction candle, body rule included."""
    if direction == "long":
        return (
            last_trend.high if last_trend.close > first_correction.open else first_correction.high
        )
    return last_trend.low if last_trend.close < first_correction.open else first_correction.low


def _depth(direction: TradeDirection, a: float, b: float, price: float) -> float:
    span = b - a if direction == "long" else a - b
    if span <= 0:
        raise ValueError("A and B must describe an impulse in the trade direction")
    return (b - price) / span if direction == "long" else (price - b) / span


def correction_type(candles: Sequence[Candle], direction: TradeDirection) -> bool:
    """Whether the last three closed bars satisfy FibDiv's three-bar C rule."""
    if len(candles) < 3:
        return False
    first, second, third = candles[-3:]
    if direction == "long":
        return (
            all(c.close < c.open for c in (first, second, third))
            and second.open < first.open
            and third.open < first.open
        )
    return (
        all(c.close > c.open for c in (first, second, third))
        and second.open > first.open
        and third.open > first.open
    )


@dataclass
class ABCDGrid:
    direction: TradeDirection
    a: float
    b: float
    state: GridState = GridState.ACTIVE
    c: CPoint | None = None
    suspended_at_index: int | None = None
    next_a: float | None = None

    def __post_init__(self) -> None:
        if (
            self.a <= 0
            or self.b <= 0
            or (self.direction == "long" and self.b <= self.a)
            or (self.direction == "short" and self.b >= self.a)
        ):
            raise ValueError("A and B must be positive and form an impulse in trade direction")

    @property
    def span(self) -> float:
        return self.b - self.a if self.direction == "long" else self.a - self.b

    def price_at(self, level: float) -> float:
        return (
            self.b - self.span * level if self.direction == "long" else self.b + self.span * level
        )

    def update_c(
        self,
        candle: Candle,
        candles: Sequence[Candle],
        *,
        aggressive: bool = True,
        conservative_min_depth: float | None = None,
        closed: bool = True,
    ) -> CPoint | None:
        if self.state != GridState.ACTIVE:
            return None
        level_1 = self.price_at(1)
        if self.direction == "long":
            closed_beyond_level_1 = candle.close < level_1
            edge = candle.low
            wick_beyond_level_1 = edge < level_1
            new_top = candle.high > self.b
        else:
            closed_beyond_level_1 = candle.close > level_1
            edge = candle.high
            wick_beyond_level_1 = edge > level_1
            new_top = candle.low < self.b
        # Level 1 breaks only on a closed candle; a forming candle cannot suspend the grid.
        if closed and closed_beyond_level_1:
            self.state = GridState.SUSPENDED
            self.c = None
            self.suspended_at_index = candle.index
            return None
        # A wick beyond level 1 without a closed break neither suspends the grid nor forms C.
        if not wick_beyond_level_1:
            aggressive_touch = aggressive and (
                candle.low <= self.price_at(0.618)
                if self.direction == "long"
                else candle.high >= self.price_at(0.618)
            )
            kind: CorrectionType | None = CorrectionType.AGGRESSIVE if aggressive_touch else None
            if kind is None and closed and correction_type(candles, self.direction):
                kind = CorrectionType.THREE_CANDLE
            if kind is not None:
                depth = _depth(self.direction, self.a, self.b, edge)
                below_minimum = depth < 0.236 or (
                    conservative_min_depth is not None and depth < conservative_min_depth
                )
                if not below_minimum and (self.c is None or depth > self.c.depth):
                    self.c = CPoint(candle.index, edge, depth, kind)
        # A closed bar that extends the top before any C forms moves B. C is judged against the
        # old top first, so a bar reaching into the correction zone is not a new top. Once C
        # exists, a rally past B is part of the trade because targets lie beyond B.
        if new_top and closed and self.c is None:
            self.b = candle.high if self.direction == "long" else candle.low
        return self.c

    def target(self) -> float | None:
        if self.c is None:
            return None
        mapping = map_d_level(self.c.depth)
        return None if mapping is None else self.price_at(mapping.target_level)

    def signal(
        self,
        *,
        entry: float,
        stop: float,
        zones: TrendZones | None = None,
        countertrend: bool = False,
        save: bool = False,
        timeframe: str = "",
        deposit: float = 10_000,
        risk_pct: float = 0.01,
        min_rr: float = 3.0,
        fee_rate: float = 0.001,
        slippage_rate: float = 0.0005,
    ) -> StrategySignal | None:
        target = self.target()
        if self.state != GridState.ACTIVE or self.c is None or target is None:
            return None
        expected_bias = "Buy" if self.direction == "long" else "Sell"
        if zones is None or zones.bias != expected_bias or not zones.bias_confirmed:
            return None
        risk_result = evaluate_risk(
            direction=self.direction,
            entry=entry,
            stop=stop,
            final_target=target,
            deposit=deposit,
            risk_pct=risk_pct,
            min_rr=min_rr,
            fee_rate=fee_rate,
            slippage_rate=slippage_rate,
        )
        if not risk_result.accepted:
            return None
        risk = entry - stop if self.direction == "long" else stop - entry
        tp1 = entry + risk if self.direction == "long" else entry - risk
        return StrategySignal(
            strategy="fibdiv",
            direction=self.direction,
            entry=entry,
            sl=stop,
            tp=[tp1, target] if save else [target],
            confidence=1.0,
            reasons=[f"{self.c.correction_type.value} correction confirmed"]
            + (["countertrend mode"] if countertrend else []),
            timeframe=timeframe,
            metadata={
                "grid_a": self.a,
                "grid_b": self.b,
                "grid_c": self.c.price,
                "c_depth": self.c.depth,
                "d": target,
                "save": save,
                "countertrend": countertrend,
                "tp_fractions": [0.5, 0.5] if save else [1.0],
                "tp1_fraction": 0.5 if save else None,
                "move_remaining_sl_to_entry_after_tp1": save,
            },
        )

    def on_target(self, price: float) -> None:
        target = self.target()
        if self.state == GridState.ACTIVE and self.c is not None and target is not None:
            hit = price >= target if self.direction == "long" else price <= target
            if hit:
                self.next_a = self.c.price
                self.state = GridState.COMPLETE

    def start_next_grid(self, new_b: float) -> ABCDGrid:
        """Create the next active grid, anchored at this completed grid's C."""
        if self.state != GridState.COMPLETE or self.next_a is None:
            raise ValueError("next grid can only start after target completion")
        # Constructor validation rejects a B that does not extend the impulse
        # in this grid's direction; the returned grid starts without a C.
        return ABCDGrid(self.direction, self.next_a, new_b)

    @staticmethod
    def stop_after_tp1(entry: float) -> float:
        """The Save remainder's stop moves to breakeven after TP1 fills."""
        return entry

    def resume_after_htf_breakout(self, event: TrendEvent, *, new_a: float, new_b: float) -> bool:
        """Resume a suspended grid only after a confirmed HTF countertrend ray break."""
        wanted = "up" if self.direction == "long" else "down"
        countertrend_ray = Direction.DOWN if self.direction == "long" else Direction.UP
        if (
            self.state != GridState.SUSPENDED
            or event.type != EventType.BREAKOUT_CONFIRMED
            or not event.confirmed
            or event.direction != wanted
            or event.timeframe != "1D"
            or event.ray.direction != countertrend_ray
            or self.suspended_at_index is None
            or event.index <= self.suspended_at_index
        ):
            return False
        replacement = ABCDGrid(self.direction, new_a, new_b)
        self.a, self.b, self.c, self.state = replacement.a, replacement.b, None, GridState.ACTIVE
        self.suspended_at_index = event.index
        return True


__all__ = [
    "ABCDGrid",
    "CPoint",
    "CorrectionType",
    "DMapping",
    "GridState",
    "choose_b",
    "correction_type",
    "map_d_level",
]
