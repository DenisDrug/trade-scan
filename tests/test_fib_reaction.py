"""Documented behavioral tests for the indicator-free fib_reaction core."""

from app.strategies.fib_reaction import ConfirmationFlags, analyze, impulse_pairs, levels


def candle(low: float, high: float, close: float | None = None) -> dict[str, float]:
    return {
        "low": low,
        "high": high,
        "open": low,
        "close": high if close is None else close,
        "volume": 1,
    }


def run(rows, **kwargs):
    return analyze(
        symbol="X/Y", timeframe="1h", candles={"1h": rows}, deposit=1000, risk_pct=0.01,
        **kwargs,
    )


def test_impulse_pair_half_boundary_and_continuation() -> None:
    assert impulse_pairs([candle(10, 20), candle(16.01, 22)]) == [(0, 1)]
    assert impulse_pairs([candle(10, 20), candle(16, 22)]) == []
    assert impulse_pairs([candle(10, 20), candle(15.99, 22)]) == []
    # A continuing high moves the grid; a full 0.5 correction ends the impulse.
    result = run([candle(10, 20), candle(16.01, 22), candle(17, 24), candle(16.99, 25)])
    assert result["strategy"] == "fib_reaction"
    assert result["reason"] in {"no_entry", "rr_below_minimum"}


def test_all_three_entry_targets_once_and_grid_high_refresh() -> None:
    grid = levels(100, 122)
    prefix = [candle(100, 120), candle(111.01, 122)]
    # Touch each entry in sequence; the most recent touch selects that entry once.
    for entry, target in ((0.382, 0.236), (0.5, 0.382), (0.618, 0.5)):
        rows = prefix + [candle(grid[entry], grid[entry] + 1)]
        result = run(rows, min_rr=0.01)
        assert result["status"] == "trade"
        assert result["trade"]["metadata"]["entry_level"] == entry
        assert result["trade"]["metadata"]["target_level"] == target

    # A deep correction consumes each level once despite crossing all of them.
    rows = prefix + [candle(108, 120)]
    history = run(rows, min_rr=0.01)["trade"]["metadata"]["entry_history"]
    assert history == [0.382, 0.5, 0.618]

    # A fresh maximum resets the grid and makes its entry levels available again.
    rows = prefix + [candle(116, 130), candle(117, 131), candle(110, 116)]
    result = run(rows, min_rr=0.01)
    assert result["status"] == "trade"
    assert result["trade"]["metadata"]["grid"][0] == 131


def test_base_mode_min_rr_rejection_and_acceptance() -> None:
    rows = [candle(100, 120), candle(111.01, 122), candle(112, 115)]
    assert run(rows)["reason"] == "rr_below_minimum"
    assert run(rows, min_rr=0.01)["status"] == "trade"


def test_break_needs_external_confirmation_and_min_rr() -> None:
    rows = [candle(100, 120), candle(111.01, 122), candle(75, 90, close=82)]
    assert run(rows)["reason"] == "break_confirmation_required"
    flags = ConfirmationFlags(support_test=True)
    assert run(rows, confirmations=flags)["status"] == "trade"
    assert run(rows, confirmations=flags, min_rr=10)["reason"] == "rr_below_minimum"
    assert run(rows, confirmations=flags, min_rr=3)["status"] == "trade"


def test_short_default_off_and_mirrored_enabled_behavior() -> None:
    rows = [candle(100, 120), candle(111.01, 122), candle(112, 115)]
    assert run(rows)["signal"]["direction"] != "short"
    bearish = [candle(100, 120), candle(98, 108), candle(105, 108)]
    result = run(bearish, shorts_enabled=True, min_rr=0.01)
    assert result["status"] == "trade"
    assert result["signal"]["direction"] == "short"
