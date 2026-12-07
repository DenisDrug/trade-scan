"""Timeframe arithmetic and OHLCV aggregation used by the backtest engine.

Timestamps are bar-open times in UTC, matching the exchange and storage convention. A bar is
closed only after `bar_close(timestamp, timeframe)`, so a partially built daily or weekly bar
never enters a strategy decision.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
    "1w": 604800,
}
MONTH_TIMEFRAMES = frozenset({"1M", "1mo"})


def _utc(timestamp: datetime) -> datetime:
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)


def is_month(timeframe: str) -> bool:
    return timeframe in MONTH_TIMEFRAMES


def bar_seconds(timeframe: str) -> int | None:
    """Seconds in a bar, or None for a calendar month."""
    if is_month(timeframe):
        return None
    return TIMEFRAME_SECONDS.get(timeframe.lower())


def bar_close(timestamp: datetime, timeframe: str) -> datetime:
    """UTC time at which a bar that started at `timestamp` is complete."""
    start = _utc(timestamp)
    if is_month(timeframe):
        year = start.year + (start.month == 12)
        month = 1 if start.month == 12 else start.month + 1
        return start.replace(
            year=year, month=month, day=1, hour=0, minute=0, second=0, microsecond=0
        )
    seconds = bar_seconds(timeframe)
    if seconds is None:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    return start + timedelta(seconds=seconds)


def _bucket(timestamp: datetime, timeframe: str) -> datetime:
    start = _utc(timestamp)
    if is_month(timeframe):
        return start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    seconds = bar_seconds(timeframe)
    if seconds is None:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    lowered = timeframe.lower()
    if lowered == "1w":
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight - timedelta(days=midnight.weekday())
    if lowered == "1d":
        return start.replace(hour=0, minute=0, second=0, microsecond=0)
    epoch = int(start.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, tz=UTC)


def can_resample(source: str, target: str) -> bool:
    if is_month(target):
        return not is_month(source)
    source_seconds, target_seconds = bar_seconds(source), bar_seconds(target)
    return (
        source_seconds is not None
        and target_seconds is not None
        and target_seconds > source_seconds
        and target_seconds % source_seconds == 0
    )


def resample(
    rows: Sequence[Mapping[str, Any]], source_timeframe: str, target_timeframe: str
) -> list[dict[str, Any]]:
    """Aggregate OHLCV bars upward, keeping the first bar time as the bucket timestamp.

    The final bucket may be partial; callers exclude it until `bar_close` has passed.
    """
    if not can_resample(source_timeframe, target_timeframe):
        raise ValueError(f"cannot resample {source_timeframe} into {target_timeframe}")
    aggregated: dict[datetime, dict[str, Any]] = {}
    order: list[datetime] = []
    for row in sorted(rows, key=lambda item: _utc(item["timestamp"])):
        bucket = _bucket(row["timestamp"], target_timeframe)
        volume = float(row.get("volume", 0.0))
        record = aggregated.get(bucket)
        if record is None:
            order.append(bucket)
            aggregated[bucket] = {
                "timestamp": bucket,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": volume,
            }
            continue
        record["high"] = max(record["high"], float(row["high"]))
        record["low"] = min(record["low"], float(row["low"]))
        record["close"] = float(row["close"])
        record["volume"] += volume
    return [aggregated[bucket] for bucket in order]
