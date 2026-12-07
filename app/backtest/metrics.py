"""Performance metrics for simulated backtest trades."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from app.backtest.simulation import SimulatedTrade

SESSIONS = ("asia", "london", "new_york")


def session_of(timestamp: datetime) -> str:
    """UTC session bucket: 00-08 Asia, 08-16 London, 16-24 New York."""
    aware = timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)
    if aware.hour < 8:
        return "asia"
    if aware.hour < 16:
        return "london"
    return "new_york"


def _empty_session() -> dict[str, Any]:
    return {"trades": 0, "wins": 0, "losses": 0, "winrate": 0.0, "net_r": 0.0, "net_pnl": 0.0}


def summarize(trades: Sequence[SimulatedTrade], deposit: float) -> dict[str, Any]:
    """Winrate, profit factor, expectancy, drawdown, losing streak, and session split."""
    count = len(trades)
    wins = sum(1 for trade in trades if trade.pnl > 0)
    losses = sum(1 for trade in trades if trade.pnl < 0)
    breakeven = count - wins - losses
    gross_profit = sum(trade.pnl for trade in trades if trade.pnl > 0)
    gross_loss = -sum(trade.pnl for trade in trades if trade.pnl < 0)
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else None

    equity = deposit
    peak = deposit
    max_drawdown = 0.0
    max_drawdown_pct = 0.0
    losing_streak = 0
    max_losing_streak = 0
    for trade in trades:
        equity += trade.pnl
        peak = max(peak, equity)
        drawdown = peak - equity
        max_drawdown = max(max_drawdown, drawdown)
        if peak > 0:
            max_drawdown_pct = max(max_drawdown_pct, drawdown / peak)
        losing_streak = losing_streak + 1 if trade.pnl < 0 else 0
        max_losing_streak = max(max_losing_streak, losing_streak)

    sessions = {name: _empty_session() for name in SESSIONS}
    for trade in trades:
        bucket = sessions[session_of(trade.entry_time)]
        bucket["trades"] += 1
        bucket["wins"] += 1 if trade.pnl > 0 else 0
        bucket["losses"] += 1 if trade.pnl < 0 else 0
        bucket["net_r"] += trade.r_multiple
        bucket["net_pnl"] += trade.pnl
    for bucket in sessions.values():
        bucket["winrate"] = bucket["wins"] / bucket["trades"] if bucket["trades"] else 0.0

    win_r = [trade.r_multiple for trade in trades if trade.pnl > 0]
    loss_r = [trade.r_multiple for trade in trades if trade.pnl < 0]
    return {
        "trades": count,
        "wins": wins,
        "losses": losses,
        "breakeven": breakeven,
        "winrate": wins / count if count else 0.0,
        "profit_factor": profit_factor,
        "expectancy_r": sum(trade.r_multiple for trade in trades) / count if count else 0.0,
        "net_pnl": sum(trade.pnl for trade in trades),
        "net_r": sum(trade.r_multiple for trade in trades),
        "average_win_r": sum(win_r) / len(win_r) if win_r else None,
        "average_loss_r": sum(loss_r) / len(loss_r) if loss_r else None,
        "max_drawdown": max_drawdown,
        "max_drawdown_pct": max_drawdown_pct,
        "max_losing_streak": max_losing_streak,
        "sessions": sessions,
    }
