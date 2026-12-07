from datetime import UTC, datetime, timedelta

import pytest

from app.backtest.simulation import TradeSignal, simulate_trade

START = datetime(2024, 1, 1, tzinfo=UTC)


def bar(index: int, open_: float, high: float, low: float, close: float) -> dict[str, object]:
    return {
        "timestamp": START + timedelta(hours=index),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1.0,
    }


def run(
    signal: TradeSignal,
    bars: list[dict[str, object]],
    *,
    signal_index: int = 0,
    fee_rate: float = 0.0,
    slippage_rate: float = 0.0,
) -> object:
    return simulate_trade(
        signal=signal,
        bars=bars,
        signal_index=signal_index,
        deposit=1000,
        risk_pct=0.01,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
    )


def long_signal(
    *,
    stop: float = 90,
    targets: tuple[float, ...] = (110,),
    fractions: tuple[float, ...] | None = None,
    move: bool = False,
) -> TradeSignal:
    return TradeSignal(
        direction="long",
        entry=100,
        stop=stop,
        targets=targets,
        fractions=fractions,
        move_stop_to_breakeven=move,
    )


def test_long_signal_fills_at_next_open_and_takes_target() -> None:
    bars = [
        bar(0, 100, 101, 99, 100),
        bar(1, 100, 102, 98, 101),
        bar(2, 101, 112, 100, 111),
    ]
    trade = run(long_signal(), bars)
    assert trade is not None
    assert trade.entry_index == 1
    assert trade.exit_index == 2
    assert trade.entry_price == 100
    assert trade.exit_price == 110
    assert trade.outcome == "tp"
    assert trade.r_multiple == pytest.approx(1.0)
    assert trade.pnl == pytest.approx(10.0)


def test_stop_is_checked_before_target_when_one_bar_spans_both() -> None:
    bars = [
        bar(0, 100, 101, 99, 100),
        bar(1, 100, 111, 89, 91),
    ]
    trade = run(long_signal(), bars)
    assert trade is not None
    assert trade.outcome == "sl"
    assert trade.exit_price == 90
    assert trade.r_multiple == pytest.approx(-1.0)


def test_save_mode_takes_half_then_moves_stop_to_breakeven() -> None:
    bars = [
        bar(0, 100, 101, 99, 100),
        bar(1, 100, 112, 96, 110),
        bar(2, 100, 104, 99, 101),
    ]
    signal = long_signal(
        targets=(110, 130), fractions=(0.5, 0.5), move=True
    )
    trade = run(signal, bars)
    assert trade is not None
    assert trade.outcome == "breakeven"
    assert trade.exit_index == 2
    assert trade.exit_price == pytest.approx(105.0)  # half at TP1, half at breakeven
    assert trade.pnl == pytest.approx(5.0)
    assert trade.r_multiple == pytest.approx(0.5)
    reasons = [leg["reason"] for leg in trade.legs]
    assert reasons == ["target_1", "breakeven"]


def test_short_signal_is_simulated_in_the_opposite_direction() -> None:
    bars = [
        bar(0, 100, 101, 99, 100),
        bar(1, 100, 101, 95, 96),
        bar(2, 96, 97, 89, 90),
    ]
    signal = TradeSignal(direction="short", entry=100, stop=110, targets=(90,))
    trade = run(signal, bars)
    assert trade is not None
    assert trade.direction == "short"
    assert trade.exit_price == 90
    assert trade.outcome == "tp"
    assert trade.r_multiple == pytest.approx(1.0)


def test_costs_reduce_profit() -> None:
    bars = [
        bar(0, 100, 101, 99, 100),
        bar(1, 100, 102, 98, 101),
        bar(2, 101, 112, 100, 111),
    ]
    free = run(long_signal(), bars)
    costly = run(long_signal(), bars, fee_rate=0.001, slippage_rate=0.0005)
    assert free is not None and costly is not None
    assert costly.pnl < free.pnl
    assert costly.entry_price > free.entry_price


def test_open_trade_is_marked_to_market_at_the_last_close() -> None:
    bars = [
        bar(0, 100, 101, 99, 100),
        bar(1, 100, 103, 99, 102),
    ]
    trade = run(long_signal(), bars)
    assert trade is not None
    assert trade.outcome == "end_of_data"
    assert trade.exit_price == 102
    assert trade.pnl == pytest.approx(2.0)


def test_no_entry_without_a_next_bar_or_when_the_open_invalidates_levels() -> None:
    assert run(long_signal(), [bar(0, 100, 101, 99, 100)]) is None
    gap_through_stop = [bar(0, 100, 101, 99, 100), bar(1, 85, 88, 84, 86)]
    assert run(long_signal(), gap_through_stop) is None
    gap_past_target = [bar(0, 100, 101, 99, 100), bar(1, 115, 116, 114, 115)]
    assert run(long_signal(), gap_past_target) is None


def test_missing_fractions_split_the_position_evenly() -> None:
    bars = [
        bar(0, 100, 101, 99, 100),
        bar(1, 100, 112, 96, 110),
        bar(2, 110, 132, 109, 131),
    ]
    signal = long_signal(targets=(110, 130), move=False)
    trade = run(signal, bars)
    assert trade is not None
    assert trade.outcome == "tp"
    assert len(trade.legs) == 2
    assert trade.pnl == pytest.approx(20.0)
    assert trade.r_multiple == pytest.approx(2.0)
