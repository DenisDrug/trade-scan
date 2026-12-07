from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.strategies.fibdiv import orchestrator
from app.strategies.fibdiv.trend import Extremum

PIVOT = 40.0
# Daily bars in long orientation: (open, high, low, close). Day 2 is the working break day.
# Day 2 high 16 is the countertrend pivot; day 3 low 8 is the correction low (new A);
# day 5 closes at 11, above the countertrend line (10), a higher-timeframe breakout.
DAILY_LONG = [
    (18, 20, 17, 19),
    (19, 19, 13, 13.5),
    (13.5, 16, 11, 15),
    (14, 14.5, 8, 9),
    (11, 12, 10, 11.9),
    (12, 12.5, 10.5, 11),
    (11, 13, 10, 12.5),
    (12, 30, 11, 29),
]


def _orient(ohlc: tuple[float, float, float, float], direction: str) -> tuple[float, ...]:
    open_, high, low, close = ohlc
    if direction == "long":
        return open_, high, low, close
    return PIVOT - open_, PIVOT - low, PIVOT - high, PIVOT - close


def _daily_rows(direction: str) -> list[dict[str, Any]]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    rows = []
    for day, ohlc in enumerate(DAILY_LONG):
        open_, high, low, close = _orient(ohlc, direction)
        rows.append({
            "timestamp": start + timedelta(days=day), "open": open_, "high": high,
            "low": low, "close": close, "volume": 1,
        })
    return rows


def _hourly_rows(direction: str) -> list[dict[str, Any]]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    rows: list[dict[str, Any]] = []
    for day, ohlc in enumerate(DAILY_LONG):
        open_, high, low, close = _orient(ohlc, direction)
        for hour in range(24):
            row_high, row_low = high, low
            if day == 4 and hour == 9:
                # Working-timeframe rally inside the new impulse (long: high 15; short: low 25).
                spike = _orient((11, 15, 11, 12), direction)
                row_high, row_low = spike[1], spike[2]
            rows.append({
                "timestamp": start + timedelta(days=day, hours=hour),
                "open": open_, "high": row_high, "low": row_low, "close": close, "volume": 1,
            })
    return rows


def _pivots(direction: str) -> list[Extremum]:
    if direction == "long":
        return [Extremum(0, 20, "high", True, 0), Extremum(2, 16, "high", True, 2)]
    return [Extremum(0, PIVOT - 20, "low", True, 0), Extremum(2, PIVOT - 16, "low", True, 2)]


class _ScriptedTrend:
    """Stands in for the HTF pivot machine: confirmed extrema appear once bar 2 is confirmed."""

    def __init__(self, pivots: list[Extremum]) -> None:
        self._pivots = pivots
        self.extrema: list[Extremum] = []

    def update(self, bar: Any) -> None:
        self.extrema = self._pivots if bar.index >= 2 else []


@pytest.mark.parametrize("direction", ["long", "short"])
def test_resume_rebuilds_grid_from_htf_correction_extreme_and_working_top(
    monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    pivots = _pivots(direction)
    monkeypatch.setattr(orchestrator, "TrendAutomaton", lambda: _ScriptedTrend(pivots))
    work_rows = _hourly_rows(direction)
    htf_rows = _daily_rows(direction)
    resumed = orchestrator._resume_after_break(
        direction=direction, timeframe="1H", break_index=2 * 24 + 10,
        work_rows=work_rows, htf_rows=htf_rows,
    )
    assert resumed is not None
    grid, warm_start, resume_at = resumed
    a_expected, b_expected = (8.0, 15.0) if direction == "long" else (PIVOT - 8.0, PIVOT - 15.0)
    assert grid.direction == direction
    assert (grid.a, grid.b) == (a_expected, b_expected)
    assert warm_start == 4 * 24 + 9 + 1
    assert resume_at == datetime(2024, 1, 7, tzinfo=UTC)


@pytest.mark.parametrize("direction", ["long", "short"])
def test_resume_requires_closed_htf_breakout_of_countertrend(
    monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    monkeypatch.setattr(
        orchestrator, "TrendAutomaton", lambda: _ScriptedTrend(_pivots(direction))
    )
    # Stop before any later bar: the countertrend line keeps drifting, so a later close
    # would itself be a breakout. Day 5 closes back on the wrong side of the line.
    htf_rows = _daily_rows(direction)[:6]
    open_, high, low, close = _orient((12, 12.5, 9, 9.5), direction)
    htf_rows[5].update(open=open_, high=high, low=low, close=close)
    assert orchestrator._resume_after_break(
        direction=direction, timeframe="1H", break_index=2 * 24 + 10,
        work_rows=_hourly_rows(direction), htf_rows=htf_rows,
    ) is None


def test_resume_is_unavailable_on_weekly_working_timeframe() -> None:
    assert orchestrator._resume_after_break(
        direction="long", timeframe="1W", break_index=0,
        work_rows=_hourly_rows("long"), htf_rows=_daily_rows("long"),
    ) is None
