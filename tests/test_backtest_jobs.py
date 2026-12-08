import asyncio
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest

import app.main as api
import app.worker as worker
from app.backtest import jobs
from app.config import settings


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}
        self.enqueued: list[tuple[str, tuple[Any, ...]]] = []
        self.fail_enqueue = False

    async def set(
        self, key: str, value: str, nx: bool = False, ex: int | None = None
    ) -> bool | None:
        if nx and key in self.values:
            return None
        self.values[key] = value.encode()
        return True

    async def get(self, key: str) -> bytes | None:
        return self.values.get(key)

    async def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0

    async def enqueue_job(self, name: str, *args: Any) -> None:
        if self.fail_enqueue:
            raise OSError("redis down")
        self.enqueued.append((name, args))


class FakeSession:
    def __enter__(self) -> object:
        return object()

    def __exit__(self, *_: object) -> None:
        return None


def post_job(redis: FakeRedis, body: dict[str, str]) -> httpx.Response:
    async def run() -> httpx.Response:
        api.app.state.arq_pool = redis
        transport = httpx.ASGITransport(app=api.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post("/backtest/jobs", json=body)

    return asyncio.run(run())


def get_current(redis: FakeRedis) -> httpx.Response:
    async def run() -> httpx.Response:
        api.app.state.arq_pool = redis
        transport = httpx.ASGITransport(app=api.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/backtest/jobs/current")

    return asyncio.run(run())


VALID = {"symbol": "btc-usdt", "timeframe": "1h", "strategy": "fibdiv"}


def test_start_job_queues_a_worker_task_and_takes_the_lock() -> None:
    redis = FakeRedis()
    response = post_job(redis, VALID)
    assert response.status_code == 202
    body = response.json()
    assert body["state"] == "queued"
    assert body["symbol"] == "BTC/USDT"
    assert jobs.LOCK_KEY in redis.values
    name, args = redis.enqueued[0]
    assert name == "run_backtest_job"
    assert args[0] == body["id"]
    assert args[1:4] == ("BTC/USDT", "1h", "fibdiv")


def test_second_start_is_rejected_while_a_job_holds_the_lock() -> None:
    redis = FakeRedis()
    assert post_job(redis, VALID).status_code == 202
    response = post_job(redis, VALID)
    assert response.status_code == 409
    assert len(redis.enqueued) == 1


def test_start_rejects_symbols_and_timeframes_outside_the_whitelist() -> None:
    redis = FakeRedis()
    assert post_job(redis, {**VALID, "symbol": "DOGE/USDT"}).status_code == 422
    assert post_job(redis, {**VALID, "timeframe": "5m"}).status_code == 422
    assert post_job(redis, {**VALID, "strategy": "other"}).status_code == 422
    assert redis.enqueued == []


def test_failed_enqueue_releases_the_lock_and_reports_failure() -> None:
    redis = FakeRedis()
    redis.fail_enqueue = True
    assert post_job(redis, VALID).status_code == 503
    assert jobs.LOCK_KEY not in redis.values
    status = json.loads(redis.values[jobs.JOB_KEY])
    assert status["state"] == "failed"
    assert status["error"] == "worker_queue_unavailable"


def test_current_job_route_is_not_the_symbol_history_route() -> None:
    redis = FakeRedis()
    assert get_current(redis).json() == {"state": "idle"}
    post_job(redis, VALID)
    current = get_current(redis).json()
    assert current["state"] == "queued"
    assert "runs" not in current


def test_worker_completes_job_stores_run_and_releases_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = FakeRedis()
    redis.values[jobs.LOCK_KEY] = b"job-1"
    run_id = UUID("00000000-0000-0000-0000-000000000042")
    seen: dict[str, Any] = {}

    def fake_run(_session: object, config: Any, candle_limit: int) -> object:
        seen["config"] = config
        seen["limit"] = candle_limit
        return SimpleNamespace(id=run_id)

    monkeypatch.setattr(worker, "SessionLocal", FakeSession)
    monkeypatch.setattr(worker, "run_stored_backtest", fake_run)
    asyncio.run(
        worker.run_backtest_job(
            {"redis": redis}, "job-1", "BTC/USDT", "1h", "fibdiv", "2026-12-08T10:00:00+00:00"
        )
    )

    status = json.loads(redis.values[jobs.JOB_KEY])
    assert status["state"] == "completed"
    assert status["run_id"] == str(run_id)
    assert status["finished_at"] is not None
    assert seen["limit"] == jobs.BACKTEST_CANDLE_LIMIT
    assert seen["config"].walk_forward_folds == jobs.BACKTEST_WALK_FORWARD_FOLDS
    assert jobs.LOCK_KEY not in redis.values


def test_worker_failure_is_reported_and_releases_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = FakeRedis()
    redis.values[jobs.LOCK_KEY] = b"job-2"

    def boom(_session: object, _config: Any, candle_limit: int) -> object:
        raise ValueError("insufficient_candles")

    monkeypatch.setattr(worker, "SessionLocal", FakeSession)
    monkeypatch.setattr(worker, "run_stored_backtest", boom)
    asyncio.run(
        worker.run_backtest_job(
            {"redis": redis}, "job-2", "BTC/USDT", "1h", "fib_reaction", "2026-12-08T10:00:00+00:00"
        )
    )

    status = json.loads(redis.values[jobs.JOB_KEY])
    assert status["state"] == "failed"
    assert status["error"] == "ValueError"
    assert jobs.LOCK_KEY not in redis.values


def test_worker_timeout_is_set_for_backtests_only() -> None:
    backtest = [
        f for f in worker.WorkerSettings.functions if getattr(f, "name", "") == "run_backtest_job"
    ]
    assert backtest and backtest[0].timeout_s == settings.backtest_job_timeout_seconds
