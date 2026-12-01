from app.indicators.atr import atr


def test_atr_uses_true_range_and_period() -> None:
    assert atr([10, 12, 13], [8, 10, 11], [9, 11, 12], period=2) == 2.5


def test_atr_requires_period_plus_one_closes() -> None:
    assert atr([10], [8], [9], period=1) is None
