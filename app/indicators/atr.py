from collections.abc import Sequence


def atr(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> float | None:
    """Simple mean of the latest period true ranges; requires period + 1 closes."""
    if period < 1 or len(highs) != len(lows) or len(lows) != len(closes) or len(closes) <= period:
        return None
    ranges = [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, len(closes))
    ]
    return sum(ranges[-period:]) / period
