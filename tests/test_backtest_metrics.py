from datetime import UTC, datetime

import pytest

from app.backtest.metrics import session_of, summarize
from app.backtest.simulation import SimulatedTrade


def trade(pnl: float, r_multiple: float, hour: int = 12) -> SimulatedTrade:
    timestamp = datetime(2024, 1, 1, hour, tzinfo=UTC)
    return SimulatedTrade(
        direction="long",
        entry_index=0,
        exit_index=1,
        entry_time=timestamp,
        exit_time=timestamp,
        entry_price=100,
        exit_price=100 + pnl,
        stop=90,
        targets=(110,),
        position_size=1,
        r_multiple=r_multiple,
        pnl=pnl,
        outcome="tp" if pnl > 0 else "sl",
        legs=(),
    )


def test_summary_reports_winrate_profit_factor_and_expectancy() -> None:
    trades = [trade(20, 2), trade(-10, -1), trade(10, 1), trade(-10, -1)]
    metrics = summarize(trades, deposit=1000)
    assert metrics["trades"] == 4
    assert metrics["wins"] == 2
    assert metrics["losses"] == 2
    assert metrics["winrate"] == pytest.approx(0.5)
    assert metrics["profit_factor"] == pytest.approx(1.5)
    assert metrics["expectancy_r"] == pytest.approx(0.25)
    assert metrics["net_pnl"] == pytest.approx(10.0)
    assert metrics["net_r"] == pytest.approx(1.0)
    assert metrics["average_win_r"] == pytest.approx(1.5)
    assert metrics["average_loss_r"] == pytest.approx(-1.0)


def test_drawdown_and_losing_streak_are_computed_on_the_equity_curve() -> None:
    trades = [trade(20, 2), trade(-50, -5), trade(10, 1), trade(-10, -1)]
    metrics = summarize(trades, deposit=1000)
    # Equity 1000 -> 1020 -> 970 -> 980 -> 970; peak 1020, deepest trough 970.
    assert metrics["max_drawdown"] == pytest.approx(50.0)
    assert metrics["max_drawdown_pct"] == pytest.approx(50 / 1020)
    assert metrics["max_losing_streak"] == 1


def test_losing_streak_counts_consecutive_losers() -> None:
    trades = [trade(-10, -1), trade(-10, -1), trade(10, 1), trade(-10, -1), trade(-10, -1)]
    assert summarize(trades, deposit=1000)["max_losing_streak"] == 2


def test_sessions_split_by_utc_entry_hour() -> None:
    trades = [trade(10, 1, hour=2), trade(-10, -1, hour=12), trade(10, 1, hour=20)]
    sessions = summarize(trades, deposit=1000)["sessions"]
    assert sessions["asia"]["trades"] == 1
    assert sessions["london"]["trades"] == 1
    assert sessions["new_york"]["trades"] == 1
    assert sessions["asia"]["winrate"] == pytest.approx(1.0)
    assert sessions["london"]["winrate"] == pytest.approx(0.0)
    assert session_of(datetime(2024, 1, 1, 8, tzinfo=UTC)) == "london"
    assert session_of(datetime(2024, 1, 1, 16, tzinfo=UTC)) == "new_york"


def test_empty_summary_has_neutral_values() -> None:
    metrics = summarize([], deposit=1000)
    assert metrics["trades"] == 0
    assert metrics["winrate"] == 0
    assert metrics["profit_factor"] is None
    assert metrics["expectancy_r"] == 0
    assert metrics["max_drawdown"] == 0
    assert metrics["max_losing_streak"] == 0
