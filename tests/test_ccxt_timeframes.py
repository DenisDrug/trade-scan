from app.providers import ccxt_provider
from app.worker import _timeframes


def test_provider_maps_daily_and_weekly_timeframes_without_changing_cache_keys(
    monkeypatch,
) -> None:
    requested: list[str] = []

    class FakeExchange:
        id = "fake"

        def __init__(self, _config):
            pass

        def fetch_ohlcv(self, _symbol, timeframe, **_kwargs):
            requested.append(timeframe)
            return [[0, 1, 2, 1, 2, 3]]

        def close(self):
            pass

    monkeypatch.setattr(
        ccxt_provider,
        "settings",
        type(
            "Settings",
            (),
            {
                "exchange_max_retries": 1,
                "exchange_rate_limit_ms": 0,
                "exchange_timeout_ms": 1000,
            },
        )(),
    )
    monkeypatch.setattr(ccxt_provider.CCXTProvider, "EXCHANGES", (FakeExchange,))

    provider = ccxt_provider.CCXTProvider()
    for timeframe in ("1D", "1W", "1M", "4h"):
        assert provider.fetch_ohlcv("BTC/USDT", timeframe)

    assert requested == ["1d", "1w", "1M", "4h"]
    assert _timeframes("1D") == ["1D", "1M", "1W"]
    assert _timeframes("1W") == ["1W", "1M", "1D"]
