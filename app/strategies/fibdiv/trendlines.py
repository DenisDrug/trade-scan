"""Monthly convex-envelope rays and daily wick constraints."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from .trend import Candle, Direction, Extremum


@dataclass(frozen=True)
class Ray:
    a: Extremum
    b: Extremum
    direction: Direction
    kind: Literal["outer", "inner"]

    def value_at(self, index: float) -> float:
        if self.a.index == self.b.index:
            return self.b.price
        return self.a.price + (self.b.price - self.a.price) * (
            (index - self.a.index) / (self.b.index - self.a.index)
        )


def _confirmation_index(
    candles: Sequence[Candle],
    position: int,
    kind: Literal["low", "high"],
    as_of_index: int,
) -> int | None:
    """Confirm a pivot with the three-candle rule, without look-ahead.

    A low is valid when the next candle does not undercut it, no later candle
    undercuts it before confirmation, and a candle then trades above the next
    candle's high. The mirror rule applies to a high. The returned index is the
    candle that confirms the pivot.
    """
    if position + 1 >= len(candles):
        return None
    pivot, second = candles[position], candles[position + 1]
    if second.index > as_of_index:
        return None
    if kind == "low":
        if second.low < pivot.low:
            return None
        for bar in candles[position + 2 :]:
            if bar.index > as_of_index:
                break
            if bar.low < pivot.low:
                return None
            if bar.high > second.high:
                return bar.index
        return None
    if second.high > pivot.high:
        return None
    for bar in candles[position + 2 :]:
        if bar.index > as_of_index:
            break
        if bar.high > pivot.high:
            return None
        if bar.low < second.low:
            return bar.index
    return None


def _envelope(
    candles: Sequence[Candle], kind: Literal["low", "high"], direction: Direction
) -> list[Extremum]:
    """Lower/upper convex hull over every wick in the causal window."""
    # The lower/upper hull discards interior points and keeps the earliest point
    # of a collinear run. Keeping the earlier anchor means an already confirmed B
    # does not disappear when later wicks extend the same support/resistance line.
    hull: list[Extremum] = []
    for candle in candles:
        point = Extremum(candle.index, candle.low if kind == "low" else candle.high, kind)
        collinear = False
        while len(hull) >= 2:
            p, q = hull[-2:]
            cross = (q.index - p.index) * (point.price - q.price) - (q.price - p.price) * (
                point.index - q.index
            )
            if cross == 0:
                collinear = True
                break
            if (direction == Direction.UP and cross < 0) or (
                direction == Direction.DOWN and cross > 0
            ):
                hull.pop()
            else:
                break
        if not collinear:
            hull.append(point)
    return hull


def build_rays(
    candles: Sequence[Candle],
    extrema: Sequence[Extremum],
    direction: Direction,
    as_of_index: int,
    start_index: int | None = None,
) -> list[Ray]:
    """Build the current trend's envelope from all wicks, gated by confirmed B pivots."""
    candles = [c for c in candles if c.index <= as_of_index]
    if len(candles) < 2:
        return []
    kind: Literal["low", "high"] = "low" if direction == Direction.UP else "high"
    positions = {candle.index: position for position, candle in enumerate(candles)}
    known = {
        (point.index, point.price): point
        for point in extrema
        if point.index <= as_of_index
        and point.kind == kind
        and point.confirmed
        and point.confirmation_index is not None
        and point.confirmation_index <= as_of_index
    }
    # A is the start of the current move, passed by the trend automaton. Anchoring
    # on the whole loaded history would put A in an old move and usually leave it
    # unmappable to the shorter daily window. A later wick that undercuts A resets
    # the hull, matching the stale-ray rule.
    if start_index is not None:
        if start_index not in positions:
            return []
        start = positions[start_index]
    elif direction == Direction.UP:
        start = min(range(len(candles)), key=lambda i: (candles[i].low, candles[i].index))
    else:
        start = max(range(len(candles)), key=lambda i: (candles[i].high, -candles[i].index))
    hull = _envelope(candles[start:], kind, direction)

    def anchor(point: Extremum) -> Extremum | None:
        matched = known.get((point.index, point.price))
        if matched is not None:
            return matched
        position = positions[point.index]
        confirmation = _confirmation_index(candles, position, kind, as_of_index)
        if confirmation is None:
            return None
        return Extremum(point.index, point.price, kind, True, confirmation)

    rays: list[Ray] = []
    for left, right in zip(hull, hull[1:], strict=False):
        if right.index <= left.index:
            continue
        # The spec gates an IT on a confirmed B. A may be the raw global extreme
        # or the previous confirmed B; its own confirmation is not required.
        right_point = anchor(right)
        if right_point is None:
            continue
        left_point = known.get((left.index, left.price)) or Extremum(
            left.index, left.price, kind, True, left.index
        )
        rays.append(Ray(left_point, right_point, direction, "outer" if not rays else "inner"))
    return rays


def _ray_clear(ray: Ray, candles: Sequence[Candle]) -> bool:
    for bar in candles:
        if ray.a.index <= bar.index <= ray.b.index:
            value = ray.value_at(bar.index)
            if ray.direction == Direction.UP and value > bar.low:
                return False
            if ray.direction == Direction.DOWN and value < bar.high:
                return False
    return True


def daily_adjust(rays: Sequence[Ray], daily: Sequence[Candle], as_of_index: int) -> list[Ray]:
    """Minimally move A through available candles; drop conflicts and duplicate B months."""
    # Candle indices are shared across timeframe rows. Anchor lookup is exact;
    # month IDs come from the matching daily candle, never inferred from dates.
    daily = [c for c in daily if c.index <= as_of_index]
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
    result: list[Ray] = []
    used_b_months: set[int] = set()
    months = {c.index: c.month for c in daily}
    for ray in rays:
        b_month = months.get(ray.b.index)
        if b_month is not None and b_month in used_b_months:
            continue
        # Keep the source anchor when its ray already clears the daily candles.
        # Moving A to the nearest daily candle unconditionally changes the ray
        # identity on every replay and prevents ITEventTracker from confirming
        # a causal breakout across multiple daily closes.
        adjusted = ray if ray.a.index < ray.b.index and _ray_clear(ray, daily) else None
        candidates = [c for c in daily if c.index < ray.b.index]
        candidates.sort(key=lambda c: (abs(c.index - ray.a.index), c.index))
        if adjusted is None:
            for c in candidates:
                point = Extremum(
                    c.index,
                    c.low if ray.direction == Direction.UP else c.high,
                    "low" if ray.direction == Direction.UP else "high",
                )
                trial = Ray(point, ray.b, ray.direction, ray.kind)
                if _ray_clear(trial, daily):
                    adjusted = trial
                    break
        if adjusted:
            result.append(adjusted)
            if b_month is not None:
                used_b_months.add(b_month)
    return result
