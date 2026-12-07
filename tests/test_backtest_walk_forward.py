from datetime import UTC, datetime, timedelta

import pytest

from app.backtest.engine import BacktestConfig, run_backtest
from app.backtest.simulation import SimulatedTrade
from app.backtest.walk_forward import walk_forward_metrics

START = datetime(2024, 1, 1, tzinfo=UTC)


def bars(count: int) -> list[dict[str, object]]:
    return [
        {
            "timestamp": START + timedelta(hours=index),
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 1.0,
        }
        for index in range(count)
    ]


def trade(entry_index: int, pnl: float = 10.0) -> SimulatedTrade:
    timestamp = START + timedelta(hours=entry_index)
    return SimulatedTrade(
        direction="long",
        entry_index=entry_index,
        exit_index=entry_index + 1,
        entry_time=timestamp,
        exit_time=timestamp,
        entry_price=100.0,
        exit_price=110.0,
        stop=90.0,
        targets=(110.0,),
        position_size=1.0,
        r_multiple=pnl / 10.0,
        pnl=pnl,
        outcome="tp" if pnl > 0 else "sl",
        legs=(),
    )


def test_anchored_folds_expand_training_and_keep_test_blocks_disjoint() -> None:
    trades = [trade(index) for index in (1, 2, 4, 5, 7, 9)]
    report = walk_forward_metrics(
        trades,
        deposit=1000,
        bars=bars(10),
        timeframe="1h",
        start_index=2,
        split_index=4,
        folds=3,
    )

    assert [fold["fold"] for fold in report] == [1, 2, 3]
    assert [fold["train_bars"] for fold in report] == [2, 4, 6]
    assert [fold["test_bars"] for fold in report] == [2, 2, 2]
    assert [fold["train"]["trades"] for fold in report] == [2, 4, 5]
    assert [fold["test"]["trades"] for fold in report] == [2, 1, 1]
    assert report[0]["test_start"] == "2024-01-01T05:00:00+00:00"
    assert report[0]["test_end"] == "2024-01-01T06:00:00+00:00"
    assert report[2]["test_start"] == "2024-01-01T09:00:00+00:00"
    assert report[2]["test_end"] == "2024-01-01T10:00:00+00:00"


def test_test_windows_do_not_overlap_across_folds() -> None:
    report = walk_forward_metrics(
        [trade(index) for index in range(2, 10)],
        deposit=1000,
        bars=bars(10),
        timeframe="1h",
        start_index=2,
        split_index=4,
        folds=3,
    )
    covered = [
        index
        for fold in report
        for index in range(fold["test_start_index"], fold["test_end_index"])
    ]
    assert covered == [4, 5, 6, 7, 8, 9]
    assert sum(fold["test"]["trades"] for fold in report) == 6


def test_fold_count_is_clamped_to_available_out_of_sample_bars() -> None:
    report = walk_forward_metrics(
        [trade(4)],
        deposit=1000,
        bars=bars(5),
        timeframe="1h",
        start_index=2,
        split_index=4,
        folds=10,
    )
    assert len(report) == 1
    assert report[0]["test_bars"] == 1


def test_zero_folds_disables_the_report() -> None:
    assert (
        walk_forward_metrics(
            [trade(4)],
            deposit=1000,
            bars=bars(5),
            timeframe="1h",
            start_index=2,
            split_index=4,
            folds=0,
        )
        == []
    )


def test_walk_forward_fold_count_is_validated() -> None:
    with pytest.raises(ValueError, match="walk_forward_folds"):
        BacktestConfig(
            symbol="X/Y",
            timeframe="1h",
            strategy="fib_reaction",
            walk_forward_folds=21,
        )


def test_engine_metrics_include_walk_forward_folds() -> None:
    rows = [
        {
            "timestamp": START + timedelta(hours=index),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": 1.0,
        }
        for index, (open_, high, low, close) in enumerate(
            [
                (100, 120, 100, 120),
                (111.01, 122, 111.01, 122),
                (80, 88, 75, 82),
                (85, 112, 84, 111),
                (111, 113, 109, 112),
            ]
        )
    ]
    config = BacktestConfig(
        symbol="X/Y",
        timeframe="1h",
        strategy="fib_reaction",
        deposit=1000,
        warmup_bars=2,
        in_sample_ratio=0.5,
        walk_forward_folds=2,
        fee_rate=0,
        slippage_rate=0,
    )
    result = run_backtest(config, {"1h": rows})
    report = result.metrics["walk_forward"]
    assert len(report) == 2
    assert [fold["test"]["trades"] for fold in report] == [1, 0]
    assert result.metrics["split_index"] == 3
