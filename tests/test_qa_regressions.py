from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Candle
from app.providers import ccxt_provider
from app.worker import count_available_candles


def test_candle_count_includes_existing_rows_on_repeat_analysis() -> None:
    engine = create_engine("sqlite://")
    Candle.__table__.create(engine)
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as session:
        session.add_all(
            [
                Candle(
                    symbol_id=7,
                    timeframe="1h",
                    timestamp=timestamp.replace(hour=hour),
                    open=1,
                    high=2,
                    low=1,
                    close=2,
                    volume=3,
                )
                for hour in range(3)
            ]
        )
        session.commit()

        # A repeat analysis with no newly fetched candles still reports all DB rows.
        assert count_available_candles(session, 7, "1h") == 3


def test_empty_ohlcv_falls_back_to_next_exchange(monkeypatch) -> None:
    calls: list[str] = []

    class EmptyExchange:
        id = "empty"

        def __init__(self, _config):
            pass

        def fetch_ohlcv(self, *_args, **_kwargs):
            calls.append(self.id)
            return []

        def close(self):
            pass

    class PopulatedExchange(EmptyExchange):
        id = "populated"

        def fetch_ohlcv(self, *_args, **_kwargs):
            calls.append(self.id)
            return [[0, 1, 2, 1, 2, 3]]

    monkeypatch.setattr(ccxt_provider, "settings", type("Settings", (), {
        "exchange_max_retries": 1,
        "exchange_rate_limit_ms": 0,
        "exchange_timeout_ms": 1000,
    })())
    monkeypatch.setattr(
        ccxt_provider.CCXTProvider,
        "EXCHANGES",
        (EmptyExchange, PopulatedExchange),
    )

    candles = ccxt_provider.CCXTProvider().fetch_ohlcv("BTC/USDT", "1h")

    assert calls == ["empty", "populated"]
    assert len(candles) == 1


def test_health_reports_degraded_when_redis_is_unavailable(monkeypatch) -> None:
    from app import main

    class UnavailableRedis:
        closed = False

        def ping(self):
            raise OSError("redis unavailable")

        def close(self):
            self.closed = True

    redis_client = UnavailableRedis()
    monkeypatch.setattr(main.Redis, "from_url", lambda _url: redis_client)
    result = main.health(session=type("SessionStub", (), {"execute": lambda *_args: None})())

    assert result.status_code == 503
    assert result.body == b'{"status":"degraded","database":"ok","redis":"unavailable"}'
    assert redis_client.closed


def test_health_returns_ok_when_database_and_redis_are_available(monkeypatch) -> None:
    from app import main

    class AvailableRedis:
        closed = False

        def ping(self):
            return True

        def close(self):
            self.closed = True

    redis_client = AvailableRedis()
    monkeypatch.setattr(main.Redis, "from_url", lambda _url: redis_client)
    result = main.health(session=type("SessionStub", (), {"execute": lambda *_args: None})())

    assert result.status_code == 200
    assert result.body == b'{"status":"ok","database":"ok","redis":"ok"}'
    assert redis_client.closed
