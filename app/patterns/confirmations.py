"""Confirmation evidence for fib_reaction breaks, computed from closed bars only.

Rows are expected in long orientation: for shorts the caller passes mirrored bars, as
fib_reaction already does. Every detector reads only the rows it is given and confirms a
pivot only after its right-hand bars have closed, so no detector looks ahead.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from app.indicators.atr import atr
from app.indicators.macd import macd
from app.indicators.rsi import rsi
from app.strategies.fib_reaction import ConfirmationFlags

PIVOT_SPAN = 2
RSI_PERIOD = 14
DIVERGENCE_LOOKBACK = 60
ATR_PERIOD = 14
SUPPORT_TOLERANCE_ATR = 0.5
VOLUME_POC_LOOKBACK = 100
POC_BINS = 24
DOUBLE_BOTTOM_LOOKBACK = 60


def swing_lows(lows: Sequence[float], span: int = PIVOT_SPAN) -> list[int]:
    """Indices whose low is strictly below the lows of `span` bars on each side."""
    pivots = []
    for p in range(span, len(lows) - span):
        neighbours = [lows[j] for j in range(p - span, p + span + 1) if j != p]
        if all(lows[p] < value for value in neighbours):
            pivots.append(p)
    return pivots


def tolerance(rows: Sequence[Mapping[str, Any]]) -> float | None:
    """Price tolerance in ATR units; shorter histories use the longest ATR they support."""
    if len(rows) < 2:
        return None
    highs = [float(row["high"]) for row in rows]
    lows = [float(row["low"]) for row in rows]
    closes = [float(row["close"]) for row in rows]
    volatility = atr(highs, lows, closes, min(ATR_PERIOD, len(rows) - 1))
    return None if volatility is None else SUPPORT_TOLERANCE_ATR * volatility


def _bullish_momentum_divergence(lows: Sequence[float], values: Sequence[float | None]) -> bool:
    """The latest two confirmed swing lows make a lower low on price with higher momentum."""
    recent = [
        p
        for p in swing_lows(lows)
        if p >= len(lows) - DIVERGENCE_LOOKBACK and values[p] is not None
    ]
    if len(recent) < 2:
        return False
    first, second = recent[-2], recent[-1]
    first_value, second_value = values[first], values[second]
    if first_value is None or second_value is None:
        return False
    return lows[second] < lows[first] and second_value > first_value


def divergence(rows: Sequence[Mapping[str, Any]], rsi_period: int = RSI_PERIOD) -> bool:
    """Bullish divergence on RSI or on the MACD line."""
    closes = [float(row["close"]) for row in rows]
    lows = [float(row["low"]) for row in rows]
    macd_line, _ = macd(closes)
    return _bullish_momentum_divergence(lows, rsi(closes, rsi_period)) or (
        _bullish_momentum_divergence(lows, macd_line)
    )


def volume_poc(rows: Sequence[Mapping[str, Any]], bins: int = POC_BINS) -> float | None:
    """Midpoint of the price bin holding the most volume, bucketed by close."""
    if not rows:
        return None
    lows = [float(row["low"]) for row in rows]
    highs = [float(row["high"]) for row in rows]
    low, high = min(lows), max(highs)
    if high <= low:
        return high
    width = (high - low) / bins
    volumes = [0.0] * bins
    for row in rows:
        index = min(int((float(row["close"]) - low) / width), bins - 1)
        volumes[index] += float(row.get("volume", 0.0))
    best = max(range(bins), key=lambda i: (volumes[i], -i))
    return low + (best + 0.5) * width


def support_levels(rows: Sequence[Mapping[str, Any]]) -> list[float]:
    """Levels a support test may use, all taken from bars before the latest one.

    Earlier confirmed swing lows, horizontal levels (two or more swing lows within tolerance,
    averaged), and the volume POC of the lookback window.
    """
    history = rows[:-1]
    lows = [float(row["low"]) for row in history]
    pivot_prices = [lows[p] for p in swing_lows(lows)]
    levels = list(pivot_prices)
    band = tolerance(rows)
    if band is not None:
        for price in pivot_prices:
            cluster = [other for other in pivot_prices if abs(other - price) <= band]
            if len(cluster) >= 2:
                levels.append(sum(cluster) / len(cluster))
    poc = volume_poc(history[-VOLUME_POC_LOOKBACK:])
    if poc is not None:
        levels.append(poc)
    return levels


def support_test(rows: Sequence[Mapping[str, Any]]) -> bool:
    """The latest closed bar tests a support level and closes back above it."""
    band = tolerance(rows)
    if band is None:
        return False
    last_low, last_close = float(rows[-1]["low"]), float(rows[-1]["close"])
    return any(
        abs(last_low - level) <= band and last_close > level for level in support_levels(rows)
    )


def double_bottom(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Two confirmed swing lows at matching prices, and the latest close above the neckline."""
    band = tolerance(rows)
    if band is None:
        return False
    lows = [float(row["low"]) for row in rows[:-1]]
    highs = [float(row["high"]) for row in rows]
    recent = [p for p in swing_lows(lows) if p >= len(rows) - DOUBLE_BOTTOM_LOOKBACK]
    if len(recent) < 2:
        return False
    first, second = recent[-2], recent[-1]
    if abs(lows[first] - lows[second]) > band or second - first < PIVOT_SPAN + 1:
        return False
    neckline = max(highs[first + 1 : second])
    return float(rows[-1]["close"]) > neckline


def reversal_pattern(rows: Sequence[Mapping[str, Any]]) -> bool:
    """Bullish engulfing, bullish pin bar on the last bar, or a double bottom."""
    if not rows:
        return False
    last = rows[-1]
    open_, high, low, close = (float(last[k]) for k in ("open", "high", "low", "close"))
    body = abs(close - open_)
    lower_wick = min(open_, close) - low
    if body > 0 and lower_wick >= 2 * body and close >= (high + low) / 2:
        return True
    if len(rows) >= 2:
        prev = rows[-2]
        prev_open, prev_close = float(prev["open"]), float(prev["close"])
        if (
            prev_close < prev_open
            and close > open_
            and close > prev_open
            and open_ < prev_close
        ):
            return True
    return double_bottom(rows)


def detect_confirmations(rows: Sequence[Mapping[str, Any]]) -> ConfirmationFlags:
    return ConfirmationFlags(
        divergence=divergence(rows),
        support_test=support_test(rows),
        reversal_pattern=reversal_pattern(rows),
    )
