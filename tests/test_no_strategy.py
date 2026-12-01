from app.worker import no_strategy_result


def test_disabled_strategy_returns_explicit_no_trade_reason() -> None:
    result = no_strategy_result(12)
    assert result["status"] == "no_trade"
    assert result["reason"] == "strategy_not_enabled"
    assert result["candles_loaded"] == 12
