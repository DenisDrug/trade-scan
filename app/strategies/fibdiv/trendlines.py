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


def build_rays(
    candles: Sequence[Candle], extrema: Sequence[Extremum], direction: Direction, as_of_index: int
) -> list[Ray]:
    """Build rays using only closed candles and confirmed pivots through ``as_of_index``."""
    candles = [c for c in candles if c.index <= as_of_index]
    kind: Literal["low", "high"] = "low" if direction == Direction.UP else "high"
    pivots = sorted(
        (
            p
            for p in extrema
            if p.index <= as_of_index
            and p.confirmed
            and p.confirmation_index is not None
            and p.confirmation_index <= as_of_index
            and p.kind == kind
        ),
        key=lambda p: p.index,
    )
    # The lower/upper hull discards interior or collinear middle points, retaining
    # the earlier point on a tie. For a lower hull cross <= 0; upper hull >= 0.
    hull: list[Extremum] = []
    for point in pivots:
        if hull and point.index <= hull[-1].index:
            continue
        while len(hull) >= 2:
            p, q = hull[-2:]
            cross = (q.index - p.index) * (point.price - q.price) - (q.price - p.price) * (
                point.index - q.index
            )
            if (direction == Direction.UP and cross <= 0) or (
                direction == Direction.DOWN and cross >= 0
            ):
                hull.pop()
            else:
                break
        hull.append(point)
    rays: list[Ray] = []
    for left, right in zip(hull, hull[1:], strict=False):
        if right.index <= left.index:
            continue
        candidate = Ray(left, right, direction, "outer" if not rays else "inner")
        segment = [c for c in candles if left.index <= c.index <= right.index]
        # Supporting lower/upper edges may touch wick boundaries, never cross them.
        clear = all(
            candidate.value_at(c.index) <= c.low
            if direction == Direction.UP
            else candidate.value_at(c.index) >= c.high
            for c in segment
        )
        if clear:
            rays.append(candidate)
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
