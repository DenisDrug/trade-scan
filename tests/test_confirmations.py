from app.patterns.confirmations import (
    detect_confirmations,
    divergence,
    reversal_pattern,
    support_test,
    swing_lows,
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
