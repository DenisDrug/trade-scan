"""Confirmation evidence for fib_reaction breaks, computed from closed bars only.

Rows are expected in long orientation: for shorts the caller passes mirrored bars, as
fib_reaction already does. Every detector reads only the rows it is given and confirms a
pivot only after its right-hand bars have closed, so no detector looks ahead.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from app.indicators.atr import atr
from app.indicators.rsi import rsi
from app.strategies.fib_reaction import ConfirmationFlags

PIVOT_SPAN = 2
RSI_PERIOD = 14
DIVERGENCE_LOOKBACK = 60
ATR_PERIOD = 14
SUPPORT_TOLERANCE_ATR = 0.5


def swing_lows(lows: Sequence[float], span: int = PIVOT_SPAN) -> list[int]:
    """Indices whose low is strictly below the lows of `span` bars on each side."""
    pivots = []
    for p in range(span, len(lows) - span):
        neighbours = [lows[j] for j in range(p - span, p + span + 1) if j != p]
        if all(lows[p] < value for value in neighbours):
            pivots.append(p)
    return pivots


def divergence(rows: Sequence[Mapping[str, Any]], rsi_period: int = RSI_PERIOD) -> bool:
    """Bullish RSI divergence: the latest two confirmed swing lows make a lower low on price
    while RSI makes a higher low."""
    closes = [float(row["close"]) for row in rows]
    lows = [float(row["low"]) for row in rows]
    values = rsi(closes, rsi_period)
    recent = [p for p in swing_lows(lows) if p >= len(rows) - DIVERGENCE_LOOKBACK]
    if len(recent) < 2:
        return False
    first, second = recent[-2], recent[-1]
    first_rsi, second_rsi = values[first], values[second]
    if first_rsi is None or second_rsi is None:
        return False
    return lows[second] < lows[first] and second_rsi > first_rsi


def support_test(rows: Sequence[Mapping[str, Any]]) -> bool:
    """The latest closed bar tests an earlier confirmed swing low and closes back above it."""
    if len(rows) < 2:
        return False
    highs = [float(row["high"]) for row in rows]
    lows = [float(row["low"]) for row in rows]
    closes = [float(row["close"]) for row in rows]
    # Shorter histories use the longest ATR they can support instead of disabling the test.
    volatility = atr(highs, lows, closes, min(ATR_PERIOD, len(rows) - 1))
    if volatility is None:
        return False
    tolerance = SUPPORT_TOLERANCE_ATR * volatility
    last_low, last_close = lows[-1], closes[-1]
    return any(
        abs(last_low - lows[p]) <= tolerance and last_close > lows[p]
        for p in swing_lows(lows[:-1])
    )


def reversal_pattern(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Bullish engulfing on the last two closed bars, or a bullish pin bar on the last one."""
    if not rows:
        return False
    last = rows[-1]
    open_, high, low, close = (float(last[k]) for k in ("open", "high", "low", "close"))
    body = abs(close - open_)
    lower_wick = min(open_, close) - low
    if body > 0 and lower_wick >= 2 * body and close >= (high + low) / 2:
        return True
    if len(rows) < 2:
        return False
    prev = rows[-2]
    prev_open, prev_close = float(prev["open"]), float(prev["close"])
    return (
        prev_close < prev_open
        and close > open_
        and close > prev_open
        and open_ < prev_close
    )


def detect_confirmations(rows: Sequence[Mapping[str, Any]]) -> ConfirmationFlags:
    return ConfirmationFlags(
        divergence=divergence(rows),
        support_test=support_test(rows),
        reversal_pattern=reversal_pattern(rows),
    )
