"""Deterministic, indicator-free core for the Fib Reaction strategy."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.risk.engine import evaluate_risk
from app.strategies.contracts import StrategySignal

LEVELS = (0, 0.236, 0.382, 0.5, 0.618, 0.786, 1, 1.618, 2)
ENTRIES = ((0.382, 0.236), (0.5, 0.382), (0.618, 0.5))


@dataclass(frozen=True)
class ConfirmationFlags:
    """Externally computed confirmations; this strategy never synthesizes them."""

    divergence: bool = False
    support_test: bool = False
    reversal_pattern: bool = False

    def count(self) -> int:
        return sum((self.divergence, self.support_test, self.reversal_pattern))


def levels(start: float, high: float) -> dict[float, float]:
    if high <= start:
        raise ValueError("impulse high must exceed its start")
    distance = high - start
    return {ratio: high - distance * ratio for ratio in LEVELS}


def impulse_pairs(candles: Sequence[Mapping[str, Any]]) -> list[tuple[int, int]]:
    """Find upward pairs whose second candle stays above the first impulse's 0.5."""
    pairs = []
    for i in range(len(candles) - 1):
        first, second = candles[i], candles[i + 1]
        start = float(first["low"])
        high = max(float(first["high"]), float(second["high"]))
        if float(second["high"]) > float(first["high"]):
            if float(second["low"]) > high - (high - start) * 0.5:
                pairs.append((i, i + 1))
    return pairs


def analyze(
    *,
    symbol: str,
    timeframe: str,
    candles: Mapping[str, Sequence[Mapping[str, Any]]],
    deposit: float | None,
    risk_pct: float,
    shorts_enabled: bool = False,
    confirmations: ConfirmationFlags | None = None,
    confirmation_provider: Callable[[Sequence[Mapping[str, Any]]], ConfirmationFlags] | None = None,
    min_rr: float = 3.0,
    break_confirmations_required: int = 1,
    sl_buffer_atr: float = 0.1,
    now: Any = None,
) -> dict[str, Any]:
    del symbol, now
    if break_confirmations_required < 1:
        raise ValueError("break_confirmations_required must be at least one")
    rows = candles.get(timeframe, ())
    source_rows: Sequence[Mapping[str, Any]] = rows
    direction: Literal["long", "short"] = "long"
    pairs = impulse_pairs(rows)
    if shorts_enabled:
        mirrored = [
            {
                **row,
                "open": -float(row["close"]),
                "close": -float(row["open"]),
                "high": -float(row["low"]),
                "low": -float(row["high"]),
            }
            for row in rows
        ]
        short_pairs = impulse_pairs(mirrored)
        if short_pairs and (not pairs or short_pairs[-1][1] >= pairs[-1][1]):
            source_rows, pairs, direction = mirrored, short_pairs, "short"
    if len(source_rows) < 2 or not pairs:
        return _none(timeframe, "impulse_unavailable", {"shorts_enabled": shorts_enabled})

    first, end = pairs[-1]
    start = float(source_rows[first]["low"])
    high = max(float(row["high"]) for row in source_rows[first : end + 1])
    grid = levels(start, high)
    consumed: set[float] = set()
    entry_history: list[float] = []
    candidate: tuple[float, float, dict[float, float]] | None = None
    for row in source_rows[end + 1 :]:
        low, candle_high = float(row["low"]), float(row["high"])
        if candle_high > high:
            high = candle_high
            grid = levels(start, high)
            consumed.clear()
            entry_history.clear()
            candidate = None
        for entry_level, target_level in ENTRIES:
            if entry_level not in consumed and low <= grid[entry_level] <= candle_high:
                consumed.add(entry_level)
                entry_history.append(entry_level)
                candidate = (entry_level, target_level, dict(grid))
        if low <= grid[0.5]:
            break

    if confirmation_provider is not None:
        flags = confirmation_provider(source_rows)
    else:
        flags = confirmations or ConfirmationFlags()
    last = source_rows[-1]
    if float(last["low"]) <= grid[2] and float(last["high"]) >= grid[1.618]:
        if flags.count() < break_confirmations_required:
            return _none(
                timeframe,
                "break_confirmation_required",
                {"confirmations": flags.count(), "required": break_confirmations_required},
            )
        entry = float(last.get("close", grid[1.618]))
        target = grid[0.5]
        stop = grid[2] - (sl_buffer_atr * (high - start))
        return _risk_trade(
            timeframe, direction, entry, stop, target, min_rr, deposit, risk_pct, "break", grid
        )

    if candidate is None:
        return _none(timeframe, "no_entry", {"shorts_enabled": shorts_enabled, "levels": grid})
    entry_level, target_level, entry_grid = candidate
    entry, target = entry_grid[entry_level], entry_grid[target_level]
    stop = entry_grid[1] - sl_buffer_atr * (high - start)
    return _risk_trade(
        timeframe,
        direction,
        entry,
        stop,
        target,
        min_rr,
        deposit,
        risk_pct,
        f"level_{entry_level}",
        entry_grid,
        {
            "entry_level": entry_level,
            "target_level": target_level,
            "entry_history": entry_history,
        },
    )


def _risk_trade(
    timeframe: str,
    direction: Literal["long", "short"],
    entry: float,
    stop: float,
    target: float,
    min_rr: float,
    deposit: float | None,
    risk_pct: float,
    mode: str,
    grid: dict[float, float],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if deposit is None:
        return _none(timeframe, "deposit_required")
    if direction == "short":
        entry, stop, target = -entry, -stop, -target
        grid = {ratio: -price for ratio, price in grid.items()}
    result = evaluate_risk(
        direction=direction,
        entry=entry,
        stop=stop,
        final_target=target,
        deposit=deposit,
        risk_pct=risk_pct,
        min_rr=min_rr,
    )
    if not result.accepted:
        return _none(
            timeframe,
            result.reason or "risk_rejected",
            {"rr": result.rr, **(extra or {})},
        )
    signal = StrategySignal(
        "fib_reaction",
        direction,
        entry,
        stop,
        [target],
        0.5,
        [f"fib_reaction_{mode}"],
        timeframe=timeframe,
        metadata={"grid": grid, "mode": mode, **(extra or {})},
    )
    return {
        "status": "trade",
        "strategy": "fib_reaction",
        "reason": None,
        "trade": signal.__dict__,
        "signal": signal.__dict__,
        "risk": {"accepted": True, "rr": result.rr},
        "disclaimer": "Not financial advice.",
    }


def _none(timeframe: str, reason: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    signal = StrategySignal(
        "fib_reaction", "none", None, None, timeframe=timeframe,
        reasons=[reason], metadata=metadata or {},
    )
    return {
        "status": "no_trade", "strategy": "fib_reaction", "reason": reason,
        "trade": None, "signal": signal.__dict__, "risk": None,
        "disclaimer": "Not financial advice.",
    }
