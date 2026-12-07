"""Anchored multi-fold walk-forward evaluation for simulated trades.

The engine already produces the full causal trade list. This module slices that list into
sequential out-of-sample blocks and scores each block after everything before it. It does
not tune strategy parameters; it checks whether performance is stable across time instead
of relying on one in-sample/out-of-sample split.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.backtest.data import bar_close
from app.backtest.metrics import summarize
from app.backtest.simulation import SimulatedTrade


def _closed_at(
    bars: Sequence[Mapping[str, Any]], index: int, timeframe: str
) -> str | None:
    if not bars:
        return None
    bounded = min(max(index, 0), len(bars) - 1)
    return bar_close(bars[bounded]["timestamp"], timeframe).isoformat()


def walk_forward_metrics(
    trades: Sequence[SimulatedTrade],
    *,
    deposit: float,
    bars: Sequence[Mapping[str, Any]],
    timeframe: str,
    start_index: int,
    split_index: int,
    folds: int,
) -> list[dict[str, Any]]:
    """Score expanding train windows and non-overlapping test windows.

    The first test block starts at ``split_index``; the out-of-sample tail is divided into
    ``folds`` blocks. Each fold uses every trade entered before its test block as its train
    sample, including earlier test blocks, and reports metrics separately for train and test.
    """
    out_of_sample_bars = len(bars) - split_index
    if folds <= 0 or out_of_sample_bars <= 0:
        return []
    count = min(folds, out_of_sample_bars)
    results: list[dict[str, Any]] = []
    for fold in range(count):
        test_start = split_index + (out_of_sample_bars * fold) // count
        test_end = split_index + (out_of_sample_bars * (fold + 1)) // count
        train_trades = [trade for trade in trades if trade.entry_index < test_start]
        test_trades = [
            trade for trade in trades if test_start <= trade.entry_index < test_end
        ]
        results.append(
            {
                "fold": fold + 1,
                "train_start": _closed_at(bars, start_index, timeframe),
                "train_end": (
                    _closed_at(bars, test_start - 1, timeframe) if test_start > 0 else None
                ),
                "test_start": _closed_at(bars, test_start, timeframe),
                "test_end": _closed_at(bars, test_end - 1, timeframe),
                "test_start_index": test_start,
                "test_end_index": test_end,
                "train_bars": max(test_start - start_index, 0),
                "test_bars": test_end - test_start,
                "train": summarize(train_trades, deposit),
                "test": summarize(test_trades, deposit),
            }
        )
    return results
