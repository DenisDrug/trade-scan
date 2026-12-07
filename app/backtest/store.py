"""Persistence and stored-candle loading for backtest runs."""

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.backtest.engine import (
    HIGHER_TIMEFRAMES,
    BacktestConfig,
    BacktestResult,
    run_backtest,
)
from app.backtest.simulation import SimulatedTrade
from app.models import BacktestRun, BacktestTrade, Candle, Symbol


def normalize_symbol(symbol: str) -> str:
    if "/" not in symbol and "-" in symbol:
        return symbol.replace("-", "/").upper()
    return symbol.upper()


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _trade_details(trade: SimulatedTrade) -> dict[str, Any]:
    details = _json_safe(trade.metadata)
    payload = dict(details) if isinstance(details, dict) else {}
    payload["legs"] = _json_safe(trade.legs)
    payload["entry_index"] = trade.entry_index
    payload["exit_index"] = trade.exit_index
    return payload


def persist_result(session: Session, result: BacktestResult) -> BacktestRun:
    """Insert one run, its trades, and the logged rejection list."""
    run = BacktestRun(
        id=uuid4(),
        symbol=normalize_symbol(result.config.symbol),
        timeframe=result.config.timeframe,
        strategy=result.config.strategy,
        params=_json_safe(result.params()),
        metrics=_json_safe(result.metrics),
        rejections=[
            {
                "time": rejection.time.isoformat(),
                "reason": rejection.reason,
                "rr": rejection.rr,
            }
            for rejection in result.rejections
        ],
        created_at=datetime.now(UTC),
    )
    session.add(run)
    for trade in result.trades:
        session.add(
            BacktestTrade(
                run_id=run.id,
                direction=trade.direction,
                entry_time=trade.entry_time,
                exit_time=trade.exit_time,
                entry_price=trade.entry_price,
                exit_price=trade.exit_price,
                stop=trade.stop,
                targets=list(trade.targets),
                position_size=trade.position_size,
                r_multiple=trade.r_multiple,
                pnl=trade.pnl,
                outcome=trade.outcome,
                details=_trade_details(trade),
            )
        )
    session.commit()
    session.refresh(run)
    return run


def load_working_candles(
    session: Session, symbol: str, timeframe: str, limit: int = 5000
) -> list[dict[str, Any]]:
    """Load the most recent stored bars for the working timeframe, oldest first."""
    normalized = normalize_symbol(symbol)
    symbol_row = session.scalar(select(Symbol).where(Symbol.symbol == normalized))
    if symbol_row is None:
        raise ValueError("symbol_not_found")
    records = list(
        session.scalars(
            select(Candle)
            .where(Candle.symbol_id == symbol_row.id, Candle.timeframe == timeframe)
            .order_by(Candle.timestamp.desc())
            .limit(limit)
        )
    )
    records.reverse()
    return [
        {
            "timestamp": row.timestamp,
            "open": row.open,
            "high": row.high,
            "low": row.low,
            "close": row.close,
            "volume": row.volume,
        }
        for row in records
    ]


def run_stored_backtest(
    session: Session, config: BacktestConfig, candle_limit: int = 5000
) -> BacktestRun:
    """Run the engine over cached candles and persist the result.

    FibDiv also loads stored 1D/1W/1M frames, so a short working window is not
    resampled into too few higher-timeframe bars. Missing frames fall back to the
    engine's resampling.
    """
    rows = load_working_candles(session, config.symbol, config.timeframe, candle_limit)
    if len(rows) < 2:
        raise ValueError("insufficient_candles")
    frames: dict[str, list[dict[str, Any]]] = {config.timeframe: rows}
    if config.strategy == "fibdiv":
        for timeframe in HIGHER_TIMEFRAMES:
            higher = load_working_candles(
                session, config.symbol, timeframe, candle_limit
            )
            if higher:
                frames[timeframe] = higher
    result = run_backtest(config, frames)
    return persist_result(session, result)


def get_latest_runs(
    session: Session, symbol: str, limit: int = 100
) -> list[BacktestRun]:
    """Latest run per (strategy, timeframe), newest first."""
    normalized = normalize_symbol(symbol)
    records = list(
        session.scalars(
            select(BacktestRun)
            .where(BacktestRun.symbol == normalized)
            .order_by(BacktestRun.created_at.desc())
            .limit(limit)
        )
    )
    latest: dict[tuple[str, str], BacktestRun] = {}
    for record in records:
        key = (record.strategy, record.timeframe)
        if key not in latest:
            latest[key] = record
    return list(latest.values())
