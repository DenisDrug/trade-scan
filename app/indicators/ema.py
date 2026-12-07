from collections.abc import Sequence


def ema(values: Sequence[float], period: int) -> list[float | None]:
    """Exponential moving average seeded by the simple mean of the first period values."""
    if period < 1:
        raise ValueError("period must be at least 1")
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result
    alpha = 2 / (period + 1)
    current = sum(values[:period]) / period
    result[period - 1] = current
    for i in range(period, len(values)):
        current = alpha * values[i] + (1 - alpha) * current
        result[i] = current
    return result
