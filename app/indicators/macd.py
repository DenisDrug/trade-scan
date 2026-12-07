from collections.abc import Sequence

from app.indicators.ema import ema


def macd(
    closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float | None], list[float | None]]:
    """MACD line (fast EMA minus slow EMA) and its signal EMA; None until both are defined."""
    fast_values = ema(closes, fast)
    slow_values = ema(closes, slow)
    line: list[float | None] = [
        f - s if f is not None and s is not None else None
        for f, s in zip(fast_values, slow_values, strict=True)
    ]
    first = next((i for i, value in enumerate(line) if value is not None), None)
    result_signal: list[float | None] = [None] * len(closes)
    if first is None:
        return line, result_signal
    tail = [value for value in line[first:] if value is not None]
    for offset, value in enumerate(ema(tail, signal)):
        result_signal[first + offset] = value
    return line, result_signal
