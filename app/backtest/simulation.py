"""Forward trade simulation with fees, slippage, and FibDiv Save semantics.

Signals are produced at a closed bar. The simulated fill is the next bar's open, which avoids
using the signal bar's close as an executable price. Within a bar the stop is checked before any
target, so a bar that spans both levels is booked as a loss rather than the better outcome.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

Direction = Literal["long", "short"]


@dataclass(frozen=True)
class TradeSignal:
    """A strategy signal reduced to the levels needed for simulation."""

    direction: Direction
    entry: float
    stop: float
    targets: tuple[float, ...]
    fractions: tuple[float, ...] | None = None
    move_stop_to_breakeven: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def key(self) -> tuple[object, ...]:
        """Stable identity used to avoid booking the same setup on consecutive signals."""
        return (
            self.direction,
            round(self.entry, 8),
            round(self.stop, 8),
            tuple(round(target, 8) for target in self.targets),
        )


@dataclass(frozen=True)
class SimulatedTrade:
    direction: Direction
    entry_index: int
    exit_index: int
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    stop: float
    targets: tuple[float, ...]
    position_size: float
    r_multiple: float
    pnl: float
    outcome: str
    legs: tuple[dict[str, Any], ...]
    metadata: dict[str, Any] = field(default_factory=dict)


def _timestamp(row: Mapping[str, Any]) -> datetime | None:
    value = row.get("timestamp")
    return value if isinstance(value, datetime) else None


def _exit_fill(raw_price: float, direction: int, slippage_rate: float) -> float:
    return raw_price * (1 - direction * slippage_rate)


def _fractions(signal: TradeSignal) -> tuple[float, ...] | None:
    count = len(signal.targets)
    if signal.fractions is not None and len(signal.fractions) == count:
        values = tuple(float(value) for value in signal.fractions)
        total = sum(values)
        if total > 0 and all(value > 0 for value in values):
            return tuple(value / total for value in values)
    if count == 0:
        return None
    return tuple(1 / count for _ in range(count))


def simulate_trade(
    *,
    signal: TradeSignal,
    bars: Sequence[Mapping[str, Any]],
    signal_index: int,
    deposit: float,
    risk_pct: float,
    fee_rate: float,
    slippage_rate: float,
) -> SimulatedTrade | None:
    """Enter at the next open and walk forward until all targets or the stop are hit.

    Returns None when there is no next bar or when the next open already invalidates the
    setup (gap through the stop or past the final target).
    """
    entry_index = signal_index + 1
    if entry_index >= len(bars) or not signal.targets:
        return None
    direction = 1 if signal.direction == "long" else -1
    entry_bar = bars[entry_index]
    entry_time = _timestamp(entry_bar)
    if entry_time is None:
        return None
    entry_price = float(entry_bar["open"]) * (1 + direction * slippage_rate)
    if direction > 0:
        if entry_price <= signal.stop or any(target <= entry_price for target in signal.targets):
            return None
    elif entry_price >= signal.stop or any(target >= entry_price for target in signal.targets):
        return None

    fractions = _fractions(signal)
    stop_distance = abs(entry_price - signal.stop)
    if fractions is None or stop_distance == 0:
        return None
    risk_amount = deposit * risk_pct
    cost_per_unit = entry_price * (fee_rate * 2 + slippage_rate * 2)
    position_size = risk_amount / (stop_distance + cost_per_unit)
    if position_size <= 0:
        return None

    remaining = 1.0
    stop_price = signal.stop
    target_index = 0
    fees = entry_price * position_size * fee_rate
    legs: list[dict[str, Any]] = []
    outcome = "end_of_data"
    exit_index = entry_index
    exit_time = entry_time
    closed = False

    for index in range(entry_index, len(bars)):
        row = bars[index]
        open_price = float(row["open"])
        high, low = float(row["high"]), float(row["low"])
        row_time = _timestamp(row)
        if row_time is None:
            return None
        exit_index, exit_time = index, row_time
        stop_hit = low <= stop_price if direction > 0 else high >= stop_price
        if stop_hit:
            trigger = stop_price
            if direction > 0 and open_price <= stop_price:
                trigger = open_price
            if direction < 0 and open_price >= stop_price:
                trigger = open_price
            fill = _exit_fill(trigger, direction, slippage_rate)
            legs.append(
                {
                    "fraction": remaining,
                    "price": fill,
                    "time": row_time,
                    "reason": "breakeven" if stop_price == entry_price else "stop",
                }
            )
            fees += fill * position_size * remaining * fee_rate
            remaining = 0.0
            outcome = (
                "breakeven"
                if target_index > 0 and stop_price == entry_price
                else ("sl_after_partial" if target_index > 0 else "sl")
            )
            closed = True
            break

        while target_index < len(signal.targets):
            target = signal.targets[target_index]
            reached = high >= target if direction > 0 else low <= target
            if not reached:
                break
            trigger = target
            if direction > 0 and open_price >= target:
                trigger = open_price
            if direction < 0 and open_price <= target:
                trigger = open_price
            fill = _exit_fill(trigger, direction, slippage_rate)
            fraction = min(fractions[target_index], remaining)
            legs.append(
                {
                    "fraction": fraction,
                    "price": fill,
                    "time": row_time,
                    "reason": f"target_{target_index + 1}",
                }
            )
            fees += fill * position_size * fraction * fee_rate
            remaining -= fraction
            target_index += 1
            if (
                target_index == 1
                and signal.move_stop_to_breakeven
                and remaining > 1e-12
            ):
                stop_price = entry_price
            if remaining <= 1e-12:
                remaining = 0.0
                outcome = "tp"
                closed = True
                break
        if closed:
            break

    if not closed:
        last = bars[-1]
        last_time = _timestamp(last)
        if last_time is None:
            return None
        fill = _exit_fill(float(last["close"]), direction, slippage_rate)
        legs.append(
            {
                "fraction": remaining,
                "price": fill,
                "time": last_time,
                "reason": "end_of_data",
            }
        )
        fees += fill * position_size * remaining * fee_rate
        remaining = 0.0
        exit_index, exit_time = len(bars) - 1, last_time
        outcome = "end_of_data"

    exited = sum(float(leg["fraction"]) for leg in legs)
    if exited <= 0:
        return None
    exit_price = sum(float(leg["fraction"]) * float(leg["price"]) for leg in legs) / exited
    gross = sum(
        float(leg["fraction"]) * position_size * direction * (float(leg["price"]) - entry_price)
        for leg in legs
    )
    pnl = gross - fees
    return SimulatedTrade(
        direction=signal.direction,
        entry_index=entry_index,
        exit_index=exit_index,
        entry_time=entry_time,
        exit_time=exit_time,
        entry_price=entry_price,
        exit_price=exit_price,
        stop=signal.stop,
        targets=signal.targets,
        position_size=position_size,
        r_multiple=pnl / risk_amount,
        pnl=pnl,
        outcome=outcome,
        legs=tuple(legs),
        metadata=dict(signal.metadata),
    )
