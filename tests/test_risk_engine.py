from app.risk.engine import evaluate_risk


def test_rr_uses_final_target_and_calculates_position_size() -> None:
    result = evaluate_risk(
        direction="long", entry=100, stop=90, final_target=130,
        deposit=1000, risk_pct=0.01, min_rr=3, fee_rate=0, slippage_rate=0,
    )
    assert result.accepted
    assert result.rr == 3
    assert result.position_size == 1


def test_below_minimum_rr_is_rejected() -> None:
    result = evaluate_risk(
        direction="short", entry=100, stop=110, final_target=80,
        deposit=1000, risk_pct=0.01, min_rr=3, fee_rate=0, slippage_rate=0,
    )
    assert not result.accepted
    assert result.reason == "rr_below_minimum"


def test_position_size_accounts_for_costs() -> None:
    result = evaluate_risk(
        direction="long", entry=100, stop=90, final_target=140,
        deposit=1000, risk_pct=0.01, fee_rate=0.001, slippage_rate=0.001,
    )
    assert result.position_size is not None and result.position_size < 1


def test_risk_pct_above_one_is_rejected() -> None:
    result = evaluate_risk(
        direction="long", entry=100, stop=90, final_target=140,
        deposit=1000, risk_pct=1.01,
    )
    assert not result.accepted
    assert result.reason == "invalid_risk_inputs"
