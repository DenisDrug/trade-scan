from datetime import UTC, datetime, timedelta

import pytest

from app.backtest.data import bar_close, resample
from app.backtest.engine import (
    BacktestConfig,
    evaluate_bar,
    prepare_frames,
    run_backtest,
)

START = datetime(2024, 1, 1, tzinfo=UTC)


def row(
    index: int, open_: float, high: float, low: float, close: float, volume: float = 1.0
) -> dict[str, object]:
    return {
        "timestamp": START + timedelta(hours=index),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def fib_reaction_config(
    *, warmup_bars: int = 2, in_sample_ratio: float = 0.7
) -> BacktestConfig:
    return BacktestConfig(
        symbol="X/Y",
        timeframe="1h",
        strategy="fib_reaction",
        deposit=1000,
        warmup_bars=warmup_bars,
        in_sample_ratio=in_sample_ratio,
        fee_rate=0,
        slippage_rate=0,
    )


def break_bars() -> list[dict[str, object]]:
    return [
        row(0, 100, 120, 100, 120),
        row(1, 111.01, 122, 111.01, 122),
        row(2, 80, 88, 75, 82),
        row(3, 85, 112, 84, 111),
        row(4, 111, 113, 109, 112),
    ]


def test_engine_opens_on_next_open_and_records_the_trade() -> None:
    config = fib_reaction_config()
    result = run_backtest(config, {"1h": break_bars()})
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.direction == "long"
    assert trade.entry_index == 3
    assert trade.entry_price == 85
    assert trade.exit_price == 111
    assert trade.outcome == "tp"
    assert result.metrics["trades"] == 1
    assert result.metrics["winrate"] == 1.0


def test_no_lookahead_future_bars_do_not_change_earlier_decisions() -> None:
    rows = []
    price = 100.0
    for index in range(80):
        close = price + (1.0 if index % 2 else -1.0)
        rows.append(row(index, price, max(price, close) + 0.5, min(price, close) - 0.5, close))
        price = close
    config = BacktestConfig(
        symbol="X/Y", timeframe="1h", strategy="fibdiv", deposit=1000, warmup_bars=2
    )
    full = prepare_frames(config, {"1h": rows})
    truncated = prepare_frames(config, {"1h": rows[:50]})
    for index in range(2, 50):
        assert evaluate_bar(config, full, index) == evaluate_bar(config, truncated, index)

    shocked = [dict(item) for item in rows]
    for item in shocked[50:]:
        item["open"] = 10_000.0
        item["high"] = 10_100.0
        item["low"] = 9_900.0
        item["close"] = 10_000.0
    shocked_frames = prepare_frames(config, {"1h": shocked})
    for index in range(2, 50):
        assert evaluate_bar(config, full, index) == evaluate_bar(config, shocked_frames, index)


def test_run_backtest_is_reproducible() -> None:
    config = fib_reaction_config()
    first = run_backtest(config, {"1h": break_bars()})
    second = run_backtest(config, {"1h": break_bars()})
    assert first == second


def test_signal_on_the_last_bar_is_logged_as_no_next_bar() -> None:
    config = fib_reaction_config()
    result = run_backtest(config, {"1h": break_bars()[:3]})
    assert result.trades == []
    assert [(item.reason, item.rr) for item in result.rejections] == [("no_next_bar", None)]


def test_full_and_truncated_runs_keep_closed_trades_identical() -> None:
    config = fib_reaction_config()
    full = run_backtest(config, {"1h": break_bars()})
    truncated = run_backtest(config, {"1h": break_bars()[:4]})
    assert len(full.trades) == len(truncated.trades) == 1
    full_trade, truncated_trade = full.trades[0], truncated.trades[0]
    assert full_trade.entry_time == truncated_trade.entry_time
    assert full_trade.exit_time == truncated_trade.exit_time
    assert full_trade.entry_price == truncated_trade.entry_price
    assert full_trade.exit_price == truncated_trade.exit_price
    assert full_trade.pnl == truncated_trade.pnl


def test_risk_rejections_are_logged_with_the_reason_and_rr() -> None:
    bars = [
        row(0, 100, 120, 100, 120),
        row(1, 111.01, 122, 111.01, 122),
        row(2, 109, 110, 107, 109),
    ]
    result = run_backtest(fib_reaction_config(), {"1h": bars})
    assert result.trades == []
    assert result.metrics["no_trade_reasons"] == {"rr_below_minimum": 1}
    assert result.metrics["rejections"] == {"rr_below_minimum": 1}
    assert len(result.rejections) == 1
    rejection = result.rejections[0]
    assert rejection.reason == "rr_below_minimum"
    assert rejection.rr is not None and rejection.rr < 3


def test_in_sample_and_out_of_sample_split_by_entry_bar() -> None:
    bars = break_bars()
    late_split = run_backtest(fib_reaction_config(in_sample_ratio=0.9), {"1h": bars})
    assert late_split.metrics["in_sample"]["trades"] == 1
    assert late_split.metrics["out_of_sample"]["trades"] == 0

    early_split = run_backtest(fib_reaction_config(in_sample_ratio=0.2), {"1h": bars})
    assert early_split.metrics["in_sample"]["trades"] == 0
    assert early_split.metrics["out_of_sample"]["trades"] == 1


def test_prepare_frames_resamples_missing_higher_timeframes_for_fibdiv() -> None:
    rows = [row(index, 100 + index, 101 + index, 99 + index, 100.5 + index) for index in range(48)]
    config = BacktestConfig(
        symbol="X/Y", timeframe="1h", strategy="fibdiv", deposit=1000
    )
    frames = prepare_frames(config, {"1h": rows})
    assert set(frames) == {"1h", "1D", "1W", "1M"}
    assert len(frames["1D"]) == 2
    assert len(frames["1W"]) == 1
    assert len(frames["1M"]) == 1
    assert frames["1D"][0]["open"] == 100
    assert frames["1D"][0]["close"] == 123.5


def test_resample_aggregates_ohlcv_and_bar_close_is_causal() -> None:
    rows = [
        row(0, 100, 102, 99, 101, 2),
        row(1, 101, 105, 100, 104, 3),
        row(2, 104, 106, 103, 105, 1),
    ]
    daily = resample(rows, "1h", "1D")
    assert len(daily) == 1
    assert daily[0]["open"] == 100
    assert daily[0]["high"] == 106
    assert daily[0]["low"] == 99
    assert daily[0]["close"] == 105
    assert daily[0]["volume"] == 6
    assert bar_close(START, "1h") == START + timedelta(hours=1)
    assert bar_close(START, "1D") == START + timedelta(days=1)
    assert bar_close(datetime(2024, 1, 31, tzinfo=UTC), "1M") == datetime(
        2024, 2, 1, tzinfo=UTC
    )


def test_missing_working_timeframe_raises() -> None:
    with pytest.raises(ValueError):
        run_backtest(fib_reaction_config(), {"4h": break_bars()})
