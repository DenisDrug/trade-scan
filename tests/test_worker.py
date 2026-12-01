import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

import app.worker as worker
from app.worker import _timeframes


def test_worker_deduplicates_required_timeframes() -> None:
    assert _timeframes("1D") == ["1D", "1M", "1W"]
    assert _timeframes("1W") == ["1W", "1M", "1D"]


def test_worker_persists_closed_only_and_completes_no_trade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    analysis = type(
        "AnalysisRow",
        (),
        {
            "symbol": "BTC/USDT",
            "timeframe": "1H",
            "deposit": 1000,
            "risk_pct": 0.01,
            "save": True,
            "status": "queued",
            "result": None,
            "error": None,
        },
    )()

    class FakeSession:
        added: list[object] = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, model, _id):
            return analysis

        def scalar(self, _query):
            return None

        def scalars(self, _query):
            return []

        def add(self, row):
            self.added.append(row)

        def commit(self):
            pass

        def refresh(self, row):
            row.id = 1

        def rollback(self):
            pass

    session = FakeSession()

    class Provider:
        def fetch_ohlcv(self, _symbol, timeframe, _since, _limit):
            start = now - timedelta(days=45 if timeframe == "1M" else 14)
            closed = {
                "timestamp": start,
                "open": 10,
                "high": 12,
                "low": 9,
                "close": 11,
                "volume": 1,
            }
            open_row = dict(closed, timestamp=now.replace(minute=0, second=0, microsecond=0))
            return [closed, dict(closed), open_row]

    monkeypatch.setattr(worker, "SessionLocal", lambda: session)
    monkeypatch.setattr(worker, "CCXTProvider", Provider)
    analyze_kwargs = {}

    def fake_analyze(**kwargs):
        analyze_kwargs.update(kwargs)
        return {"status": "no_trade", "trade": None}

    monkeypatch.setattr(worker, "analyze", fake_analyze)
    asyncio.run(worker.run_analysis({}, str(uuid4())))
    assert analysis.status == "completed"
    assert analysis.result == {"status": "no_trade", "trade": None}
    assert analyze_kwargs["save"] is True
    persisted = [row for row in session.added if isinstance(row, worker.Candle)]
    assert len(persisted) == 4
    assert len({(row.timeframe, row.timestamp) for row in persisted}) == len(persisted)
    assert all(row.timestamp < now.replace(minute=0, second=0, microsecond=0) for row in persisted)
