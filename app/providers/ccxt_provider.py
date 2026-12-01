import time
from datetime import UTC, datetime
from typing import Any

import ccxt

from app.config import settings
from app.providers.base import CandleRecord, DataProvider


class CCXTProvider(DataProvider):
    EXCHANGES = (ccxt.binance, ccxt.bybit, ccxt.okx)
    PROVIDER_TIMEFRAMES = {"1D": "1d", "1W": "1w"}

    def fetch_ohlcv(
        self, symbol: str, timeframe: str, since_ms: int | None = None, limit: int = 500
    ) -> list[CandleRecord]:
        errors: list[str] = []
        for exchange_type in self.EXCHANGES:
            for attempt in range(settings.exchange_max_retries):
                exchange: Any = None
                try:
                    exchange = exchange_type({
                        "enableRateLimit": True,
                        "rateLimit": settings.exchange_rate_limit_ms,
                        "timeout": settings.exchange_timeout_ms,
                    })
                    provider_timeframe = self.PROVIDER_TIMEFRAMES.get(timeframe, timeframe)
                    raw = exchange.fetch_ohlcv(
                        symbol, provider_timeframe, since=since_ms, limit=limit
                    )
                    candles = [
                        CandleRecord(
                            timestamp=datetime.fromtimestamp(row[0] / 1000, UTC),
                            open=float(row[1]), high=float(row[2]), low=float(row[3]),
                            close=float(row[4]), volume=float(row[5]),
                        )
                        for row in raw
                    ]
                    if candles:
                        return candles
                except (ccxt.NetworkError, ccxt.ExchangeError) as exc:
                    errors.append(f"{exchange_type.id}: {type(exc).__name__}")
                    if attempt + 1 < settings.exchange_max_retries:
                        time.sleep(min(2**attempt, 4))
                finally:
                    if exchange is not None:
                        exchange.close()
        raise RuntimeError("All public OHLCV providers failed: " + ", ".join(errors))
