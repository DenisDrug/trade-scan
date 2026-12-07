import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import httpx
import pytest
from sqlalchemy.orm import Session

import app.backtest.store as store
import app.main as api
from app.backtest.engine import BacktestConfig, BacktestResult, SetupRejection, run_backtest
from app.backtest.store import normalize_symbol, persist_result, run_stored_backtest
from app.db import get_session
from app.models import BacktestRun, BacktestTrade
from app.schemas import BacktestResponse


def hourly(index: int, open_: float, high: float, low: float, close: float) -> dict[str, object]:
    return {
        "timestamp": datetime(2024, 1, 1, tzinfo=UTC) + timedelta(hours=index),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1.0,
    }


def result() -> BacktestResult:
    bars = [
        hourly(0, 100, 120, 100, 120),
        hourly(1, 111.01, 122, 111.01, 122),
        hourly(2, 80, 88, 75, 82),
        hourly(3, 85, 112, 84, 111),
    ]
    config = BacktestConfig(
        symbol="X/Y",
        timeframe="1h",
        strategy="fib_reaction",
        deposit=1000,
        warmup_bars=2,
        fee_rate=0,
        slippage_rate=0,
    )
    return run_backtest(config, {"1h": bars})


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, record: object) -> None:
        self.added.append(record)

    def commit(self) -> None:
        pass

    def refresh(self, _record: object) -> None:
        pass


def test_persist_result_stores_run_trades_and_json_safe_rejections() -> None:
    session = FakeSession()
    backtest = result()
    backtest.rejections.append(
        SetupRejection(time=datetime(2024, 1, 1, 2, tzinfo=UTC), reason="rr_below_minimum", rr=1.5)
    )
    run = persist_result(cast(Session, session), backtest)
    assert run.id is not None
    assert run.symbol == "X/Y"
    assert run.strategy == "fib_reaction"
    assert run.params["bars"] == 4
    assert run.metrics["trades"] == 1
    assert isinstance(json.loads(json.dumps(run.params)), dict)
    assert isinstance(json.loads(json.dumps(run.metrics)), dict)
    assert json.loads(json.dumps(run.rejections)) == [
        {"time": "2024-01-01T02:00:00+00:00", "reason": "rr_below_minimum", "rr": 1.5}
    ]

    trades = [record for record in session.added if isinstance(record, BacktestTrade)]
    assert len(trades) == 1
    assert trades[0].run_id == run.id
    assert trades[0].outcome == "tp"
    assert trades[0].targets == [111.0]
    assert json.loads(json.dumps(trades[0].details))
    assert trades[0].details["legs"][0]["reason"] == "target_1"
    assert isinstance(trades[0].details["legs"][0]["time"], str)


class FakeStoredCandles:
    def __init__(self, records: list[object]) -> None:
        self.records = records
        self.added: list[object] = []

    def scalar(self, _statement: object) -> object:
        return SimpleNamespace(id=1)

    def scalars(self, _statement: object) -> list[object]:
        return self.records

    def add(self, record: object) -> None:
        self.added.append(record)

    def commit(self) -> None:
        pass

    def refresh(self, _record: object) -> None:
        pass


def test_run_stored_backtest_loads_cached_candles_and_persists() -> None:
    rows = [
        SimpleNamespace(**hourly(3, 85, 112, 84, 111)),
        SimpleNamespace(**hourly(2, 80, 88, 75, 82)),
        SimpleNamespace(**hourly(1, 111.01, 122, 111.01, 122)),
        SimpleNamespace(**hourly(0, 100, 120, 100, 120)),
    ]
    session = FakeStoredCandles(rows)
    config = BacktestConfig(
        symbol="BTC/USDT",
        timeframe="1h",
        strategy="fib_reaction",
        deposit=1000,
        warmup_bars=2,
        fee_rate=0,
        slippage_rate=0,
    )
    run = run_stored_backtest(cast(Session, session), config)
    assert run.metrics["trades"] == 1
    assert run.metrics["winrate"] == 1.0
    assert run.symbol == "BTC/USDT"


