import pytest

from app.indicators.macd import macd
from app.indicators.rsi import rsi
from app.patterns.confirmations import (
    RSI_PERIOD,
    _bullish_momentum_divergence,
    detect_confirmations,
    divergence,
    double_bottom,
    reversal_pattern,
    support_levels,
    support_test,
    swing_lows,
    volume_poc,
)
from app.strategies.fib_reaction import ConfirmationFlags, analyze


def bar(open_: float, high: float, low: float, close: float) -> dict[str, float]:
    return {"open": open_, "high": high, "low": low, "close": close, "volume": 1}


def wave(closes: list[float]) -> list[dict[str, float]]:
    return [bar(c, c + 0.5, c - 0.5, c) for c in closes]


def test_swing_lows_require_strictly_lower_neighbours_on_both_sides() -> None:
    assert swing_lows([5, 4, 3, 4, 5, 4, 3, 4, 5]) == [2, 6]
    assert swing_lows([5, 3, 3, 4, 5]) == []


def test_bullish_divergence_when_second_low_is_lower_with_higher_rsi() -> None:
    # Swing lows at indices 3 (low 6.5) and 8 (low 5.7); RSI(2) is 14.3 at 3 and 21.4 at 8.
    rows = wave([10, 8, 9, 7, 8, 7.5, 6.5, 7, 6.2, 6.8, 7.5, 8])
    assert swing_lows([r["low"] for r in rows]) == [3, 8]
    assert divergence(rows, rsi_period=2) is True


def test_no_divergence_when_second_low_is_higher() -> None:
    rows = wave([10, 8, 9, 7, 8, 8.2, 7.5, 8.1, 8.3, 8.5, 9, 9.5])
    assert swing_lows([r["low"] for r in rows]) == [3, 6]
    assert divergence(rows, rsi_period=2) is False


def test_support_test_touches_earlier_swing_low_and_closes_above() -> None:
    history = [
        bar(12, 12.5, 11.5, 11.8),
        bar(11.8, 11.9, 10.5, 10.6),
        bar(10.6, 10.7, 9.0, 9.5),  # confirmed swing low at 9.0
        bar(9.5, 10.2, 9.4, 10.0),
        bar(10.0, 10.8, 9.6, 10.5),
    ]
    assert support_test(history + [bar(10.5, 10.6, 8.9, 9.4)]) is True
    assert support_test(history + [bar(10.5, 10.6, 8.9, 8.95)]) is False
    assert support_test(history[:1]) is False


def test_bullish_engulfing_and_pin_bar_are_reversal_patterns() -> None:
    assert reversal_pattern([bar(10, 10.1, 8.9, 9), bar(8.8, 10.6, 8.7, 10.5)]) is True
    assert reversal_pattern([bar(10, 10.2, 8, 10.1)]) is True
    assert reversal_pattern([bar(10, 10.5, 9.9, 10.4)]) is False


def test_detect_confirmations_returns_flags_without_evidence_on_short_history() -> None:
    assert detect_confirmations([bar(100, 120, 100, 120)]) == ConfirmationFlags()


def test_fib_reaction_break_uses_provider_flags() -> None:
    rows = [bar(100, 120, 100, 120), bar(111.01, 122, 111.01, 122), bar(75, 90, 75, 82)]

    def run(**kwargs):
        return analyze(
            symbol="X/Y", timeframe="1h", candles={"1h": rows}, deposit=1000, risk_pct=0.01,
            **kwargs,
        )

    assert run(confirmation_provider=detect_confirmations)["reason"] == (
        "break_confirmation_required"
    )
    provided = run(confirmation_provider=lambda _rows: ConfirmationFlags(support_test=True))
    assert provided["status"] == "trade"


def series(steps: list[float], start: float = 100.0) -> list[dict[str, float]]:
    closes = [start]
    for step in steps:
        closes.append(round(closes[-1] + step, 4))
    return wave(closes)


def test_rsi_divergence_with_default_period_14() -> None:
    # Straight 15-bar decline (RSI ~0), a rally, then a weaker zigzag decline to a lower low.
    rows = series([-1.0] * 15 + [2.0] * 7 + [-1.0, 0.3] * 22 + [-1.5, 1.0, 1.0])
    lows = [r["low"] for r in rows]
    assert swing_lows(lows) == [15, 67]
    closes = [r["close"] for r in rows]
    assert rsi(closes, 14)[15] == pytest.approx(0.0)
    assert rsi(closes, 14)[67] > 20.0
    assert divergence(rows) is True


