import pytest

from app.indicators.ema import ema
from app.indicators.rsi import rsi


def test_ema_seeds_with_simple_mean_then_smooths() -> None:
    values = ema([1, 2, 3, 4, 5], 3)
    assert values[:2] == [None, None]
    assert values[2] == 2
    assert values[3] == 3
    assert values[4] == 4


def test_ema_is_flat_on_constant_input_and_rejects_bad_period() -> None:
    assert ema([7.0] * 6, 4)[-1] == pytest.approx(7.0)
    assert ema([1.0, 2.0], 5) == [None, None]
    with pytest.raises(ValueError):
        ema([1.0], 0)


def test_rsi_hand_computed_wilder_values() -> None:
    # Period 2: gains [1, 0, 1], losses [0, 1, 0]. Seed 0.5/0.5 -> RSI 50, then smoothing.
    values = rsi([1, 2, 1, 2], 2)
    assert values[:2] == [None, None]
    assert values[2] == pytest.approx(50.0)
    assert values[3] == pytest.approx(75.0)


def test_rsi_extremes_and_flat_series() -> None:
    assert rsi([1, 2, 3, 4, 5, 6], 3)[-1] == 100.0
    assert rsi([6, 5, 4, 3, 2, 1], 3)[-1] == 0.0
    assert rsi([3.0] * 5, 3)[-1] == 50.0
    assert rsi([1.0, 2.0], 3) == [None, None]
