from abc import ABC, abstractmethod
from datetime import datetime
from typing import TypedDict


class CandleRecord(TypedDict):
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


class DataProvider(ABC):
    @abstractmethod
    def fetch_ohlcv(
        self, symbol: str, timeframe: str, since_ms: int | None = None, limit: int = 500
    ) -> list[CandleRecord]:
        """Fetch public OHLCV candles; never requires exchange credentials."""