def test_run_stored_backtest_loads_higher_timeframes_for_fibdiv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    frames: dict[str, list[dict[str, object]]] = {}
    sentinel = object()

    def fake_load(
        _session: object, _symbol: str, timeframe: str, _limit: int = 5000
    ) -> list[dict[str, object]]:
        calls.append(timeframe)
        return [hourly(0, 100, 120, 100, 120), hourly(1, 120, 122, 119, 121)]

    def fake_run(
        _config: BacktestConfig, candles: dict[str, list[dict[str, object]]]
    ) -> object:
        frames.update(candles)
        return sentinel

    monkeypatch.setattr(store, "load_working_candles", fake_load)
    monkeypatch.setattr(store, "run_backtest", fake_run)
    monkeypatch.setattr(store, "persist_result", lambda _session, _result: sentinel)

    config = BacktestConfig(symbol="BTC/USDT", timeframe="1h", strategy="fibdiv")
    assert store.run_stored_backtest(cast(Session, object()), config) is sentinel
    assert calls == ["1h", "1D", "1W", "1M"]
    assert set(frames) == {"1h", "1D", "1W", "1M"}


def test_normalize_symbol_accepts_slash_and_dash_forms() -> None:
    assert normalize_symbol("btc/usdt") == "BTC/USDT"
    assert normalize_symbol("btc-usdt") == "BTC/USDT"


def test_backtest_models_and_migration_are_defined() -> None:
    assert BacktestRun.__tablename__ == "backtest_runs"
    assert BacktestTrade.__tablename__ == "backtest_trades"
    migration = Path("migrations/versions/0006_backtest.py").read_text()
    assert 'revision = "0006_backtest"' in migration
    assert 'down_revision = "0005_news_sentiment"' in migration
    assert '"backtest_runs"' in migration
    assert '"backtest_trades"' in migration
    assert 'sa.ForeignKey("backtest_runs.id", ondelete="CASCADE")' in migration
    assert "ix_backtest_runs_symbol_created_at" in migration


def make_run(
    strategy: str,
    suffix: int,
    created_at: datetime,
    net_pnl: float,
    expectancy_r: float = 0.0,
    trades: int = 1,
) -> BacktestRun:
    return BacktestRun(
        id=UUID(f"00000000-0000-0000-0000-{suffix:012d}"),
        symbol="BTC/USDT",
        timeframe="1h",
        strategy=strategy,
        params={},
        metrics={"trades": trades, "net_pnl": net_pnl, "expectancy_r": expectancy_r},
        rejections=[],
        created_at=created_at,
    )


class FakeScalarsSession:
    def __init__(self, records: list[BacktestRun]) -> None:
        self.records = records

    def scalars(self, _statement: object) -> list[BacktestRun]:
        return self.records


def test_backtest_api_returns_latest_run_per_strategy_and_timeframe() -> None:
    older = make_run("fibdiv", 1, datetime(2024, 1, 1, tzinfo=UTC), 1, 0.5)
    middle = make_run("fib_reaction", 2, datetime(2024, 1, 2, tzinfo=UTC), 2, 1.5)
    newer = make_run("fibdiv", 3, datetime(2024, 1, 3, tzinfo=UTC), 3, 0.3)
    session = FakeScalarsSession([newer, middle, older])
    response = api.backtest("btc/usdt", cast(Session, session))
    assert isinstance(response, BacktestResponse)
    assert response.symbol == "BTC/USDT"
    assert len(response.runs) == 2
    assert response.runs[0].strategy == "fibdiv"
    assert response.runs[0].metrics["net_pnl"] == 3
    assert response.runs[1].strategy == "fib_reaction"
    assert response.best is not None
    assert response.best.strategy == "fib_reaction"
    assert response.selection_metric == "expectancy_r"


def test_backtest_api_returns_empty_list_for_unknown_symbol() -> None:
    response = api.backtest("x/y", cast(Session, FakeScalarsSession([])))
    assert response == BacktestResponse(symbol="X/Y", runs=[], best=None)


def test_backtest_api_best_ignores_runs_without_trades() -> None:
    empty = make_run("fibdiv", 10, datetime(2024, 1, 4, tzinfo=UTC), 0, 99.0, trades=0)
    traded = make_run("fib_reaction", 11, datetime(2024, 1, 5, tzinfo=UTC), 2, 0.5, trades=1)
    response = api.backtest("btc/usdt", cast(Session, FakeScalarsSession([empty, traded])))
    assert response.best is not None
    assert response.best.strategy == "fib_reaction"


def test_backtest_route_accepts_a_raw_slash_symbol() -> None:
    async def run() -> httpx.Response:
        api.app.dependency_overrides[get_session] = lambda: FakeScalarsSession([])
        transport = httpx.ASGITransport(app=api.app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.get("/backtest/BTC/USDT")
        finally:
            api.app.dependency_overrides.clear()

    response = asyncio.run(run())
    assert response.status_code == 200
    assert response.json() == {
        "symbol": "BTC/USDT",
        "runs": [],
        "best": None,
        "selection_metric": "expectancy_r",
    }
