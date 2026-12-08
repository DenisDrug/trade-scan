"""Single-slot backtest job state shared by the API and the worker."""

import json
from typing import Any

from app.config import settings

BACKTEST_SYMBOLS = ("BTC/USDT", "BNB/USDT", "SOL/USDT", "LINK/USDT", "TON/USDT")
BACKTEST_TIMEFRAMES = ("1h", "1D", "1W")
BACKTEST_STRATEGIES = ("fibdiv", "fib_reaction")
BACKTEST_DEPOSIT = 10_000.0
BACKTEST_RISK_PCT = 0.01
BACKTEST_CANDLE_LIMIT = 5000
BACKTEST_WALK_FORWARD_FOLDS = 3
JOB_KEY = "backtest:job"
LOCK_KEY = "backtest:lock"


def lock_ttl_seconds() -> int:
    return settings.backtest_job_timeout_seconds + 60


async def acquire_lock(redis: Any, job_id: str) -> bool:
    return bool(await redis.set(LOCK_KEY, job_id, nx=True, ex=lock_ttl_seconds()))


async def release_lock(redis: Any, job_id: str) -> None:
    current = await redis.get(LOCK_KEY)
    if current is not None and current.decode() == job_id:
        await redis.delete(LOCK_KEY)


async def write_status(redis: Any, status: dict[str, Any]) -> None:
    await redis.set(JOB_KEY, json.dumps(status))


async def read_status(redis: Any) -> dict[str, Any] | None:
    raw = await redis.get(JOB_KEY)
    if raw is None:
        return None
    loaded: dict[str, Any] = json.loads(raw)
    return loaded