def test_macd_divergence_is_independent_of_rsi() -> None:
    steps = [1.0] * 12 + [-1.0] * 20 + [2.0] * 7 + [-1.5, 0.3] * 22 + [-1.5, 1.0, 1.0]
    rows = series(steps, start=85.0)
    lows = [r["low"] for r in rows]
    assert swing_lows(lows) == [32, 84]
    closes = [r["close"] for r in rows]
    macd_line, _ = macd(closes)
    rsi_values = rsi(closes, RSI_PERIOD)
    assert macd_line[84] > macd_line[32]
    assert rsi_values[84] <= rsi_values[32]
    assert _bullish_momentum_divergence(lows, macd_line) is True
    assert _bullish_momentum_divergence(lows, rsi_values) is False
    assert divergence(rows) is True


def test_horizontal_level_from_two_swing_lows_is_a_support_level() -> None:
    history = [
        bar(12, 12.4, 11.6, 11.8),
        bar(11.8, 11.9, 10.6, 10.8),
        bar(10.8, 11.0, 9.0, 9.2),  # swing low 9.0
        bar(9.2, 10.2, 9.4, 10.0),
        bar(10.0, 10.9, 9.8, 10.7),
        bar(10.7, 11.2, 10.5, 11.0),
        bar(11.0, 11.5, 10.8, 11.3),
        bar(11.3, 11.4, 9.3, 9.5),  # swing low 9.3
        bar(9.5, 10.6, 9.7, 10.4),
        bar(10.4, 11.0, 10.0, 10.8),
        bar(10.8, 11.0, 10.5, 10.9),
    ]
    levels = support_levels(history + [bar(10.9, 11.0, 10.4, 10.9)])
    assert 9.15 in [round(level, 2) for level in levels]


def test_volume_poc_is_a_support_level() -> None:
    heavy = [bar(11.9, 12.2, 11.8, 12.0) for _ in range(10)]
    for row in heavy:
        row["volume"] = 100
    light = [bar(19.9, 20.2, 19.8, 20.0) for _ in range(10)]
    history = light + heavy
    poc = volume_poc(history)
    assert poc is not None and abs(poc - 12.0) < 0.2
    assert support_test(history + [bar(12.0, 12.5, poc - 0.05, poc + 0.5)]) is True
    assert support_test(history + [bar(12.0, 12.5, poc - 0.05, poc - 0.5)]) is False


W_SHAPE = [
    bar(11.8, 12.0, 11.4, 11.5),
    bar(11.5, 11.6, 10.5, 10.6),
    bar(10.6, 10.7, 9.8, 9.9),
    bar(9.9, 10.8, 9.9, 10.6),
    bar(10.6, 10.7, 9.0, 9.2),  # first bottom 9.0
    bar(9.2, 10.2, 9.3, 10.0),
    bar(10.0, 10.9, 9.9, 10.8),
    bar(10.8, 12.0, 10.7, 11.5),  # neckline high 12.0
    bar(11.5, 11.6, 10.9, 11.0),
    bar(11.0, 11.1, 10.4, 10.5),
    bar(10.5, 10.6, 9.1, 9.3),  # second bottom 9.1
    bar(9.3, 10.4, 9.2, 10.2),
    bar(10.2, 10.9, 10.1, 10.8),
]


def test_double_bottom_needs_matching_bottoms_and_neckline_close() -> None:
    assert double_bottom(W_SHAPE + [bar(10.8, 12.8, 10.7, 12.5)]) is True
    assert double_bottom(W_SHAPE + [bar(10.8, 11.4, 10.7, 11.5)]) is False


def test_reversal_pattern_double_bottom_reaches_the_break_flags() -> None:
    assert reversal_pattern(W_SHAPE + [bar(10.8, 12.8, 10.7, 12.5)]) is True


def test_break_trades_end_to_end_on_real_detected_pin_bar() -> None:
    rows = [bar(100, 120, 100, 120), bar(111.01, 122, 111.01, 122), bar(80, 88, 75, 82)]
    flags = detect_confirmations(rows)
    assert flags == ConfirmationFlags(reversal_pattern=True)
    result = analyze(
        symbol="X/Y", timeframe="1h", candles={"1h": rows}, deposit=1000, risk_pct=0.01,
        confirmation_provider=detect_confirmations,
    )
    assert result["status"] == "trade"
    assert result["trade"]["entry"] == 82
    assert result["trade"]["metadata"]["grid"][2] == pytest.approx(78.0)
